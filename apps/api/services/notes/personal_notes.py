"""按用户隔离的个人私有章节笔记服务（复用 GeneratedAsset，asset_type='user_chapter_note'）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, ValidationError
from models.content import CourseContentTree
from models.generated_asset import GeneratedAsset

PERSONAL_CHAPTER_NOTE_TYPE = "user_chapter_note"
MAX_PERSONAL_NOTE_LENGTH = 100_000


async def _ensure_active_node_in_course(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    node_id: uuid.UUID,
) -> CourseContentTree:
    node = (
        await db.execute(
            select(CourseContentTree).where(
                CourseContentTree.id == node_id,
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if node is None:
        raise NotFoundError("CourseContentTree", node_id)
    return node


async def _find_user_node_note_asset(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    node_id: uuid.UUID,
) -> GeneratedAsset | None:
    rows = (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.course_id == course_id,
                GeneratedAsset.asset_type == PERSONAL_CHAPTER_NOTE_TYPE,
                GeneratedAsset.is_archived.is_(False),
            )
            .order_by(GeneratedAsset.updated_at.desc(), GeneratedAsset.created_at.desc())
        )
    ).scalars().all()
    target = str(node_id)
    for asset in rows:
        meta = asset.metadata_ if isinstance(asset.metadata_, dict) else {}
        if str(meta.get("source_node_id") or "") == target:
            return asset
    return None


async def list_personal_chapter_notes(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """列出当前用户在本课下已有个人私有笔记的章节摘要（严格按 user_id 隔离）。"""
    rows = (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.course_id == course_id,
                GeneratedAsset.asset_type == PERSONAL_CHAPTER_NOTE_TYPE,
                GeneratedAsset.is_archived.is_(False),
            )
            .order_by(GeneratedAsset.updated_at.desc())
        )
    ).scalars().all()

    seen_nodes: set[str] = set()
    items: list[dict[str, Any]] = []
    for asset in rows:
        meta = asset.metadata_ if isinstance(asset.metadata_, dict) else {}
        nid = str(meta.get("source_node_id") or "").strip()
        if not nid or nid in seen_nodes:
            continue
        seen_nodes.add(nid)
        content = asset.content if isinstance(asset.content, dict) else {}
        md = str(content.get("markdown") or "")
        items.append(
            {
                "content_node_id": nid,
                "excerpt": md.strip()[:120],
                "updated_at": asset.updated_at.isoformat() if asset.updated_at else None,
            }
        )
    return items


async def get_personal_chapter_note(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    node_id: uuid.UUID,
) -> dict[str, Any]:
    await _ensure_active_node_in_course(db, course_id=course_id, node_id=node_id)
    asset = await _find_user_node_note_asset(
        db, user_id=user_id, course_id=course_id, node_id=node_id
    )
    if asset is None:
        return {
            "course_id": str(course_id),
            "content_node_id": str(node_id),
            "markdown": "",
            "exists": False,
            "updated_at": None,
        }
    content = asset.content if isinstance(asset.content, dict) else {}
    return {
        "course_id": str(course_id),
        "content_node_id": str(node_id),
        "markdown": str(content.get("markdown") or ""),
        "exists": True,
        "updated_at": asset.updated_at.isoformat() if asset.updated_at else None,
    }


async def upsert_personal_chapter_note(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    node_id: uuid.UUID,
    markdown: str,
) -> dict[str, Any]:
    node = await _ensure_active_node_in_course(db, course_id=course_id, node_id=node_id)
    if len(markdown) > MAX_PERSONAL_NOTE_LENGTH:
        raise ValidationError(f"Personal note cannot exceed {MAX_PERSONAL_NOTE_LENGTH} characters.")

    existing = await _find_user_node_note_asset(
        db, user_id=user_id, course_id=course_id, node_id=node_id
    )

    if not markdown.strip():
        if existing is not None:
            existing.is_archived = True
            await db.flush()
        return {
            "course_id": str(course_id),
            "content_node_id": str(node_id),
            "markdown": "",
            "exists": False,
            "updated_at": None,
        }

    now = datetime.now(timezone.utc)
    if existing is not None:
        existing.content = {"markdown": markdown}
        existing.title = f"My Note: {node.title}"[:200]
        existing.updated_at = now
        await db.flush()
        return {
            "course_id": str(course_id),
            "content_node_id": str(node_id),
            "markdown": markdown,
            "exists": True,
            "updated_at": now.isoformat(),
        }

    asset = GeneratedAsset(
        user_id=user_id,
        course_id=course_id,
        asset_type=PERSONAL_CHAPTER_NOTE_TYPE,
        title=f"My Note: {node.title}"[:200],
        content={"markdown": markdown},
        metadata_={"source_node_id": str(node_id)},
        batch_id=uuid.uuid4(),
        version=1,
        is_archived=False,
    )
    db.add(asset)
    await db.flush()
    return {
        "course_id": str(course_id),
        "content_node_id": str(node_id),
        "markdown": markdown,
        "exists": True,
        "updated_at": (asset.updated_at or now).isoformat(),
    }


async def delete_personal_chapter_note(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    node_id: uuid.UUID,
) -> dict[str, Any]:
    await _ensure_active_node_in_course(db, course_id=course_id, node_id=node_id)
    existing = await _find_user_node_note_asset(
        db, user_id=user_id, course_id=course_id, node_id=node_id
    )
    deleted = False
    if existing is not None:
        existing.is_archived = True
        await db.flush()
        deleted = True
    return {
        "deleted": deleted,
        "course_id": str(course_id),
        "content_node_id": str(node_id),
    }
