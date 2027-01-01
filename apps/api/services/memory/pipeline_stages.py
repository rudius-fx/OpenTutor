"""Memory pipeline stages: consolidate and retrieve.

Stage 2 (consolidate) — deduplication via word overlap + cosine similarity, importance decay.
Stage 3 (retrieve) — hybrid BM25 + vector search with RRF fusion.

Extracted from pipeline.py to keep each file focused on a single concern.
"""

import asyncio
import json
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.memory import ConversationMemory
from services.search.compat import cosine_similarity

from .pipeline import generate_embedding

logger = logging.getLogger(__name__)

_cosine_similarity = cosine_similarity

# ── Stage 2: CONSOLIDATE ──

# Single decay constant: 90 days half-life for all memory types
DECAY_HALF_LIFE_DAYS = 90
_CONSOLIDATE_WINDOW_LIMIT = 500


def _compute_memory_merges(
    mem_snapshots: list[tuple[uuid.UUID, str, str, float, Any]],
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """纯 CPU 计算记忆词重合预筛与余弦相似度去重配对，供 asyncio.to_thread 调用。"""
    word_sets = [set((summary or "").lower().split()) for _, _, summary, _, _ in mem_snapshots]
    candidates: list[tuple[int, int, float]] = []
    removed: set[uuid.UUID] = set()
    n = len(mem_snapshots)

    for i in range(n):
        mid_a, mtype_a, _, _, _ = mem_snapshots[i]
        if mid_a in removed or len(word_sets[i]) < 3:
            continue
        words_a = word_sets[i]
        for j in range(i + 1, n):
            mid_b, mtype_b, _, _, _ = mem_snapshots[j]
            if mid_b in removed or mtype_a != mtype_b or len(word_sets[j]) < 3:
                continue
            words_b = word_sets[j]
            min_len = len(words_a) if len(words_a) < len(words_b) else len(words_b)
            overlap = len(words_a & words_b) / min_len
            if overlap >= 0.5:
                candidates.append((i, j, overlap))

    merged_id_pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
    for i, j, word_overlap in candidates:
        mid_a, _, _, imp_a, emb_a = mem_snapshots[i]
        mid_b, _, _, imp_b, emb_b = mem_snapshots[j]
        if mid_a in removed or mid_b in removed:
            continue
        is_duplicate = False
        if emb_a and emb_b:
            similarity = _cosine_similarity(emb_a, emb_b)
            if similarity >= 0.85:
                is_duplicate = True
        elif word_overlap >= 0.7:
            is_duplicate = True
        if is_duplicate:
            if imp_b >= imp_a:
                keeper_id, loser_id = mid_b, mid_a
            else:
                keeper_id, loser_id = mid_a, mid_b
            merged_id_pairs.append((keeper_id, loser_id))
            removed.add(loser_id)
    return merged_id_pairs


async def consolidate_memories(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
) -> dict:
    """Stage 2: Consolidate memories — deduplicate and decay.

    Simplified:
    - Bounded window (up to 500 newest active memories per pass)
    - Word overlap pre-filter (threshold 0.5) + cosine similarity (0.85) offloaded via to_thread
    - Single importance decay rate (90 days half-life for all types)
    """
    query = select(ConversationMemory).where(
        ConversationMemory.user_id == user_id,
        ConversationMemory.dismissed_at.is_(None),
    )
    if course_id:
        query = query.where(ConversationMemory.course_id == course_id)
    query = query.order_by(ConversationMemory.created_at.desc()).limit(_CONSOLIDATE_WINDOW_LIMIT)

    result = await db.execute(query)
    memories = list(result.scalars().all())

    if len(memories) < 2:
        return {"deduped": 0, "decayed": 0}

    mem_by_id = {m.id: m for m in memories}
    snapshots = [
        (m.id, m.memory_type, m.summary, float(m.importance or 0.0), m.embedding)
        for m in memories
    ]
    merged_id_pairs = await asyncio.to_thread(_compute_memory_merges, snapshots)
    removed: set[uuid.UUID] = {loser_id for _, loser_id in merged_id_pairs}

    # Apply merges: boost keeper importance and accumulate access counts
    for keeper_id, loser_id in merged_id_pairs:
        keeper = mem_by_id[keeper_id]
        loser = mem_by_id[loser_id]
        keeper.importance = min(1.0, keeper.importance + loser.importance * 0.3)
        keeper.access_count = (keeper.access_count or 0) + (loser.access_count or 0)
        meta = dict(keeper.metadata_json or {})
        meta["merge_count"] = meta.get("merge_count", 1) + 1
        meta["last_merged_at"] = datetime.now(timezone.utc).isoformat()
        keeper.metadata_json = meta

    for mem in memories:
        if mem.id in removed:
            await db.delete(mem)

    # Importance decay (single rate for all types)
    now = datetime.now(timezone.utc)
    decayed_count = 0
    for mem in memories:
        if mem.id in removed:
            continue
        days = (now - mem.created_at).total_seconds() / 86400
        decay = math.exp(-days / DECAY_HALF_LIFE_DAYS)
        new_importance = mem.importance * decay
        if new_importance < 0.1:
            await db.delete(mem)
            decayed_count += 1
        elif abs(new_importance - mem.importance) > 0.01:
            mem.importance = new_importance

    await db.flush()
    return {"deduped": len(removed), "decayed": decayed_count}


# ── Stage 3: RETRIEVE (Hybrid BM25 + Vector Search) ──

# Hybrid search weights
VECTOR_WEIGHT = 0.7
BM25_WEIGHT = 0.3
# RRF scores are tiny (max ~0.016 for rank-1 in both searches with K=60).
# Use an RRF-appropriate threshold (~25% of theoretical max).
RRF_MIN_SCORE = 0.004


async def retrieve_memories(
    db: AsyncSession,
    user_id: uuid.UUID,
    query: str,
    course_id: uuid.UUID | None = None,
    limit: int = 5,
    memory_types: list[str] | None = None,
) -> list[dict]:
    """Stage 3: Hybrid BM25 + Vector retrieval with RRF fusion.

    - Keyword retrieval via lightweight BM25-style fallback (weight 0.3)
    - Vector cosine similarity in Python (weight 0.7)
    - RRF fusion ranking
    - minScore filtering (RRF_MIN_SCORE = 0.004, ~25% of theoretical max)
    """
    bm25_results = await _bm25_memory_search(db, user_id, query, course_id, limit * 2, memory_types)
    vector_results = await _vector_memory_search(db, user_id, query, course_id, limit * 2, memory_types)

    # RRF fusion
    RRF_K = 60
    score_map: dict[str, float] = {}
    doc_map: dict[str, dict] = {}

    for rank, doc in enumerate(bm25_results, start=1):
        doc_id = doc["id"]
        score_map[doc_id] = score_map.get(doc_id, 0) + BM25_WEIGHT / (RRF_K + rank)
        doc_map[doc_id] = doc

    for rank, doc in enumerate(vector_results, start=1):
        doc_id = doc["id"]
        score_map[doc_id] = score_map.get(doc_id, 0) + VECTOR_WEIGHT / (RRF_K + rank)
        doc_map[doc_id] = doc

    ranked = sorted(score_map.items(), key=lambda x: x[1], reverse=True)

    results = []
    for doc_id, score in ranked[:limit]:
        if score < RRF_MIN_SCORE:
            continue
        doc = doc_map[doc_id]
        doc["hybrid_score"] = score
        results.append(doc)

    # 检索路径保持纯只读，不再在未 commit 的只读会话中执行 UPDATE access_count 抢占 SQLite 写锁
    return results


async def _vector_memory_search(
    db: AsyncSession,
    user_id: uuid.UUID,
    query: str,
    course_id: uuid.UUID | None,
    limit: int,
    memory_types: list[str] | None,
) -> list[dict]:
    """Vector similarity search on memory embeddings."""
    query_embedding = await generate_embedding(query)
    if not query_embedding:
        return []

    base_query = (
        select(ConversationMemory)
        .where(
            ConversationMemory.user_id == user_id,
            ConversationMemory.embedding.isnot(None),
            ConversationMemory.dismissed_at.is_(None),
        )
    )
    if course_id:
        base_query = base_query.where(ConversationMemory.course_id == course_id)
    if memory_types:
        base_query = base_query.where(ConversationMemory.memory_type.in_(memory_types))

    result = await db.execute(base_query)
    memories = result.scalars().all()

    scored = []
    for mem in memories:
        emb = mem.embedding
        if isinstance(emb, str):
            try:
                emb = json.loads(emb)
            except (json.JSONDecodeError, TypeError):
                continue
        if not emb:
            continue
        sim = _cosine_similarity(query_embedding, emb)
        if sim > 0.3:
            scored.append({
                "id": str(mem.id),
                "summary": mem.summary,
                "memory_type": mem.memory_type,
                "importance": mem.importance,
                "similarity": sim,
                "category": mem.category,
                "created_at": mem.created_at.isoformat(),
                "source": "vector",
            })
    scored.sort(key=lambda x: x["similarity"], reverse=True)
    return scored[:limit]


async def _bm25_memory_search(
    db: AsyncSession,
    user_id: uuid.UUID,
    query: str,
    course_id: uuid.UUID | None,
    limit: int,
    memory_types: list[str] | None,
) -> list[dict]:
    """BM25 keyword search on memory content."""
    # SQLite mode: simple keyword matching fallback
    search_words = query.lower().split()[:5]
    base_query = (
        select(ConversationMemory)
        .where(
            ConversationMemory.user_id == user_id,
            ConversationMemory.dismissed_at.is_(None),
        )
    )
    if course_id:
        base_query = base_query.where(ConversationMemory.course_id == course_id)
    if memory_types:
        base_query = base_query.where(ConversationMemory.memory_type.in_(memory_types))

    result = await db.execute(
        base_query.order_by(ConversationMemory.importance.desc()).limit(limit * 2)
    )
    memories = result.scalars().all()

    scored = []
    for mem in memories:
        words = mem.summary.lower().split()
        score = sum(1 for w in search_words if w in words) / max(len(search_words), 1)
        if score > 0:
            scored.append({
                "id": str(mem.id),
                "summary": mem.summary,
                "memory_type": mem.memory_type,
                "importance": mem.importance,
                "bm25_rank": score,
                "category": mem.category,
                "created_at": mem.created_at.isoformat(),
                "source": "keyword_fallback",
            })

    scored.sort(key=lambda x: x["bm25_rank"], reverse=True)
    return scored[:limit]
