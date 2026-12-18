"""共享内容树子树遍历与有效内容节点筛选工具。"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, ValidationError
from models.content import CourseContentTree, INFO_CATEGORIES


async def collect_subtree_nodes(
    db: AsyncSession,
    course_id: uuid.UUID,
    root_node_id: uuid.UUID,
) -> list[CourseContentTree] | None:
    """Collect a content node and all its descendants in deterministic DFS order.

    Returns ``None`` if ``root_node_id`` does not exist in ``course_id``.
    """
    result = await db.execute(
        select(CourseContentTree)
        .where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
        .order_by(CourseContentTree.order_index, CourseContentTree.created_at)
    )
    all_nodes = result.scalars().all()
    by_id = {node.id: node for node in all_nodes}
    root = by_id.get(root_node_id)
    if root is None:
        return None

    children_by_parent: dict[uuid.UUID | None, list[CourseContentTree]] = {}
    for node in all_nodes:
        children_by_parent.setdefault(node.parent_id, []).append(node)

    ordered: list[CourseContentTree] = []
    visited: set[uuid.UUID] = set()

    def _walk(current: CourseContentTree) -> None:
        if current.id in visited:
            return
        visited.add(current.id)
        ordered.append(current)
        for child in children_by_parent.get(current.id, []):
            _walk(child)

    _walk(root)
    return ordered


async def resolve_allowed_node_ids(
    db: AsyncSession,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
    *,
    include_descendants: bool = True,
) -> set[uuid.UUID] | None:
    """解析节点作用域对应的允许节点 UUID 集合；节点不存在时抛 NotFoundError。"""
    if content_node_id is None:
        return None
    subtree = await collect_subtree_nodes(db, course_id, content_node_id)
    if subtree is None:
        raise NotFoundError("Content node not found")
    if include_descendants:
        return {node.id for node in subtree}
    return {content_node_id}


async def resolve_allowed_node_ids_multi(
    db: AsyncSession,
    course_id: uuid.UUID,
    content_node_ids: list[uuid.UUID] | None,
    *,
    include_descendants: bool = True,
) -> set[uuid.UUID] | None:
    """批量解析多个内容节点对应的允许节点并集（单次查表、过滤已归档节点，任一缺失抛 NotFoundError）。"""
    if not content_node_ids:
        return None

    deduped = list(dict.fromkeys(content_node_ids))
    result = await db.execute(
        select(CourseContentTree.id, CourseContentTree.parent_id).where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
    )
    rows = result.all()
    active_ids = {row[0] for row in rows}
    missing = [nid for nid in deduped if nid not in active_ids]
    if missing:
        raise NotFoundError("Content node not found")

    if not include_descendants:
        return set(deduped)

    children_by_parent: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    for nid, parent_id in rows:
        children_by_parent.setdefault(parent_id, []).append(nid)

    allowed: set[uuid.UUID] = set()
    stack = list(deduped)
    while stack:
        current = stack.pop()
        if current in allowed:
            continue
        allowed.add(current)
        stack.extend(children_by_parent.get(current, ()))
    return allowed


async def select_subtree_content_nodes(
    db: AsyncSession,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID,
    *,
    min_root_chars: int = 100,
) -> tuple[list[CourseContentTree], bool]:
    """选择可用于出题/出卡的内容节点集合。

    返回 ``(nodes, is_root_only)``：
    - 当根节点自身有足够正文（>= ``min_root_chars``）或无非信息类有正文后代时，仅返回根节点；
    - 否则返回整棵子树中全部非 ``INFO_CATEGORIES`` 且有正文的节点；
    - 节点不存在抛 ``NotFoundError``，整棵子树无可出内容抛 ``ValidationError``。
    """
    subtree = await collect_subtree_nodes(db, course_id, content_node_id)
    if subtree is None:
        raise NotFoundError("Content node not found")

    root_node = subtree[0]
    root_text = (root_node.content or "").strip()
    descendant_candidates = [
        node
        for node in subtree[1:]
        if (node.content or "").strip() and node.content_category not in INFO_CATEGORIES
    ]
    if root_text and (len(root_text) >= min_root_chars or not descendant_candidates):
        return [root_node], True

    all_candidates = [
        node
        for node in subtree
        if (node.content or "").strip() and node.content_category not in INFO_CATEGORIES
    ]
    if not all_candidates:
        raise ValidationError("This section and its subsections have no readable content yet.")
    return all_candidates, False
