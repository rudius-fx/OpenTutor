"""Shared content-tree traversal utilities."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree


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
        .where(CourseContentTree.course_id == course_id)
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
