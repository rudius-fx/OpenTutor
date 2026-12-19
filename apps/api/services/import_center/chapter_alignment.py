"""v0.30.0 章节目录抽取、智能对齐与排序引擎。

核心约定：
1. 默认 ``reorder_by_file=False``：严格保留课程现有章节的相对顺序绝不打乱；
   新章节优先继承锚点（最近已匹配前驱/后继）的 ``parent_id`` 与 ``level``，
   并在该 ``parent_id`` 兄弟集合内按锚点位置插入（无锚点则追加至末尾）。
2. 显式 ``reorder_by_file=True``：仅在同一 ``parent_id`` 兄弟集合内按文件章节顺序重排
   ``order_index``；未在文件中出现的已有章节保留原有相对顺序排在末尾，绝不删除/退休。
3. 新建节点统一调用 ``new_identity_key()`` 生成跨同步稳定的唯一 ``identity_key``。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree, INFO_CATEGORIES
from services.ingestion.identity_match import new_identity_key

_CHAPTER_HEADING_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Markdown 标题（仅 1~2 级作为章节）
    re.compile(r"^\s*#{1,2}\s+(.+?)\s*$"),
    # 中文：第X章 / 第X讲 / 第X单元 / 第X篇
    re.compile(
        r"^\s*(第\s*[0-9一二三四五六七八九十百零两]+\s*[章讲单元篇部]\s*(?:[:：、.\-\s].*)?)$"
    ),
    # 英文：Chapter N / Unit N / Module N
    re.compile(
        r"^\s*((?:Chapter|Unit|Module|Part)\s+\d+\b.*)$",
        re.IGNORECASE,
    ),
)

_PREFIX_STRIP_RE = re.compile(
    r"^(?:#{1,6}\s*|"
    r"第\s*[0-9一二三四五六七八九十百零两]+\s*[章讲单元篇部节]\s*[:：、.\-\s]*|"
    r"(?:chapter|unit|module|part|section)\s*\d+\s*[:：.\-\s]*|"
    r"\d+(?:\.\d+)*\s*[.、:：\-]\s*)",
    re.IGNORECASE,
)

_IGNORED_CHAPTER_TITLES = frozenset(
    {
        "目录",
        "前言",
        "序言",
        "致谢",
        "附录",
        "参考文献",
        "参考答案",
        "答案",
        "答案解析",
        "答案与解析",
        "习题答案",
        "contents",
        "table of contents",
        "preface",
        "appendix",
        "references",
        "answer key",
        "answers",
        "solutions",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


@dataclass(frozen=True)
class ExtractedChapter:
    """从导入文本中抽取出的章节条目及其字符偏移范围。"""

    title: str
    normalized_key: str
    start_offset: int
    end_offset: int


def normalize_chapter_key(title: str) -> str:
    """去除章节编号前缀与空白标点，提取用于匹配的核心标题键。"""
    cleaned = (title or "").strip()
    cleaned = re.sub(r"\s*\.{2,}\s*\d+\s*$", "", cleaned)  # 去掉目录页码 "...... 12"
    cleaned = _PREFIX_STRIP_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"[\s\-_—:：,，.。()（）\[\]【】《》\"'`]+", "", cleaned).lower()
    return cleaned


def _chapter_tokens(title: str) -> set[str]:
    key = normalize_chapter_key(title)
    if not key:
        return set()
    return set(_TOKEN_RE.findall(key))


def chapter_similarity(title_a: str, title_b: str) -> float:
    """计算两个章节标题的相似度（0.0 ~ 1.0）。"""
    key_a = normalize_chapter_key(title_a)
    key_b = normalize_chapter_key(title_b)
    if not key_a or not key_b:
        return 0.0
    if key_a == key_b:
        return 1.0
    if len(key_a) >= 2 and len(key_b) >= 2 and (key_a in key_b or key_b in key_a):
        shorter = min(len(key_a), len(key_b))
        longer = max(len(key_a), len(key_b))
        return round(0.7 + 0.25 * (shorter / longer), 3)
    tok_a = _chapter_tokens(title_a)
    tok_b = _chapter_tokens(title_b)
    if not tok_a or not tok_b:
        return 0.0
    inter = len(tok_a & tok_b)
    union = len(tok_a | tok_b)
    return round(inter / union, 3) if union else 0.0


def extract_chapters_from_text(text: str) -> list[ExtractedChapter]:
    """从纯文本/Markdown 中抽取章节目录标题及其文本范围。"""
    if not text or not text.strip():
        return []

    raw_hits: list[tuple[str, str, int]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if 2 <= len(stripped) <= 100:
            matched_title: str | None = None
            for pat in _CHAPTER_HEADING_PATTERNS:
                m = pat.match(stripped)
                if m:
                    candidate = re.sub(r"\s*\.{2,}\s*\d+\s*$", "", m.group(1).strip()).strip()
                    # 排除明显像题干的行（如末尾带问号或含选项）
                    if candidate.endswith(("?", "？")) or "A." in candidate or "A、" in candidate:
                        break
                    matched_title = candidate
                    break
            if matched_title:
                norm_key = normalize_chapter_key(matched_title)
                if norm_key and norm_key not in _IGNORED_CHAPTER_TITLES:
                    raw_hits.append((matched_title, norm_key, offset))
        offset += len(line)

    if not raw_hits:
        return []

    # 合并重复出现（如目录页 + 正文均出现）但保留首次正文顺序与各自区间
    chapters: list[ExtractedChapter] = []
    for idx, (title, norm_key, start) in enumerate(raw_hits):
        end = raw_hits[idx + 1][2] if idx + 1 < len(raw_hits) else len(text)
        chapters.append(
            ExtractedChapter(
                title=title,
                normalized_key=norm_key,
                start_offset=start,
                end_offset=end,
            )
        )
    return chapters


def deduplicate_file_chapters(chapters: list[ExtractedChapter]) -> list[str]:
    """按出现顺序去重章节标题（基于 normalized_key）。"""
    seen: set[str] = set()
    out: list[str] = []
    for ch in chapters:
        if ch.normalized_key in seen:
            continue
        seen.add(ch.normalized_key)
        out.append(ch.title)
    return out


def _pick_default_parent_and_level(
    existing_nodes: list[CourseContentTree],
) -> tuple[uuid.UUID | None, int]:
    """确定无匹配锚点时新章节应挂载的 (parent_id, level)。"""
    eligible = [
        n
        for n in existing_nodes
        if n.retired_at is None and (n.content_category or "") not in INFO_CATEGORIES
    ]
    if not eligible:
        return None, 0
    # 优先选择章节层（level == 1 优先于 level == 0，因为常见结构为 root(0)->chapter(1)）
    level1 = [n for n in eligible if n.level == 1]
    pool = level1 if level1 else [n for n in eligible if n.level == 0] or eligible
    parent_counts = Counter(n.parent_id for n in pool)
    best_parent = parent_counts.most_common(1)[0][0]
    sample_level = next((n.level for n in pool if n.parent_id == best_parent), 0)
    return best_parent, sample_level


def build_chapter_alignment_plan(
    file_chapter_titles: list[str],
    existing_nodes: list[CourseContentTree],
    *,
    reorder_by_file: bool = False,
) -> dict[str, Any]:
    """生成文件章节与课程现有章节的对齐草案。

    - 默认 ``reorder_by_file=False``：绝不打乱已有章节顺序，新章节按锚点插入。
    - ``reorder_by_file=True``：标记将在同 parent_id 兄弟内按文件顺序重排。
    """
    active_nodes = [
        n
        for n in existing_nodes
        if n.retired_at is None and (n.content_category or "") not in INFO_CATEGORIES
    ]
    # 优先匹配章节层节点（level <= 1），若无则退回全部知识节点
    candidate_nodes = [n for n in active_nodes if n.level <= 1] or active_nodes
    candidate_nodes.sort(key=lambda n: (n.level, n.order_index, n.created_at or 0))

    # 1. 高置信优先的一对一匹配（阈值 >= 0.55）
    scored_pairs: list[tuple[float, int, CourseContentTree]] = []
    for f_idx, f_title in enumerate(file_chapter_titles):
        for node in candidate_nodes:
            sim = chapter_similarity(f_title, node.title)
            if sim >= 0.55:
                scored_pairs.append((sim, f_idx, node))
    scored_pairs.sort(key=lambda item: (-item[0], item[1]))

    matched_by_fidx: dict[int, tuple[CourseContentTree, float]] = {}
    claimed_node_ids: set[uuid.UUID] = set()
    for sim, f_idx, node in scored_pairs:
        if f_idx in matched_by_fidx or node.id in claimed_node_ids:
            continue
        matched_by_fidx[f_idx] = (node, sim)
        claimed_node_ids.add(node.id)

    default_parent_id, default_level = _pick_default_parent_and_level(active_nodes)

    # 2. 为每个文件章节构建对齐项与锚点定位
    items: list[dict[str, Any]] = []
    for f_idx, f_title in enumerate(file_chapter_titles):
        if f_idx in matched_by_fidx:
            node, sim = matched_by_fidx[f_idx]
            items.append(
                {
                    "file_title": f_title,
                    "normalized_key": normalize_chapter_key(f_title),
                    "action": "match",
                    "matched_node_id": str(node.id),
                    "matched_node_title": node.title,
                    "confidence": sim,
                    "parent_id": str(node.parent_id) if node.parent_id else None,
                    "level": node.level,
                    "insert_after_node_id": None,
                    "insert_before_node_id": None,
                }
            )
            continue

        # 寻找文件内最近的已匹配前驱；若无前驱则找最近已匹配后继
        prev_anchor: CourseContentTree | None = None
        for back in range(f_idx - 1, -1, -1):
            if back in matched_by_fidx:
                prev_anchor = matched_by_fidx[back][0]
                break

        next_anchor: CourseContentTree | None = None
        if prev_anchor is None:
            for fwd in range(f_idx + 1, len(file_chapter_titles)):
                if fwd in matched_by_fidx:
                    next_anchor = matched_by_fidx[fwd][0]
                    break

        anchor = prev_anchor or next_anchor
        target_parent = anchor.parent_id if anchor is not None else default_parent_id
        target_level = anchor.level if anchor is not None else default_level

        items.append(
            {
                "file_title": f_title,
                "normalized_key": normalize_chapter_key(f_title),
                "action": "create",
                "matched_node_id": None,
                "matched_node_title": None,
                "confidence": 0.0,
                "parent_id": str(target_parent) if target_parent else None,
                "level": target_level,
                "insert_after_node_id": str(prev_anchor.id) if prev_anchor else None,
                "insert_before_node_id": str(next_anchor.id) if (prev_anchor is None and next_anchor) else None,
            }
        )

    return {
        "reorder_by_file": bool(reorder_by_file),
        "matched_count": sum(1 for it in items if it["action"] == "match"),
        "new_count": sum(1 for it in items if it["action"] == "create"),
        "existing_count": len(candidate_nodes),
        "items": items,
    }


def _parse_uuid_or_none(raw: Any) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None


async def apply_chapter_alignment_plan(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    plan: dict[str, Any],
    reorder_by_file: bool = False,
    create_new_chapters: bool = True,
) -> dict[str, Any]:
    """将章节对齐方案落库（调用方应立即 commit 以释放 SQLite 写锁）。

    返回 ``{"title_to_node_id": dict[str, str], "created_count": int, "matched_count": int, "reordered": bool}``。
    """
    items = plan.get("items") if isinstance(plan, dict) else None
    if not isinstance(items, list) or not items:
        return {
            "title_to_node_id": {},
            "created_count": 0,
            "matched_count": 0,
            "reordered": False,
        }

    # 重新加载当前课程全部未退休节点（天然支持重试幂等）
    existing_rows = (
        await db.execute(
            select(CourseContentTree)
            .where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
            .order_by(CourseContentTree.order_index, CourseContentTree.created_at)
        )
    ).scalars().all()
    node_by_id: dict[uuid.UUID, CourseContentTree] = {n.id: n for n in existing_rows}
    existing_by_key: dict[str, CourseContentTree] = {}
    for n in existing_rows:
        k = normalize_chapter_key(n.title)
        if k and k not in existing_by_key:
            existing_by_key[k] = n

    # 按 parent_id 分组维护兄弟列表
    siblings_by_parent: dict[uuid.UUID | None, list[CourseContentTree]] = {}
    for n in existing_rows:
        siblings_by_parent.setdefault(n.parent_id, []).append(n)

    title_to_node_id: dict[str, str] = {}
    file_order_ids_by_parent: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    created_count = 0
    matched_count = 0
    affected_parents: set[uuid.UUID | None] = set()

    # 记录同一个前驱锚点后面连续插入的新章节，保持它们在文件中的相对顺序
    last_inserted_after: dict[uuid.UUID, uuid.UUID] = {}

    for item in items:
        if not isinstance(item, dict):
            continue
        file_title = str(item.get("file_title") or "").strip()
        if not file_title:
            continue
        norm_key = str(item.get("normalized_key") or normalize_chapter_key(file_title))
        action = str(item.get("action") or "create")

        matched_id = _parse_uuid_or_none(item.get("matched_node_id"))
        if action == "match" and matched_id and matched_id in node_by_id:
            node = node_by_id[matched_id]
            title_to_node_id[file_title] = str(node.id)
            if norm_key:
                title_to_node_id[norm_key] = str(node.id)
            file_order_ids_by_parent.setdefault(node.parent_id, []).append(node.id)
            matched_count += 1
            continue

        # 幂等保护：若之前半途重试时已创建同名节点，则直接复用
        if norm_key and norm_key in existing_by_key:
            reused = existing_by_key[norm_key]
            title_to_node_id[file_title] = str(reused.id)
            title_to_node_id[norm_key] = str(reused.id)
            file_order_ids_by_parent.setdefault(reused.parent_id, []).append(reused.id)
            matched_count += 1
            continue

        if not create_new_chapters:
            continue

        target_parent = _parse_uuid_or_none(item.get("parent_id"))
        if target_parent is not None and target_parent not in node_by_id:
            target_parent = None
        target_level = int(item.get("level") if item.get("level") is not None else (0 if target_parent is None else 1))

        new_node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course_id,
            parent_id=target_parent,
            title=file_title[:500],
            content=None,
            level=target_level,
            order_index=0,
            source_file="unified_import_center",
            source_type="import_center",
            content_category="textbook",
            identity_key=new_identity_key(),
        )
        db.add(new_node)
        node_by_id[new_node.id] = new_node
        if norm_key:
            existing_by_key[norm_key] = new_node

        sibs = siblings_by_parent.setdefault(target_parent, [])
        after_id = _parse_uuid_or_none(item.get("insert_after_node_id"))
        before_id = _parse_uuid_or_none(item.get("insert_before_node_id"))

        inserted = False
        if after_id is not None:
            effective_after = last_inserted_after.get(after_id, after_id)
            for idx, sib in enumerate(sibs):
                if sib.id == effective_after:
                    sibs.insert(idx + 1, new_node)
                    last_inserted_after[after_id] = new_node.id
                    inserted = True
                    break
        elif before_id is not None:
            for idx, sib in enumerate(sibs):
                if sib.id == before_id:
                    sibs.insert(idx, new_node)
                    inserted = True
                    break

        if not inserted:
            sibs.append(new_node)

        affected_parents.add(target_parent)
        file_order_ids_by_parent.setdefault(target_parent, []).append(new_node.id)
        title_to_node_id[file_title] = str(new_node.id)
        if norm_key:
            title_to_node_id[norm_key] = str(new_node.id)
        created_count += 1

    # 仅在显式勾选 reorder_by_file=True 时，对同一 parent_id 兄弟集合按文件顺序重排
    reordered = False
    if reorder_by_file:
        for parent_id, desired_ids in file_order_ids_by_parent.items():
            sibs = siblings_by_parent.get(parent_id)
            if not sibs or len(desired_ids) < 2:
                continue
            rank = {nid: idx for idx, nid in enumerate(desired_ids)}
            in_file = [s for s in sibs if s.id in rank]
            in_file.sort(key=lambda s: rank[s.id])
            others = [s for s in sibs if s.id not in rank]
            siblings_by_parent[parent_id] = in_file + others
            affected_parents.add(parent_id)
            reordered = True

    # 为所有受影响的兄弟分组重写连续 order_index
    for parent_id in affected_parents:
        sibs = siblings_by_parent.get(parent_id) or []
        for idx, node in enumerate(sibs):
            node.order_index = idx

    await db.flush()
    return {
        "title_to_node_id": title_to_node_id,
        "created_count": created_count,
        "matched_count": matched_count,
        "reordered": reordered,
    }
