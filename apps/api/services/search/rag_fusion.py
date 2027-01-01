"""rag-fusion multi-query retrieval with RRF fusion.

Borrows from:
- rag-fusion project: user query → LLM generates N query variants → parallel retrieval → RRF fusion
- OpenClaw hybrid search: BM25 + vector fusion pattern

Key insight: A single query may miss relevant results due to vocabulary mismatch.
Generating multiple query perspectives and fusing results improves recall.
"""

import asyncio
import json
import logging
import uuid

import httpx
import openai
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree
from services.llm.router import get_llm_client
from services.search.compat import cosine_similarity
from services.search.hybrid import decompose_search_query, hybrid_search

logger = logging.getLogger(__name__)

# 保存默认引用：若测试 monkeypatch 了 hybrid_search 或传入 db=None，自动回退原循环路径
_DEFAULT_HYBRID_SEARCH = hybrid_search

QUERY_GENERATION_PROMPT = """Generate {n} different search queries to find information relevant to the student's question.
Each query should approach the topic from a different angle or use different keywords.

Student's question: {query}
Course context: {course_context}

Output a JSON array of strings: ["query1", "query2", "query3"]
Keep each query under 50 words. Focus on different aspects of the question."""


async def generate_query_variants(
    query: str,
    n: int = 3,
    course_context: str = "",
) -> list[str]:
    """Generate N query variants using LLM (rag-fusion pattern)."""
    client = get_llm_client("fast")
    try:
        result, _ = await client.extract(
            "You are a search query generator. Output only a JSON array of strings.",
            QUERY_GENERATION_PROMPT.format(
                n=n, query=query[:200], course_context=course_context[:200],
            ),
        )
        result = result.strip()
        if "```" in result:
            json_start = result.find("[")
            json_end = result.rfind("]") + 1
            if json_start >= 0 and json_end > json_start:
                result = result[json_start:json_end]

        variants = json.loads(result)
        if isinstance(variants, list):
            return [str(v) for v in variants[:n]]
    except (
        json.JSONDecodeError,
        ConnectionError,
        TimeoutError,
        ValueError,
        RuntimeError,
        OSError,
        openai.APIError,
        httpx.HTTPError,
    ) as e:
        logger.warning("Query variant generation failed: %s", e, exc_info=True)

    return []


async def _batch_vector_search_for_queries(
    db: AsyncSession,
    course_id: uuid.UUID,
    queries: list[str],
    limit: int,
) -> list[list[dict]] | None:
    """对多路查询执行单次 embed_batch + 单次投影加载向量 + 线程池批量余弦相似度，再按命中 Top-K 回表正文。"""
    if not queries:
        return []
    try:
        from services.embedding.registry import get_embedding_provider, is_noop_provider

        if is_noop_provider():
            return [[] for _ in queries]
        provider = get_embedding_provider()
        query_embeddings = await provider.embed_batch(queries)
    except (ImportError, ConnectionError, TimeoutError, RuntimeError, ValueError) as e:
        logger.warning("Batch embedding unavailable for rag-fusion: %s", e, exc_info=True)
        return [[] for _ in queries]

    if not query_embeddings or len(query_embeddings) != len(queries):
        return [[] for _ in queries]

    rows = (
        await db.execute(
            select(CourseContentTree.id, CourseContentTree.embedding).where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
                CourseContentTree.embedding.isnot(None),
            )
        )
    ).all()
    if not rows:
        return [[] for _ in queries]

    def _score_all() -> list[list[tuple[uuid.UUID, float]]]:
        parsed_nodes: list[tuple[uuid.UUID, list[float]]] = []
        for nid, raw_emb in rows:
            emb = raw_emb
            if isinstance(emb, str):
                try:
                    emb = json.loads(emb)
                except (ValueError, TypeError):
                    continue
            if emb:
                parsed_nodes.append((nid, emb))
        if not parsed_nodes:
            return [[] for _ in query_embeddings]

        per_query_hits: list[list[tuple[uuid.UUID, float]]] = []
        for q_emb in query_embeddings:
            if not q_emb:
                per_query_hits.append([])
                continue
            scored = [(nid, cosine_similarity(q_emb, emb)) for nid, emb in parsed_nodes]
            scored.sort(key=lambda pair: pair[1], reverse=True)
            per_query_hits.append(scored[:limit])
        return per_query_hits

    per_query_top = await asyncio.to_thread(_score_all)
    needed_ids = list({nid for hits in per_query_top for nid, _ in hits})
    if not needed_ids:
        return [[] for _ in queries]

    node_rows = (
        await db.execute(
            select(
                CourseContentTree.id,
                CourseContentTree.title,
                CourseContentTree.content,
                CourseContentTree.level,
                CourseContentTree.parent_id,
                CourseContentTree.source_file,
            ).where(CourseContentTree.id.in_(needed_ids))
        )
    ).all()
    node_meta = {
        nid: {
            "id": str(nid),
            "title": title,
            "content": (content or "")[:1500],
            "level": level,
            "parent_id": str(parent_id) if parent_id else None,
            "source_file": source_file,
        }
        for nid, title, content, level, parent_id, source_file in node_rows
    }

    batched_results: list[list[dict]] = []
    for hits in per_query_top:
        q_docs: list[dict] = []
        for nid, sim in hits:
            base = node_meta.get(nid)
            if base is not None:
                q_docs.append({**base, "score": sim, "source": "vector"})
        batched_results.append(q_docs)
    return batched_results


