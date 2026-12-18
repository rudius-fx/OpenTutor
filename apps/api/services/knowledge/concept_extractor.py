"""M1b 离线增量概念抽取服务（多锚点 + 原文锚点强校验 + 成本上限，绝不进入摄取事务）。"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree, INFO_CATEGORIES
from models.knowledge_graph import ConceptAnchor, KnowledgeEdge, KnowledgeNode
from services.ingestion.identity_match import content_fingerprint

logger = logging.getLogger(__name__)

MIN_EXTRACTABLE_CHARS = 50
MAX_SOURCE_CHARS = 3500
MAX_ANCHOR_SNIPPET_CHARS = 160
MAX_EXISTING_CONCEPTS_HINT = 80
MAX_EXISTING_CONCEPTS_CHARS = 1500
_WHITESPACE_RE = re.compile(r"\s+")
_SENTENCE_BOUNDARY_CHARS = frozenset("\n。！？!?;；")

_BLOOM_LEVELS: dict[str, int] = {
    "remember": 1,
    "understand": 2,
    "apply": 3,
    "analyze": 4,
    "evaluate": 5,
    "create": 6,
}

_INCREMENTAL_EXTRACT_PROMPT = """你是一位严谨的课程知识点抽取专家。请从下面这一节课程笔记中抽取最核心、值得单独做 FSRS 间隔复习（制作闪卡或测验题）的独立考点概念（最多 {max_concepts} 个）。

抽取原则（务必严格遵守）：
1. 宁缺毋滥：{max_concepts} 只是上限而非必须凑满的目标。若本节只围绕 1 个核心主题（例如单个库函数、单个语法点或速查表），只抽 1 个概念即可；若本节无实质可考察知识点，允许返回空数组 []。
2. 禁止碎片化拆条：
   - 不要把单个函数的多条细节拆成多个概念（如把函数的返回值含义、ASCII 差值、操作系统平台差异拆开——应合并为 1 个概念，细节写入 description）。
   - 不要把同类枚举项逐个拆条（如把 %d/%f 等单个格式符、__LINE__/__FILE__ 等单个预定义宏分别拆成概念——应合并为 1 个整体概念）。
   - 不要把一句话类比（如“与 Java/C#/C++ 类似”）、单句平台差异备注或纯代码演示拆成独立概念。
   - 同一节内严禁输出同义重复或高度重叠的概念。
3. 优先复用已有概念：参考下方“本课程已有概念”，若本节内容属于已有概念的深化、补充或新用例，请**原样复用**其概念名（不要另起近义词）；若确属新知识点再起新名。prerequisites 和 related 也可引用已有概念名。

每个概念必须输出如下 JSON 字段：
1. name：简明规范的概念名（中英文均可，与笔记语言一致，2~30 字）
2. description：一句话清晰说明该概念的核心定义、关键规则或易错考点（<= 120 字）
3. source_anchor：必须从下方“章节原文”中**逐字连续摘录**的一段短句（6~120 字，严禁改写、省略中间字符或编造，优先摘录正文说明句）
4. bloom_level：remember | understand | apply | analyze | evaluate | create
5. prerequisites：该概念依赖的前置概念名列表（可为空）
6. related：与该概念紧密相关的概念名列表（可为空）

严格只输出合法的 JSON 数组，不要输出任何额外说明文字。示例：
[
  {{
    "name": "字符串结束符",
    "description": "C 语言中以 '\\\\0' 结尾的字符数组才构成字符串，缺失结束符会导致字符串处理函数越界。",
    "source_anchor": "当一个字符数组的最后一项为 0 或 '\\\\0' 时，意味着这个字符数组为字符串",
    "bloom_level": "understand",
    "prerequisites": ["字符数组"],
    "related": ["string.h"]
  }}
]

本课程已有概念：
{existing_concepts}

章节标题：{title}

