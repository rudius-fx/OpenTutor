"""Flashcard + FSRS spaced repetition API endpoints."""

import asyncio
import logging
from pathlib import Path as FilePath
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.exceptions import AppError, NotFoundError, ValidationError, reraise_as_app_error
from models.content import CourseContentTree
from models.user import User
from schemas.flashcards import (
    BatchArchiveCardsRequest,
    BatchArchiveCardsResponse,
    ConceptFlashcardCoverageResponse,
    FlashcardArchiveResponse,
    FlashcardMutationResponse,
    GenerateRequest,
    ImportApkgFlashcardsResponse,
    ReviewRequest,
    SaveGeneratedFlashcardsRequest,
    SyncFlashcardsByConceptsRequest,
    SyncFlashcardsByConceptsResponse,
    UpdateFlashcardRequest,
)
from services.auth.dependency import get_current_user
from services.content.chapter_assignment import AssignableItem, match_items_to_chapters
from services.content.subtree import resolve_allowed_node_ids
from services.course_access import get_course_for_read_or_404, get_course_or_404
from services.llm.readiness import ensure_llm_ready
from services.spaced_repetition.flashcard_store import (
    archive_card,
    batch_archive_cards,
    get_active_card_or_404,
    get_readable_active_card_or_404,
    iter_active_cards,
    list_active_flashcard_batches,
    normalize_node_id_set,
    parse_card_due,
    persist_card_fsrs,
    update_card_in_place,
)
from services.spaced_repetition.user_flashcard_srs import (
    load_user_flashcard_srs_map,
    overlay_user_fsrs_on_card,
    upsert_user_flashcard_srs,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/generate", summary="Generate flashcards", description="Generate flashcards from course content using LLM and FSRS scheduling.")
async def generate_flashcards(
    body: GenerateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generate flashcards from course content using LLM + FSRS."""
    from services.spaced_repetition.flashcards import generate_flashcards as generate_flashcards_svc

    await get_course_or_404(db, body.course_id, user_id=user.id)
    await ensure_llm_ready("Flashcard generation")
    try:
        cards = await generate_flashcards_svc(
            db, body.course_id, body.content_node_id, body.count, mode=body.mode
        )
    except (NotFoundError, ValidationError):
        raise
    except (ConnectionError, TimeoutError, ValueError, KeyError, RuntimeError) as exc:
        reraise_as_app_error(exc, "Flashcard generation failed")
    except SQLAlchemyError as exc:
        reraise_as_app_error(exc, "Flashcard generation failed")
    return {"cards": cards, "count": len(cards)}


@router.get(
    "/concept-coverage/{course_id}",
    response_model=ConceptFlashcardCoverageResponse,
    summary="Get concept flashcard coverage",
    description="Return how many concepts in a course or chapter subtree already have flashcards and which are missing (D17).",
)
async def get_flashcard_concept_coverage(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.spaced_repetition.flashcards import get_concept_flashcard_coverage

    course = await get_course_for_read_or_404(db, course_id, user=user)
    return await get_concept_flashcard_coverage(
        db,
        user_id=course.user_id,
        course=course,
        content_node_id=content_node_id,
        include_descendants=include_descendants,
    )


@router.post(
    "/sync-by-concepts",
    response_model=SyncFlashcardsByConceptsResponse,
    summary="Generate missing flashcards by concept (D17)",
    description="Generate 1-5 flashcards per concept that has no active cards yet; concepts with existing cards are skipped.",
)
async def sync_flashcards_by_concepts(
    body: SyncFlashcardsByConceptsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.spaced_repetition.flashcards import sync_flashcards_for_concepts

    course = await get_course_or_404(db, body.course_id, user_id=user.id)
    try:
        result = await sync_flashcards_for_concepts(
            db,
            user_id=user.id,
            course=course,
            concept_ids=body.concept_ids,
            content_node_id=body.content_node_id,
            include_descendants=body.include_descendants,
            cards_per_concept=body.cards_per_concept,
            max_concepts=body.max_concepts,
            mode=body.mode,
            before_llm_call=lambda: ensure_llm_ready("Flashcard generation"),
        )
    except AppError:
        raise
    except (ConnectionError, TimeoutError, ValueError, KeyError, RuntimeError, SQLAlchemyError) as exc:
        reraise_as_app_error(exc, "Concept flashcard sync failed")

    if result["created_count"] > 0:
        await db.commit()
    return result


@router.post("/review", summary="Review a flashcard", description="Submit a flashcard review rating and get updated FSRS scheduling.")
async def review_flashcard_endpoint(
    body: ReviewRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Review a flashcard and persist per-user FSRS state without mutating shared deck JSON."""
    from services.spaced_repetition.flashcards import review_flashcard

    effective_course_id: uuid.UUID | None = None
    effective_card_meta: dict = body.card

    if body.batch_id is not None and body.card_index is not None:
        target_asset, _target_content, _target_cards, target_card = await get_readable_active_card_or_404(
            db,
            batch_id=body.batch_id,
            card_index=body.card_index,
            user=user,
        )
        assert target_asset.course_id is not None
        srs_map = await load_user_flashcard_srs_map(
            db, user_id=user.id, batch_ids=[target_asset.batch_id]
        )
        authoritative_card = overlay_user_fsrs_on_card(
            target_card,
            srs_map.get((target_asset.batch_id, body.card_index)),
        )
        updated_card = review_flashcard(authoritative_card, body.rating)
        await upsert_user_flashcard_srs(
            db,
            user_id=user.id,
            course_id=target_asset.course_id,
            batch_id=target_asset.batch_id,
            card_index=body.card_index,
            updated_fsrs=updated_card.get("fsrs", {}),
            rating=body.rating,
        )
        # 强制使用服务端权威 course_id 与服务端卡片元数据，防止伪造私有课事件
        effective_course_id = target_asset.course_id
        effective_card_meta = target_card
    else:
        raw_cid = body.card.get("course_id")
        if raw_cid:
            try:
                parsed_cid = uuid.UUID(str(raw_cid))
            except (ValueError, TypeError) as exc:
                raise ValidationError("Invalid course_id in card payload.") from exc
            await get_course_for_read_or_404(db, parsed_cid, user=user)
            effective_course_id = parsed_cid
        updated_card = review_flashcard(body.card, body.rating)

    from database import safe_nested_transaction

    has_primary_write = body.batch_id is not None and isinstance(db, AsyncSession)
    if has_primary_write:
        await db.flush()

    # Emit standardized learning event for analytics + plugin hooks
    try:
        from services.analytics.events import emit_flashcard_reviewed

        card_id = effective_card_meta.get("id") or effective_card_meta.get("front", "unknown")[:40]
        if effective_course_id is not None:
            if has_primary_write:
                async with safe_nested_transaction(db):
                    await emit_flashcard_reviewed(
                        db,
                        user_id=user.id,
                        course_id=effective_course_id,
                        card_id=str(card_id),
                        rating=body.rating,
                    )
            else:
                await emit_flashcard_reviewed(
                    db,
                    user_id=user.id,
                    course_id=effective_course_id,
                    card_id=str(card_id),
                    rating=body.rating,
                )
    except (SQLAlchemyError, ValueError, TypeError):
        if not has_primary_write and isinstance(db, AsyncSession):
            await db.rollback()
        logger.exception("Flashcard learning event emission failed (best-effort)")

    # Sync flashcard review to LOOM concept mastery (bridges flashcard <-> knowledge graph)
    concept_names = effective_card_meta.get("knowledge_points") or effective_card_meta.get("concepts") or []
    if isinstance(concept_names, str):
        concept_names = [concept_names]
    if concept_names and effective_course_id is not None:
        try:
            from services.loom_mastery import update_concept_mastery

            is_correct = body.rating >= 3  # Good or Easy = correct recall
            if has_primary_write:
                async with safe_nested_transaction(db):
                    for concept in concept_names[:5]:  # Cap to avoid excessive DB ops
                        await update_concept_mastery(
                            db,
                            user.id,
                            str(concept),
                            effective_course_id,
                            correct=is_correct,
                            question_type="free_response",
                            advance_schedule=False,
                            evidence_mode="flashcard",
                        )
            else:
                for concept in concept_names[:5]:
                    await update_concept_mastery(
                        db,
                        user.id,
                        str(concept),
                        effective_course_id,
                        correct=is_correct,
                        question_type="free_response",
                        advance_schedule=False,
                        evidence_mode="flashcard",
                    )
        except ImportError:
            logger.warning("Flashcard -> LOOM mastery sync failed: services.loom_mastery not found")
        except (SQLAlchemyError, ValueError, KeyError):
            if not has_primary_write and isinstance(db, AsyncSession):
                await db.rollback()
            logger.debug("Flashcard -> LOOM mastery sync failed (best-effort)")

    # Single commit covers FSRS persistence, analytics event, and mastery sync
    await db.commit()

    return {
        "card": updated_card,
        "next_review": updated_card.get("fsrs", {}).get("due"),
    }


@router.post(
    "/cards/batch-archive",
    response_model=BatchArchiveCardsResponse,
    summary="Batch archive flashcards",
    description="Soft-archive multiple flashcards in place without shifting card indices.",
)
async def batch_archive_flashcards(
    body: BatchArchiveCardsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    archived_items = await batch_archive_cards(
        db,
        items=[(item.batch_id, item.card_index) for item in body.items],
        user_id=user.id,
    )
    if archived_items:
        await db.commit()
    return {"archived_count": len(archived_items), "items": archived_items}


@router.patch(
    "/cards/{batch_id}/{card_index}",
    response_model=FlashcardMutationResponse,
    summary="Update a flashcard",
    description="Edit a single flashcard's front, back, or difficulty in place.",
)
async def update_flashcard(
    batch_id: uuid.UUID,
    body: UpdateFlashcardRequest,
    card_index: int = Path(..., ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    updated = await update_card_in_place(
        db,
        batch_id=batch_id,
        card_index=card_index,
        user_id=user.id,
        fields_set=body.model_fields_set,
        front=body.front,
        back=body.back,
        difficulty=body.difficulty,
        content_node_id=body.content_node_id,
    )
    await db.commit()
    return updated


@router.delete(
    "/cards/{batch_id}/{card_index}",
    response_model=FlashcardArchiveResponse,
    summary="Archive a flashcard",
    description="Soft-archive a single flashcard in place (idempotent, preserves card indices).",
)
async def delete_flashcard(
    batch_id: uuid.UUID,
    card_index: int = Path(..., ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    payload, changed = await archive_card(
        db,
        batch_id=batch_id,
        card_index=card_index,
        user_id=user.id,
    )
    if changed:
        await db.commit()
    return payload


@router.post("/generated/save", summary="Save generated flashcards", description="Persist a batch of generated flashcards as a reusable asset.")
async def save_generated_flashcards(
    body: SaveGeneratedFlashcardsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, body.course_id, user_id=user.id)

    nodes_result = await db.execute(
        select(CourseContentTree)
        .where(
            CourseContentTree.course_id == body.course_id,
            CourseContentTree.retired_at.is_(None),
        )
        .order_by(CourseContentTree.level, CourseContentTree.order_index, CourseContentTree.created_at)
    )
    course_nodes = list(nodes_result.scalars().all())
    valid_node_ids = {node.id for node in course_nodes}

    if body.content_node_id is not None and body.content_node_id not in valid_node_ids:
        raise ValidationError("Target content_node_id does not belong to this course.")

    normalized_cards: list[dict] = []
    auto_assign_indices: list[int] = []
    auto_assign_items: list[AssignableItem] = []
    fixed_node_id_str = (
        str(body.content_node_id)
        if body.assignment_mode == "fixed" and body.content_node_id is not None
        else None
    )

    for raw_card in body.cards:
        if not isinstance(raw_card, dict):
            continue
        card_copy = dict(raw_card)
        has_node_key = "content_node_id" in card_copy
        raw_card_nid = card_copy.get("content_node_id")

        if raw_card_nid is not None and str(raw_card_nid).strip() != "":
            try:
                parsed_nid = uuid.UUID(str(raw_card_nid).strip())
            except (ValueError, TypeError) as exc:
                raise ValidationError("Card content_node_id must be a valid UUID.") from exc
            if parsed_nid not in valid_node_ids:
                raise ValidationError("Card content_node_id does not belong to this course.")
            card_copy["content_node_id"] = str(parsed_nid)
            card_copy.setdefault("chapter_assignment_source", "auto")
        elif fixed_node_id_str is not None:
            card_copy["content_node_id"] = fixed_node_id_str
            card_copy["chapter_assignment_source"] = "manual"
        elif has_node_key:
            # auto 模式下显式传入 null / ""，保留未归属（绝不硬绑触发页）
            card_copy["content_node_id"] = None
            card_copy.setdefault("chapter_assignment_source", "auto")
        else:
            # auto 模式且缺少 content_node_id 键，走动态按知识点归属
            idx = len(normalized_cards)
            auto_assign_indices.append(idx)
            kps = card_copy.get("knowledge_points") or card_copy.get("concepts") or []
            if isinstance(kps, str):
                kps = [kps]
            auto_assign_items.append(
                AssignableItem(
                    item_id=str(idx),
                    kind="flashcard",
                    text=str(card_copy.get("front") or ""),
                    answer=str(card_copy.get("back") or ""),
                    knowledge_points=[str(k) for k in kps if str(k or "").strip()],
                )
            )
            card_copy["content_node_id"] = None
            card_copy["chapter_assignment_source"] = "auto"

        normalized_cards.append(card_copy)

    if auto_assign_indices:
        matched_map = await match_items_to_chapters(auto_assign_items, course_nodes, use_llm=True)
        for idx in auto_assign_indices:
            matched_nid = matched_map.get(str(idx))
            normalized_cards[idx]["content_node_id"] = str(matched_nid) if matched_nid is not None else None
            normalized_cards[idx]["chapter_assignment_source"] = "auto"

    metadata: dict = {"count": len(normalized_cards)}
    if fixed_node_id_str is not None:
        metadata["content_node_id"] = fixed_node_id_str

    from services.generated_assets import save_generated_asset

    try:
        result = await save_generated_asset(
            db,
            user_id=user.id,
            course_id=body.course_id,
            asset_type="flashcards",
            title=body.title or course.name,
            content={"cards": normalized_cards},
            metadata=metadata,
            replace_batch_id=body.replace_batch_id,
        )
    except ValueError as exc:
        raise NotFoundError(resource="generated_asset", resource_id=str(body.replace_batch_id)) from exc

    await db.commit()
    return result


@router.post(
    "/import-apkg",
    response_model=ImportApkgFlashcardsResponse,
    summary="Import Anki .apkg deck as flashcards",
    description="Parse an uploaded Anki .apkg archive (hand-written zipfile + sqlite3, zero LLM) and persist as a flashcard batch.",
)
async def import_apkg_flashcards(
    course_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
    content_node_id: uuid.UUID | None = Form(default=None),
    title: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    ext = FilePath(file.filename or "").suffix.lower()
    if ext != ".apkg":
        raise ValidationError("Only .apkg files are supported for Anki flashcard import.")

    from services.practice.importer import MAX_IMPORT_FILE_BYTES
    from services.practice.input_parsers import apkg_cards_to_flashcards, parse_apkg_bytes
    from services.upload_utils import read_upload_bounded

    data = await read_upload_bounded(
        file,
        max_bytes=MAX_IMPORT_FILE_BYTES,
        too_large_message=f"Uploaded .apkg file exceeds size limit ({MAX_IMPORT_FILE_BYTES // (1024 * 1024)}MB).",
    )
    if not data:
        raise ValidationError("Uploaded .apkg file is empty.")

    apkg_cards, warnings = await asyncio.to_thread(parse_apkg_bytes, data)
    flashcards = apkg_cards_to_flashcards(apkg_cards, course_id=course_id)

    nodes_result = await db.execute(
        select(CourseContentTree)
        .where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
        .order_by(CourseContentTree.level, CourseContentTree.order_index, CourseContentTree.created_at)
    )
    course_nodes = list(nodes_result.scalars().all())
    valid_node_ids = {node.id for node in course_nodes}
    if content_node_id is not None and content_node_id not in valid_node_ids:
        raise ValidationError("Target content_node_id does not belong to this course.")

    if content_node_id is not None:
        fixed_nid = str(content_node_id)
        for card in flashcards:
            card["content_node_id"] = fixed_nid
            card["chapter_assignment_source"] = "manual"
    else:
        assign_items = [
            AssignableItem(
                item_id=str(idx),
                kind="flashcard",
                text=str(card.get("front") or ""),
                answer=str(card.get("back") or ""),
                knowledge_points=list(card.get("knowledge_points") or []),
            )
            for idx, card in enumerate(flashcards)
        ]
        # 零 LLM 确定性章节匹配
        matched_map = await match_items_to_chapters(assign_items, course_nodes, use_llm=False)
        for idx, card in enumerate(flashcards):
            matched_nid = matched_map.get(str(idx))
            card["content_node_id"] = str(matched_nid) if matched_nid is not None else None
            card["chapter_assignment_source"] = "auto"

    deck_title = (title or FilePath(file.filename or "Anki Deck").stem or course.name).strip()[:120]
    metadata: dict = {"count": len(flashcards), "source": "apkg_import"}
    if content_node_id is not None:
        metadata["content_node_id"] = str(content_node_id)

    from services.generated_assets import save_generated_asset

    saved_res = await save_generated_asset(
        db,
        user_id=user.id,
        course_id=course_id,
        asset_type="flashcards",
        title=deck_title,
        content={"cards": flashcards},
        metadata=metadata,
    )
    await db.commit()
    return ImportApkgFlashcardsResponse(
        batch_id=str(saved_res["batch_id"]),
        saved=len(flashcards),
        title=deck_title,
        warnings=warnings,
    )


@router.get("/generated/{course_id}", summary="List saved flashcard batches", description="Return all saved flashcard batches for a course.")
async def list_generated_flashcards(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)

    from services.generated_assets import list_generated_asset_batches

    raw_batches = await list_generated_asset_batches(
        db,
        user_id=course.user_id,
        course_id=course_id,
        asset_type="flashcards",
    )
    batch_uuids: list[uuid.UUID] = []
    for item in raw_batches:
        raw_bid = item.get("batch_id")
        if raw_bid:
            try:
                batch_uuids.append(uuid.UUID(str(raw_bid)))
            except (ValueError, TypeError):
                pass
    srs_map = await load_user_flashcard_srs_map(db, user_id=user.id, batch_ids=batch_uuids)

    overlaid: list[dict] = []
    for item in raw_batches:
        preview = item.get("preview")
        raw_bid = item.get("batch_id")
        bid: uuid.UUID | None = None
        if raw_bid:
            try:
                bid = uuid.UUID(str(raw_bid))
            except (ValueError, TypeError):
                bid = None
        if isinstance(preview, dict) and isinstance(preview.get("cards"), list) and bid is not None:
            new_cards = [
                overlay_user_fsrs_on_card(card, srs_map.get((bid, idx)))
                if isinstance(card, dict)
                else card
                for idx, card in enumerate(preview["cards"])
            ]
            # 构造新字典，严禁原地修改 ORM asset.content 引用
            overlaid.append({**item, "preview": {**preview, "cards": new_cards}})
        else:
            overlaid.append(dict(item))
    return overlaid


@router.get("/lector-order/{course_id}", summary="Get LECTOR-ordered flashcards", description="Return due flashcards ordered by LECTOR semantic priority instead of FSRS due date.")
async def get_lector_ordered_flashcards(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    unassigned_only: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get flashcards ordered by LECTOR semantic priority instead of pure FSRS due date.

    Merges LECTOR concept priority with flashcard content for a semantically-aware review order.
    """
    from services.lector import get_smart_review_session

    course = await get_course_for_read_or_404(db, course_id, user=user)
    if content_node_id is not None and unassigned_only:
        raise ValidationError("Cannot combine content_node_id and unassigned_only filters.")
    allowed_node_ids = normalize_node_id_set(
        await resolve_allowed_node_ids(
            db,
            course_id,
            content_node_id,
            include_descendants=include_descendants,
        )
    )

    # Get LECTOR priority order
    review_items = await get_smart_review_session(db, user.id, course_id, max_items=30)

    # Apply structured session ordering if experiment enables it
    from services.experiments.framework import get_experiment_config

    use_structured = get_experiment_config(
        user.id,
        "lector_scheduling_v1",
        "use_structured_session",
        default=False,
    )
    if use_structured and review_items:
        from services.lector_session import build_structured_session

        review_items = await build_structured_session(review_items, max_items=30)

    concept_priority = {item.concept_name.lower(): (i, item) for i, item in enumerate(review_items)}
    batches = await list_active_flashcard_batches(db, user_id=course.user_id, course_id=course_id)
    srs_map = await load_user_flashcard_srs_map(
        db, user_id=user.id, batch_ids=[b.batch_id for b in batches]
    )

    now = datetime.now(timezone.utc)
    scored_cards: list[tuple[float, int, dict]] = []

    for batch in batches:
        for idx, raw_card in iter_active_cards(
            batch,
            allowed_node_ids=allowed_node_ids,
            unassigned_only=unassigned_only,
        ):
            card = overlay_user_fsrs_on_card(raw_card, srs_map.get((batch.batch_id, idx)))
            due_dt = parse_card_due(card)
            if due_dt is not None and due_dt > now:
                continue

            # Score by LECTOR concept match
            front = (card.get("front") or "").lower()
            concept = (card.get("concept") or "").lower()
            priority_score = 999.0  # Default: no concept match
            reason = "due"

            for concept_name, (rank, item) in concept_priority.items():
                if concept_name in front or concept_name in concept or concept in concept_name:
                    priority_score = rank
                    reason = item.reason
                    break

            card_with_meta = {
                **card,
                "batch_id": str(batch.batch_id),
                "card_index": idx,
                "lector_priority": priority_score,
                "lector_reason": reason,
            }
            scored_cards.append((priority_score, idx, card_with_meta))

    scored_cards.sort(key=lambda x: (x[0], x[1]))
    ordered_cards = [c[2] for c in scored_cards]

    return {
        "cards": ordered_cards,
        "count": len(ordered_cards),
        "lector_concepts": len(review_items),
    }


@router.get("/due/{course_id}", summary="List due flashcards", description="Return flashcards due for review today across all saved batches.")
async def get_due_flashcards(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    unassigned_only: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get flashcards due for review today across all saved batches for a course.

    Scans all active flashcard batches and returns cards whose FSRS `due` date
    is at or before the current time, plus any new cards (no FSRS data yet).
    """
    course = await get_course_for_read_or_404(db, course_id, user=user)
    if content_node_id is not None and unassigned_only:
        raise ValidationError("Cannot combine content_node_id and unassigned_only filters.")
    allowed_node_ids = normalize_node_id_set(
        await resolve_allowed_node_ids(
            db,
            course_id,
            content_node_id,
            include_descendants=include_descendants,
        )
    )

    batches = await list_active_flashcard_batches(db, user_id=course.user_id, course_id=course_id)
    srs_map = await load_user_flashcard_srs_map(
        db, user_id=user.id, batch_ids=[b.batch_id for b in batches]
    )
    now = datetime.now(timezone.utc)
    due_cards: list[dict] = []

    for batch in batches:
        for idx, raw_card in iter_active_cards(
            batch,
            allowed_node_ids=allowed_node_ids,
            unassigned_only=unassigned_only,
        ):
            card = overlay_user_fsrs_on_card(raw_card, srs_map.get((batch.batch_id, idx)))
            due_dt = parse_card_due(card)
            if due_dt is not None and due_dt > now:
                continue
            due_cards.append(
                {
                    **card,
                    "batch_id": str(batch.batch_id),
                    "card_index": idx,
                }
            )

    # Adjust card order based on cognitive load (easier cards first when loaded)
    try:
        from services.cognitive_load import compute_cognitive_load, adjust_review_order_for_load

        cl = await compute_cognitive_load(db, user.id, course_id)
        if cl.get("score", 0) >= 0.5:
            due_cards = adjust_review_order_for_load(cl["score"], due_cards)
    except (SQLAlchemyError, ValueError, KeyError, TypeError):
        logger.exception("Cognitive load adjustment failed (best-effort)")

    return {"cards": due_cards, "due_count": len(due_cards), "total_batches": len(batches)}


@router.get("/confusion-pairs/{course_id}", summary="Get confusion pairs", description="Return confused concept pairs for side-by-side comparison review.")
async def get_confusion_pairs(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get confused concept pairs for side-by-side comparison review."""
    await get_course_for_read_or_404(db, course_id, user=user)

    from services.loom_confusion import get_confused_concepts

    pairs = await get_confused_concepts(db, course_id)

    # Enrich with concept descriptions from knowledge nodes
    if pairs:
        from models.knowledge_graph import KnowledgeNode

        result = await db.execute(
            select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
        )
        nodes = {n.name.lower(): n for n in result.scalars().all()}

        for pair in pairs:
            node_a = nodes.get(pair["concept_a"].lower())
            node_b = nodes.get(pair["concept_b"].lower())
            pair["description_a"] = node_a.description if node_a and node_a.description else None
            pair["description_b"] = node_b.description if node_b and node_b.description else None

    return {"pairs": pairs, "count": len(pairs)}
