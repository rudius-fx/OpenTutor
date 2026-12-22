"""AI Notes restructuring endpoint."""

import logging
import uuid

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Depends
from libs.exceptions import AppError, NotFoundError, reraise_as_app_error
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.content import CourseContentTree
from models.user import User
from services.auth.dependency import get_current_user
from services.auth.roles import require_non_guest
from services.course_access import get_course_for_read_or_404, get_course_or_404
from services.notes.personal_notes import (
    delete_personal_chapter_note,
    get_personal_chapter_note,
    list_personal_chapter_notes,
    upsert_personal_chapter_note,
)
from services.llm.readiness import ensure_llm_ready
from services.parser.notes import restructure_notes
from services.preference.engine import resolve_preferences

router = APIRouter()


class RestructureRequest(BaseModel):
    content_node_id: uuid.UUID
    format_override: str | None = None  # Override user preference


class RestructureResponse(BaseModel):
    original_title: str
    ai_content: str
    format_used: str


class SaveGeneratedNotesRequest(BaseModel):
    course_id: uuid.UUID
    title: str
    markdown: str
    source_node_id: uuid.UUID | None = None
    replace_batch_id: uuid.UUID | None = None


@router.post("/restructure", response_model=RestructureResponse, summary="Restructure content node", description="Restructure a content node into AI-formatted notes based on user preferences.")
async def restructure_content(body: RestructureRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Restructure a content node based on user preferences."""
    result = await db.execute(
        select(CourseContentTree).where(
            CourseContentTree.id == body.content_node_id,
            CourseContentTree.retired_at.is_(None),
        )
    )
    node = result.scalar_one_or_none()
    if not node or not node.content:
        raise NotFoundError(resource="content_node", resource_id=str(body.content_node_id))

    # Verify course ownership
    await get_course_or_404(db, node.course_id, user_id=user.id)

    # Get user preferences
    resolved = await resolve_preferences(db, user.id, node.course_id)

    note_format = body.format_override or resolved.preferences.get("note_format", "bullet_point")
    visual_pref = resolved.preferences.get("visual_preference", "auto")

    await ensure_llm_ready("Notes restructuring")
    try:
        ai_content = await restructure_notes(
            node.content, node.title, note_format, visual_pref
        )
    except (ConnectionError, TimeoutError, ValueError, KeyError, RuntimeError) as exc:
        reraise_as_app_error(exc, "Notes restructuring failed")
    except SQLAlchemyError as exc:
        reraise_as_app_error(exc, "Notes restructuring failed")

    return RestructureResponse(
        original_title=node.title,
        ai_content=ai_content,
        format_used=note_format,
    )


@router.post("/generated/save", summary="Save generated notes", description="Persist AI-generated notes as a versioned asset for a course.")
async def save_generated_notes(
    body: SaveGeneratedNotesRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, body.course_id, user_id=user.id)

    from services.generated_assets import save_generated_asset

    try:
        result = await save_generated_asset(
            db,
            user_id=user.id,
            course_id=body.course_id,
            asset_type="notes",
            title=body.title,
            content={"markdown": body.markdown},
            metadata={"source_node_id": str(body.source_node_id) if body.source_node_id else None},
            replace_batch_id=body.replace_batch_id,
        )
    except ValueError as exc:
        raise NotFoundError(resource="generated_asset", resource_id=str(body.replace_batch_id)) from exc

    await db.commit()

    # Emit standardized learning event for analytics + plugin hooks
    try:
        from services.analytics.events import emit_learning_event, LearningEventData
        await emit_learning_event(db, LearningEventData(
            user_id=user.id,
            verb="created",
            object_type="note",
            object_id=result.get("batch_id") or str(body.course_id),
            course_id=body.course_id,
            context_json={"title": body.title, "source_node_id": str(body.source_node_id) if body.source_node_id else None},
        ))
        await db.commit()
    except (SQLAlchemyError, ValueError, TypeError):
        logger.exception("Notes learning event emission failed (best-effort)")

    return result


@router.get("/generated/{course_id}/by-node/{node_id}", summary="Get note for content node", description="Return the auto-generated AI note for a specific content node.")
async def get_generated_note_for_node(
    course_id: uuid.UUID,
    node_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get auto-generated AI note for a specific content node."""
    course = await get_course_for_read_or_404(db, course_id, user=user)

    from models.generated_asset import GeneratedAsset
    result = await db.execute(
        select(GeneratedAsset)
        .where(
            GeneratedAsset.user_id == course.user_id,
            GeneratedAsset.course_id == course_id,
            GeneratedAsset.asset_type == "notes",
            GeneratedAsset.is_archived == False,
        )
        .order_by(GeneratedAsset.version.desc())
    )
    assets = result.scalars().all()
    for asset in assets:
        meta = asset.metadata_ or {}
        if meta.get("source_node_id") == str(node_id):
            return {
                "id": str(asset.id),
                "title": asset.title,
                "markdown": asset.content.get("markdown", "") if asset.content else "",
                "format": (meta.get("format") or "bullet_point"),
                "auto_generated": meta.get("auto_generated", False),
                "version": asset.version,
            }
    return None


@router.get("/generated/{course_id}", summary="List generated notes", description="Return all saved AI-generated note batches for a course.")
async def list_generated_notes(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)

    from services.generated_assets import list_generated_asset_batches

    return await list_generated_asset_batches(
        db,
        user_id=course.user_id,
        course_id=course_id,
        asset_type="notes",
    )


class PersonalChapterNoteUpdateRequest(BaseModel):
    markdown: str = ""


@router.get(
    "/personal/{course_id}",
    summary="List current user's personal chapter notes in a course",
)
async def list_my_personal_notes(
    course_id: uuid.UUID,
    user: User = Depends(require_non_guest),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    items = await list_personal_chapter_notes(db, user_id=user.id, course_id=course_id)
    return {"course_id": str(course_id), "items": items}


@router.get(
    "/personal/{course_id}/by-node/{node_id}",
    summary="Get current user's personal note for a chapter node",
)
async def get_my_personal_note_for_node(
    course_id: uuid.UUID,
    node_id: uuid.UUID,
    user: User = Depends(require_non_guest),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    return await get_personal_chapter_note(
        db, user_id=user.id, course_id=course_id, node_id=node_id
    )


@router.put(
    "/personal/{course_id}/by-node/{node_id}",
    summary="Create or update current user's personal note for a chapter node",
)
async def save_my_personal_note_for_node(
    course_id: uuid.UUID,
    node_id: uuid.UUID,
    body: PersonalChapterNoteUpdateRequest,
    user: User = Depends(require_non_guest),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    res = await upsert_personal_chapter_note(
        db,
        user_id=user.id,
        course_id=course_id,
        node_id=node_id,
        markdown=body.markdown,
    )
    await db.commit()
    return res


@router.delete(
    "/personal/{course_id}/by-node/{node_id}",
    summary="Delete current user's personal note for a chapter node",
)
async def remove_my_personal_note_for_node(
    course_id: uuid.UUID,
    node_id: uuid.UUID,
    user: User = Depends(require_non_guest),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    res = await delete_personal_chapter_note(
        db, user_id=user.id, course_id=course_id, node_id=node_id
    )
    if res["deleted"]:
        await db.commit()
    return res