章节原文：
{content}"""


def compute_node_concept_cap(content_len: int, max_concepts_per_node: int = 5) -> int:
    """按节点正文长度动态计算概念抽取上限，避免短小节硬凑碎片概念。"""
    if content_len <= 0 or max_concepts_per_node <= 0:
        return 0
    if content_len < 180:
        cap = 1
    elif content_len < 450:
        cap = 2
    elif content_len < 900:
        cap = 3
    elif content_len < 1600:
        cap = 4
    else:
        cap = 5
    return min(cap, max_concepts_per_node)


def _format_existing_concepts_hint(names: list[str]) -> str:
    """将已有概念名格式化为受长度与条数保护的提示串，供跨节复用。"""
    if not names:
        return "（暂无）"
    parts: list[str] = []
    total_chars = 0
    for name in names[:MAX_EXISTING_CONCEPTS_HINT]:
        cleaned = name.strip()
        if not cleaned:
            continue
        sep = 1 if parts else 0
        if total_chars + sep + len(cleaned) > MAX_EXISTING_CONCEPTS_CHARS:
            break
        parts.append(cleaned)
        total_chars += sep + len(cleaned)
    return "、".join(parts) if parts else "（暂无）"


def canonicalize_concept_name(name: str | None) -> str:
    """将概念名归一化为可稳定比对的 canonical 形式（NFKC + 空白折叠 + 小写）。"""
    if not name or not isinstance(name, str):
        return ""
    text = unicodedata.normalize("NFKC", name)
    return _WHITESPACE_RE.sub(" ", text).strip().lower()


def effective_node_sha(node) -> str:
    """返回节点用于增量抽取比对的有效正文指纹，杜绝 None == None 误判。"""
    sha = getattr(node, "content_sha", None)
    if sha:
        return str(sha)
    return content_fingerprint(getattr(node, "content", None))


def is_extractable_content_node(node) -> bool:
    """判断内容树节点是否满足概念抽取门槛（与观测指标共用同一口径）。"""
    if getattr(node, "retired_at", None) is not None:
        return False
    if getattr(node, "content_category", None) in INFO_CATEGORIES:
        return False
    content = (getattr(node, "content", None) or "").strip()
    return len(content) >= MIN_EXTRACTABLE_CHARS


def needs_concept_extraction(node, *, force: bool = False) -> bool:
    """判断节点是否需要进行概念抽取。"""
    if not is_extractable_content_node(node):
        return False
    if force:
        return True
    meta = getattr(node, "metadata_", None) or {}
    extracted_sha = meta.get("concept_extracted_sha")
    if not extracted_sha:
        return True
    return str(extracted_sha) != effective_node_sha(node)


def _normalise_with_span_map(text: str) -> tuple[str, list[tuple[int, int]]]:
    """逐字符执行 NFKC + 空白折叠 + 小写归一化，并记录每个归一化字符对应的原始起止偏移。"""
    norm_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    in_space = False

    for idx, ch in enumerate(text):
        decomposed = unicodedata.normalize("NFKC", ch)
        for sub_ch in decomposed:
            if sub_ch.isspace():
                if not norm_chars:
                    continue
                if not in_space:
                    norm_chars.append(" ")
                    spans.append((idx, idx + 1))
                    in_space = True
            else:
                norm_chars.append(sub_ch.lower())
                spans.append((idx, idx + 1))
                in_space = False

    while norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        spans.pop()

    return "".join(norm_chars), spans


def _extract_surrounding_sentence(source_content: str, start: int, end: int) -> str:
    """从原文命中区间 [start, end) 向左右扩展到最近句界，截断至 MAX_ANCHOR_SNIPPET_CHARS。"""
    left = start
    while left > 0 and source_content[left - 1] not in _SENTENCE_BOUNDARY_CHARS and (start - left) < 80:
        left -= 1
    right = end
    while right < len(source_content) and source_content[right] not in _SENTENCE_BOUNDARY_CHARS and (right - end) < 80:
        right += 1
    snippet = source_content[left:right].strip()
    if len(snippet) > MAX_ANCHOR_SNIPPET_CHARS:
        snippet = snippet[:MAX_ANCHOR_SNIPPET_CHARS].strip()
    return snippet


def verify_source_anchor(
    anchor: str | None,
    source_content: str,
    *,
    concept_name: str = "",
) -> str | None:
    """校验并规范化原文锚点，确保返回值 100% 源自 ``source_content`` 原文。

    1. 精确子串直接命中；
    2. 逐字符 NFKC + 空白折叠 + 大小写不敏感匹配，按偏移映射切取原文片段；
    3. 兜底：若概念名规范化长度 >= 2 且命中原文，截取包含该概念名的原句；
    4. 三步均未命中返回 ``None``（拒收幻觉锚点）。
    """
    if not source_content:
        return None

    # 阶段 1：精确子串命中
    cleaned_anchor = (anchor or "").strip()
    if len(cleaned_anchor) >= 2 and cleaned_anchor in source_content:
        return cleaned_anchor[:MAX_ANCHOR_SNIPPET_CHARS]

    norm_source, spans = _normalise_with_span_map(source_content)
    if not norm_source:
        return None

    # 阶段 2：NFKC + 空白折叠 + 小写不敏感匹配，按偏移回切原文
    if cleaned_anchor:
        norm_anchor, _ = _normalise_with_span_map(cleaned_anchor)
        if len(norm_anchor) >= 2:
            pos = norm_source.find(norm_anchor)
            if pos != -1:
                orig_start = spans[pos][0]
                orig_end = spans[pos + len(norm_anchor) - 1][1]
                matched = source_content[orig_start:orig_end].strip()
                if matched:
                    return matched[:MAX_ANCHOR_SNIPPET_CHARS]

    # 阶段 3：概念名兜底原句（要求规范化长度 >= 2，防止单字随机命中）
    norm_concept = canonicalize_concept_name(concept_name)
    if len(norm_concept) >= 2:
        pos = norm_source.find(norm_concept)
        if pos != -1:
            orig_start = spans[pos][0]
            orig_end = spans[pos + len(norm_concept) - 1][1]
            snippet = _extract_surrounding_sentence(source_content, orig_start, orig_end)
            if snippet:
                return snippet

    return None


def _parse_json_array(raw: str) -> list[dict]:
    """容错解析 LLM 输出的 JSON 数组。"""
    if not raw:
        return []
    start = raw.find("[")
    end = raw.rfind("]") + 1
    if start < 0 or end <= start:
        return []
    parsed = json.loads(raw[start:end])
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


async def _extract_node_via_llm(
    client,
    *,
    title: str,
    content: str,
    max_concepts: int,
    existing_concepts: list[str] | None = None,
) -> list[dict]:
    prompt = _INCREMENTAL_EXTRACT_PROMPT.format(
        max_concepts=max_concepts,
        existing_concepts=_format_existing_concepts_hint(existing_concepts or []),
        title=title or "Untitled",
        content=content[:MAX_SOURCE_CHARS],
    )
    raw, _ = await client.extract(
        "You are a curriculum concept analyst. Output a valid JSON array only.",
        prompt,
    )
    return _parse_json_array(raw)


async def extract_course_concepts_incremental(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    dry_run: bool = False,
    force: bool = False,
    max_nodes: int = 10,
    max_concepts_per_node: int = 5,
    max_concepts_per_run: int = 30,
    llm_client=None,
) -> dict:
    """对课程执行离线增量概念抽取（多锚点 + 原文强校验 + 成本上限）。"""
    all_nodes = (
        await db.execute(
            select(CourseContentTree)
            .where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
                CourseContentTree.content.is_not(None),
            )
            .order_by(
                CourseContentTree.level,
                CourseContentTree.order_index,
                CourseContentTree.created_at,
            )
        )
    ).scalars().all()

    extractable = [n for n in all_nodes if is_extractable_content_node(n)]
    pending: list[CourseContentTree] = []
    skipped_unchanged = 0
    for node in extractable:
        if needs_concept_extraction(node, force=force):
            pending.append(node)
        else:
            skipped_unchanged += 1

    selected = pending[: max(1, max_nodes)] if max_nodes > 0 else []

    if not selected:
        return {
            "course_id": str(course_id),
            "dry_run": dry_run,
            "nodes_scanned": len(extractable),
            "nodes_skipped_unchanged": skipped_unchanged,
            "nodes_selected": 0,
            "nodes_extracted": 0,
            "concepts_created": 0,
            "concepts_reused": 0,
            "anchors_created": 0,
            "anchors_updated": 0,
            "anchors_pruned": 0,
            "edges_created": 0,
            "anchor_verification_failures": 0,
            "extraction_errors": 0,
            "truncated_by_budget": False,
            "preview_concepts": [],
        }

    client = llm_client
    if client is None:
        from services.llm.router import get_llm_client

        client = get_llm_client("fast")

    # 预加载课程已有概念（兼容历史 canonical_name IS NULL）
    existing_kn = (
        await db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == course_id))
    ).scalars().all()
    canonical_to_node: dict[str, KnowledgeNode] = {}
    for kn in existing_kn:
        canon = kn.canonical_name or canonicalize_concept_name(kn.name)
        if canon and canon not in canonical_to_node:
            canonical_to_node[canon] = kn

    # 预加载已有锚点与边
    existing_anchors = (
        await db.execute(
            select(ConceptAnchor)
            .join(KnowledgeNode, ConceptAnchor.knowledge_node_id == KnowledgeNode.id)
            .where(KnowledgeNode.course_id == course_id)
        )
    ).scalars().all()
    anchor_by_pair: dict[tuple[uuid.UUID, uuid.UUID], ConceptAnchor] = {
        (a.knowledge_node_id, a.content_node_id): a for a in existing_anchors
    }

    existing_edges = (
        await db.execute(
            select(KnowledgeEdge)
            .join(KnowledgeNode, KnowledgeEdge.source_id == KnowledgeNode.id)
            .where(KnowledgeNode.course_id == course_id)
        )
    ).scalars().all()
    seen_edges: set[tuple[uuid.UUID, uuid.UUID, str]] = {
        (e.source_id, e.target_id, e.relation_type) for e in existing_edges
    }

    nodes_extracted = 0
    concepts_created = 0
    concepts_reused = 0
    anchors_created = 0
    anchors_updated = 0
    anchors_pruned = 0
    edges_created = 0
    anchor_verification_failures = 0
    extraction_errors = 0
    truncated_by_budget = False
    preview_concepts: list[dict] = []
    pending_edge_specs: list[tuple[str, list[str], list[str]]] = []

    # dry_run 模拟集合，避免在同一次 dry_run 内重复计为 created
    dry_seen_canonicals: set[str] = set(canonical_to_node.keys())
    known_concept_names: list[str] = [kn.name for kn in canonical_to_node.values() if kn.name]
    llm_seen_canonicals: set[str] = set(canonical_to_node.keys())

    # 阶段 1：仅执行 LLM 网络调用（零 DB 写操作，避免在 SQLite 中边持写锁边等几十秒网络 IO 导致并发写 503）
    extracted_batches: list[tuple[CourseContentTree, str, int, list[dict]]] = []
    estimated_new_concepts = 0
    for content_node in selected:
        source_text = content_node.content or ""
        eff_sha = effective_node_sha(content_node)
        node_cap = compute_node_concept_cap(len(source_text.strip()), max_concepts_per_node)
        if node_cap <= 0:
            continue
        try:
            raw_items = await _extract_node_via_llm(
                client,
                title=content_node.title or "",
                content=source_text,
                max_concepts=node_cap,
                existing_concepts=known_concept_names,
            )
        except Exception as exc:
            logger.warning("Concept extraction failed for node %s: %s", content_node.id, exc)
            extraction_errors += 1
            continue

        extracted_batches.append((content_node, eff_sha, node_cap, raw_items))
        for item in raw_items[:node_cap]:
            raw_name = (item.get("name") or "").strip()
            canon = canonicalize_concept_name(raw_name)
            if not raw_name or not canon or len(raw_name) > 200 or canon in llm_seen_canonicals:
                continue
            if verify_source_anchor(item.get("source_anchor"), source_text, concept_name=raw_name):
                llm_seen_canonicals.add(canon)
                known_concept_names.append(raw_name)
                estimated_new_concepts += 1
        if estimated_new_concepts >= max_concepts_per_run:
            break

    # 阶段 2：短事务集中落库（毫秒级持有 SQLite 写锁）
    for content_node, eff_sha, node_cap, raw_items in extracted_batches:
        source_text = content_node.content or ""
        node_truncated = False
        touched_kn_ids: set[uuid.UUID] = set()
        seen_in_node: set[str] = set()

        for item in raw_items[:node_cap]:
            raw_name = (item.get("name") or "").strip()
            canon = canonicalize_concept_name(raw_name)
            if not raw_name or not canon or len(raw_name) > 200 or canon in seen_in_node:
                continue
            seen_in_node.add(canon)

            verified_anchor = verify_source_anchor(
                item.get("source_anchor"),
                source_text,
                concept_name=raw_name,
            )
            if not verified_anchor:
                anchor_verification_failures += 1
                continue

            bloom_raw = str(item.get("bloom_level") or "understand").strip().lower()
            bloom_level = _BLOOM_LEVELS.get(bloom_raw, 2)
            description = str(item.get("description") or "").strip()[:500]
            prereqs = [str(p).strip() for p in (item.get("prerequisites") or []) if isinstance(p, str) and p.strip()]
            related = [str(r).strip() for r in (item.get("related") or []) if isinstance(r, str) and r.strip()]

            if dry_run:
                is_existing = canon in dry_seen_canonicals
                if is_existing:
                    concepts_reused += 1
                else:
                    if concepts_created >= max_concepts_per_run:
                        node_truncated = True
                        truncated_by_budget = True
                        break
                    concepts_created += 1
                    dry_seen_canonicals.add(canon)
                    known_concept_names.append(raw_name)
                preview_concepts.append(
                    {
                        "name": raw_name,
                        "canonical_name": canon,
                        "description": description,
                        "source_anchor": verified_anchor,
                        "content_node_id": str(content_node.id),
                        "chapter_title": content_node.title,
                        "action": "reuse" if is_existing else "create",
                        "bloom_level": bloom_level,
                    }
                )
                continue

            kn = canonical_to_node.get(canon)
            if kn is None:
                if concepts_created >= max_concepts_per_run:
                    node_truncated = True
                    truncated_by_budget = True
                    break
                kn = KnowledgeNode(
                    id=uuid.uuid4(),
                    course_id=course_id,
                    name=raw_name,
                    canonical_name=canon,
                    description=description or None,
                    content_node_id=content_node.id,
                    metadata_={
                        "source": "incremental_extracted",
                        "bloom_level": bloom_level,
                        "bloom_label": bloom_raw if bloom_raw in _BLOOM_LEVELS else "understand",
                    },
                )
                db.add(kn)
                await db.flush()
                canonical_to_node[canon] = kn
                known_concept_names.append(kn.name)
                concepts_created += 1
                is_primary_anchor = True
            else:
                if not kn.canonical_name:
                    kn.canonical_name = canon
                if not kn.content_node_id:
                    kn.content_node_id = content_node.id
                concepts_reused += 1
                is_primary_anchor = False

            touched_kn_ids.add(kn.id)
            pair = (kn.id, content_node.id)
            existing_anchor = anchor_by_pair.get(pair)
            if existing_anchor is None:
                anchor_row = ConceptAnchor(
                    id=uuid.uuid4(),
                    knowledge_node_id=kn.id,
                    content_node_id=content_node.id,
                    source_anchor=verified_anchor,
                    content_sha=eff_sha,
                    is_primary=is_primary_anchor,
                )
                db.add(anchor_row)
                anchor_by_pair[pair] = anchor_row
                anchors_created += 1
            else:
                existing_anchor.source_anchor = verified_anchor
                existing_anchor.content_sha = eff_sha
                anchors_updated += 1

            pending_edge_specs.append((canon, prereqs, related))
            preview_concepts.append(
                {
                    "id": str(kn.id),
                    "name": kn.name,
                    "canonical_name": canon,
                    "description": kn.description or "",
                    "source_anchor": verified_anchor,
                    "content_node_id": str(content_node.id),
                    "chapter_title": content_node.title,
                    "action": "create" if is_primary_anchor else "reuse",
                    "bloom_level": bloom_level,
                }
            )

        nodes_extracted += 1

        if not dry_run and not node_truncated:
            # 完整重抽后清理该内容节点上已过期的陈旧锚点（保留 KnowledgeNode 本身）
            stale_pairs = [
                pair
                for pair, anc in anchor_by_pair.items()
                if pair[1] == content_node.id
                and pair[0] not in touched_kn_ids
                and anc.content_sha != eff_sha
            ]
            for stale_pair in stale_pairs:
                stale_anc = anchor_by_pair.pop(stale_pair)
                await db.delete(stale_anc)
                anchors_pruned += 1

            content_node.metadata_ = {
                **(content_node.metadata_ or {}),
                "concept_extracted_sha": eff_sha,
            }

        if truncated_by_budget:
            break

    # 写入关系边并对 prerequisite 做 DAG 断环校验
    if not dry_run and pending_edge_specs:
        new_prereq_edges: list[KnowledgeEdge] = []
        for source_canon, prereqs, related in pending_edge_specs:
            src_kn = canonical_to_node.get(source_canon)
            if src_kn is None:
                continue
            for p_name in prereqs:
                tgt_kn = canonical_to_node.get(canonicalize_concept_name(p_name))
                if tgt_kn is None or tgt_kn.id == src_kn.id:
                    continue
                edge_key = (src_kn.id, tgt_kn.id, "prerequisite")
                if edge_key in seen_edges:
                    continue
                seen_edges.add(edge_key)
                edge = KnowledgeEdge(
                    id=uuid.uuid4(),
                    source_id=src_kn.id,
                    target_id=tgt_kn.id,
                    relation_type="prerequisite",
                )
                db.add(edge)
                new_prereq_edges.append(edge)
                edges_created += 1
            for r_name in related:
                tgt_kn = canonical_to_node.get(canonicalize_concept_name(r_name))
                if tgt_kn is None or tgt_kn.id == src_kn.id:
                    continue
                edge_key = (src_kn.id, tgt_kn.id, "related")
                if edge_key in seen_edges:
                    continue
                seen_edges.add(edge_key)
                db.add(
                    KnowledgeEdge(
                        id=uuid.uuid4(),
                        source_id=src_kn.id,
                        target_id=tgt_kn.id,
                        relation_type="related",
                    )
                )
                edges_created += 1

        if new_prereq_edges:
            from services.loom_graph import resolve_prerequisite_cycles

            all_prereq = [e for e in existing_edges if e.relation_type == "prerequisite"] + new_prereq_edges
            all_node_ids = {kn.id for kn in canonical_to_node.values()}
            _cycles, broken = resolve_prerequisite_cycles(all_node_ids, all_prereq)
            for edge in broken:
                if edge in new_prereq_edges:
                    db.expunge(edge)
                    edges_created = max(0, edges_created - 1)

        await db.flush()

    return {
        "course_id": str(course_id),
        "dry_run": dry_run,
        "nodes_scanned": len(extractable),
        "nodes_skipped_unchanged": skipped_unchanged,
        "nodes_selected": len(selected),
        "nodes_extracted": nodes_extracted,
        "concepts_created": concepts_created,
        "concepts_reused": concepts_reused,
        "anchors_created": anchors_created,
        "anchors_updated": anchors_updated,
        "anchors_pruned": anchors_pruned,
        "edges_created": edges_created,
        "anchor_verification_failures": anchor_verification_failures,
        "extraction_errors": extraction_errors,
        "truncated_by_budget": truncated_by_budget,
        "preview_concepts": preview_concepts,
    }