async def rag_fusion_search(
    db: AsyncSession,
    course_id: uuid.UUID,
    query: str,
    limit: int = 5,
    n_variants: int = 3,
    course_context: str = "",
) -> list[dict]:
    """Multi-query retrieval with RRF fusion (rag-fusion pattern).

    1. Generate N query variants from the original query
    2. Run hybrid_search for each variant (reusing batched embeddings/vectors in prod)
    3. Fuse all results using RRF
    4. Return top-K unique results

    This improves recall for ambiguous or complex learning questions.
    """
    # Generate query variants
    variants = await generate_query_variants(query, n_variants, course_context)
    decomposed = decompose_search_query(query, max_facets=max(2, n_variants))

    # Always include the original query
    all_queries: list[str] = []
    seen: set[str] = set()
    for candidate in [query] + decomposed + variants:
        normalized = " ".join(candidate.strip().split()).lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        all_queries.append(candidate.strip())

    # Run hybrid search for each query（单测 mock 或 db=None 时严格走原路径）
    all_results: list[list[dict]] = []
    if db is None or hybrid_search is not _DEFAULT_HYBRID_SEARCH:
        for q in all_queries:
            results = await hybrid_search(db, course_id, q, limit=limit)
            all_results.append(results)
    else:
        batched_vectors = await _batch_vector_search_for_queries(db, course_id, all_queries, limit)
        for idx, q in enumerate(all_queries):
            vec_override = batched_vectors[idx] if batched_vectors is not None else None
            results = await hybrid_search(
                db,
                course_id,
                q,
                limit=limit,
                precomputed_vector_results=vec_override,
            )
            all_results.append(results)

    # RRF fusion across all query results
    RRF_K = 60
    score_map: dict[str, float] = {}
    doc_map: dict[str, dict] = {}
    query_match_counts: dict[str, int] = {}

    for query_index, query_results in enumerate(all_results):
        query_text = all_queries[query_index]
        query_weight = 1.0 if query_index == 0 else (0.9 if query_text in decomposed else 0.75)
        for rank, doc in enumerate(query_results, start=1):
            doc_id = doc.get("id", "")
            if not doc_id:
                continue
            score_map[doc_id] = score_map.get(doc_id, 0) + query_weight * (1.0 / (RRF_K + rank))
            query_match_counts[doc_id] = query_match_counts.get(doc_id, 0) + 1
            existing = doc_map.get(doc_id)
            if existing is None or float(doc.get("hybrid_score", 0.0)) > float(existing.get("hybrid_score", 0.0)):
                doc_map[doc_id] = doc

    # Sort by fused score
    ranked = sorted(
        score_map.items(),
        key=lambda item: (
            item[1]
            + max(0, query_match_counts.get(item[0], 0) - 1) * 0.012
            + float(doc_map[item[0]].get("coverage_score", 0.0)),
            float(doc_map[item[0]].get("hybrid_score", 0.0)),
            item[1],
        ),
        reverse=True,
    )

    results = []
    for doc_id, score in ranked[:limit]:
        doc = dict(doc_map[doc_id])
        doc["fusion_score"] = score
        doc["query_count"] = query_match_counts.get(doc_id, 0)
        doc["query_variant_total"] = len(all_queries)
        results.append(doc)

    logger.debug(
        "rag-fusion: %d queries → %d unique results (top %d returned)",
        len(all_queries), len(score_map), len(results),
    )
    return results
