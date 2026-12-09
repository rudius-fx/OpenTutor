"""Flashcard + FSRS spaced repetition API endpoints."""

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from libs.exceptions import NotFoundError, ValidationError, reraise_as_app_error
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from database import get_db
from models.content import CourseContentTree
from models.generated_asset import GeneratedAsset
from models.user import User
from services.auth.dependency import get_current_user
from services.content.subtree import collect_subtree_nodes
from services.course_access import get_course_or_404
from services.llm.readiness import ensure_llm_ready

logger = logging.getLogger(__name__)

router = APIRouter()

FLASHCARD_ASSET_TYPES = ("flashcards", "flashcard")


def _extract_asset_content_and_cards(asset: GeneratedAsset) -> tuple[dict, list]:
    """Safely parse GeneratedAsset.content (dict or JSON string) and return (content_dict, cards_list)."""
    content = asset.content
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (ValueError, TypeError):
            return {}, []
    if not isinstance(content, dict):
        return {}, []
    raw_cards = content.get("cards")
    if not isinstance(raw_cards, list):
        return content, []
    return content, raw_cards


def _asset_metadata_dict(asset: GeneratedAsset) -> dict:
    meta = getattr(asset, "metadata_", None)
    return meta if isinstance(meta, dict) else {}


def _card_matches_scope(card: dict, batch: GeneratedAsset, allowed_node_ids: set[str] | None) -> bool:
    if allowed_node_ids is None:
        return True
    node_id = card.get("content_node_id") or _asset_metadata_dict(batch).get("content_node_id")
    return isinstance(node_id, str) and node_id in allowed_node_ids


async def _resolve_allowed_node_ids(
    db: AsyncSession,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
    include_descendants: bool,
) -> set[str] | None:
    if content_node_id is None:
        return None
    subtree = await collect_subtree_nodes(db, course_id, content_node_id)
    if subtree is None:
        raise NotFoundError("Content node not found")
    if include_descendants:
        return {str(node.id) for node in subtree}
    return {str(content_node_id)}


async def _get_owned_flashcard_asset_or_404(
    db: AsyncSession,
    batch_id: uuid.UUID,
    user_id: uuid.UUID,
) -> GeneratedAsset:
    result = await db.execute(
        select(GeneratedAsset).where(
            GeneratedAsset.batch_id == batch_id,
            GeneratedAsset.user_id == user_id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    asset = result.scalar_one_or_none()
    if asset is None:
        raise NotFoundError("Flashcard batch", batch_id)
    return asset


class GenerateRequest(BaseModel):
    course_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    count: int = 5
    mode: str | None = None  # learning mode: course_following, self_paced, exam_prep, maintenance


class ReviewRequest(BaseModel):
    card: dict
    rating: int = Field(ge=1, le=4)  # 1=Again, 2=Hard, 3=Good, 4=Easy
    batch_id: uuid.UUID | None = None
    card_index: int | None = Field(default=None, ge=0)


class SaveGeneratedFlashcardsRequest(BaseModel):
    course_id: uuid.UUID
    cards: list[dict]
    title: str | None = None
    replace_batch_id: uuid.UUID | None = None
    content_node_id: uuid.UUID | None = None


class UpdateFlashcardRequest(BaseModel):
    front: str | None = Field(default=None, max_length=5000)
    back: str | None = Field(default=None, max_length=5000)
    difficulty: Literal["easy", "medium", "hard"] | None = None


class CardRef(BaseModel):
    batch_id: uuid.UUID
    card_index: int = Field(ge=0)


class BatchArchiveCardsRequest(BaseModel):
    items: list[CardRef] = Field(min_length=1, max_length=200)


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


@router.post("/review", summary="Review a flashcard", description="Submit a flashcard review rating and get updated FSRS scheduling.")
async def review_flashcard_endpoint(
    body: ReviewRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Review a flashcard and get FSRS scheduling result."""
    from services.spaced_repetition.flashcards import review_flashcard

    # Pre-validate target persisted card BEFORE computing side effects / emitting events
    target_asset: GeneratedAsset | None = None
    target_content: dict = {}
    target_cards: list = []
    if body.batch_id is not None and body.card_index is not None:
        target_asset = await _get_owned_flashcard_asset_or_404(db, body.batch_id, user.id)
        target_content, target_cards = _extract_asset_content_and_cards(target_asset)
        if not (0 <= body.card_index < len(target_cards)):
            raise NotFoundError("Flashcard", f"{body.batch_id}:{body.card_index}")
        stored_card = target_cards[body.card_index]
        if not isinstance(stored_card, dict) or stored_card.get("is_archived") is True:
            raise NotFoundError("Flashcard", f"{body.batch_id}:{body.card_index}")

    updated_card = review_flashcard(body.card, body.rating)

    # Persist FSRS state back to the GeneratedAsset in the database.
    if target_asset is not None and body.card_index is not None:
        cards_copy = list(target_cards)
        cards_copy[body.card_index] = {
            **cards_copy[body.card_index],
            "fsrs": updated_card.get("fsrs", {}),
        }
        # Copy list + card dict and explicitly mark modified so SQLAlchemy emits UPDATE
        target_asset.content = {**target_content, "cards": cards_copy}
        flag_modified(target_asset, "content")

    # Emit standardized learning event for analytics + plugin hooks
    try:
        from services.analytics.events import emit_flashcard_reviewed
        card_id = body.card.get("id") or body.card.get("front", "unknown")[:40]
        course_id = body.card.get("course_id")
        if course_id:
            await emit_flashcard_reviewed(
                db,
                user_id=user.id,
                course_id=uuid.UUID(course_id) if isinstance(course_id, str) else course_id,
                card_id=str(card_id),
                rating=body.rating,
            )
    except (SQLAlchemyError, ValueError, TypeError):
        logger.exception("Flashcard learning event emission failed (best-effort)")

    # Sync flashcard review to LOOM concept mastery (bridges flashcard <-> knowledge graph)
    concept_names = body.card.get("knowledge_points") or body.card.get("concepts") or []
    if isinstance(concept_names, str):
        concept_names = [concept_names]
    course_id = body.card.get("course_id")
    if concept_names and course_id:
        try:
            from services.loom_mastery import update_concept_mastery
            is_correct = body.rating >= 3  # Good or Easy = correct recall
            cid = uuid.UUID(course_id) if isinstance(course_id, str) else course_id
            for concept in concept_names[:5]:  # Cap to avoid excessive DB ops
                await update_concept_mastery(db, user.id, str(concept), cid, correct=is_correct, question_type="free_response")
        except ImportError:
            logger.warning("Flashcard -> LOOM mastery sync failed: services.loom_mastery not found")
        except (SQLAlchemyError, ValueError, KeyError):
            logger.debug("Flashcard -> LOOM mastery sync failed (best-effort)")

    # Single commit covers FSRS persistence, analytics event, and mastery sync
    await db.commit()

    return {
        "card": updated_card,
        "next_review": updated_card.get("fsrs", {}).get("due"),
    }


@router.post("/cards/batch-archive", summary="Batch archive flashcards", description="Soft-archive multiple flashcards in place without shifting card indices.")
async def batch_archive_flashcards(
    body: BatchArchiveCardsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    batch_ids = list({item.batch_id for item in body.items})
    result = await db.execute(
        select(GeneratedAsset).where(
            GeneratedAsset.batch_id.in_(batch_ids),
            GeneratedAsset.user_id == user.id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    assets_by_batch = {asset.batch_id: asset for asset in result.scalars().all()}

    indices_by_batch: dict[uuid.UUID, list[int]] = {}
    for ref in body.items:
        indices_by_batch.setdefault(ref.batch_id, []).append(ref.card_index)

    archived_items: list[dict] = []
    for batch_id, indices in indices_by_batch.items():
        asset = assets_by_batch.get(batch_id)
        if asset is None:
            continue
        content, raw_cards = _extract_asset_content_and_cards(asset)
        cards_copy = list(raw_cards)
        changed = False
        seen_idx: set[int] = set()
        for idx in indices:
            if idx in seen_idx or not (0 <= idx < len(cards_copy)):
                continue
            seen_idx.add(idx)
            card = cards_copy[idx]
            if not isinstance(card, dict) or card.get("is_archived") is True:
                continue
            cards_copy[idx] = {**card, "is_archived": True}
            archived_items.append({"batch_id": str(batch_id), "card_index": idx})
            changed = True
        if changed:
            asset.content = {**content, "cards": cards_copy}
            flag_modified(asset, "content")

    if archived_items:
        await db.commit()
    return {"archived_count": len(archived_items), "items": archived_items}


@router.patch("/cards/{batch_id}/{card_index}", summary="Update a flashcard", description="Edit a single flashcard's front, back, or difficulty in place.")
async def update_flashcard(
    batch_id: uuid.UUID,
    body: UpdateFlashcardRequest,
    card_index: int = Path(..., ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    asset = await _get_owned_flashcard_asset_or_404(db, batch_id, user.id)
    content, raw_cards = _extract_asset_content_and_cards(asset)
    if not (0 <= card_index < len(raw_cards)):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")

    existing = raw_cards[card_index]
    if not isinstance(existing, dict) or existing.get("is_archived") is True:
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")

    fields = body.model_fields_set
    updated = {**existing}

    if "front" in fields:
        cleaned_front = (body.front or "").strip()
        if not cleaned_front:
            raise ValidationError("Flashcard front cannot be empty.")
        updated["front"] = cleaned_front

    if "back" in fields:
        cleaned_back = (body.back or "").strip()
        if not cleaned_back:
            raise ValidationError("Flashcard back cannot be empty.")
        updated["back"] = cleaned_back

    if "difficulty" in fields:
        if body.difficulty is None:
            raise ValidationError("Flashcard difficulty cannot be null.")
        updated["difficulty"] = body.difficulty

    cards_copy = list(raw_cards)
    cards_copy[card_index] = updated
    asset.content = {**content, "cards": cards_copy}
    flag_modified(asset, "content")
    await db.commit()

    return {
        **updated,
        "batch_id": str(asset.batch_id),
        "card_index": card_index,
    }


@router.delete("/cards/{batch_id}/{card_index}", summary="Archive a flashcard", description="Soft-archive a single flashcard in place (idempotent, preserves card indices).")
async def delete_flashcard(
    batch_id: uuid.UUID,
    card_index: int = Path(..., ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    asset = await _get_owned_flashcard_asset_or_404(db, batch_id, user.id)
    content, raw_cards = _extract_asset_content_and_cards(asset)
    if not (0 <= card_index < len(raw_cards)):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")

    existing = raw_cards[card_index]
    if not isinstance(existing, dict):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")

    if existing.get("is_archived") is not True:
        cards_copy = list(raw_cards)
        cards_copy[card_index] = {**existing, "is_archived": True}
        asset.content = {**content, "cards": cards_copy}
        flag_modified(asset, "content")
        await db.commit()

    return {"archived": True, "batch_id": str(asset.batch_id), "card_index": card_index}


@router.post("/generated/save", summary="Save generated flashcards", description="Persist a batch of generated flashcards as a reusable asset.")
async def save_generated_flashcards(
    body: SaveGeneratedFlashcardsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, body.course_id, user_id=user.id)

    if body.content_node_id is not None:
        node_check = await db.execute(
            select(CourseContentTree.id).where(
                CourseContentTree.id == body.content_node_id,
                CourseContentTree.course_id == body.course_id,
            )
        )
        if node_check.scalar_one_or_none() is None:
            raise ValidationError("Target content_node_id does not belong to this course.")

    normalized_cards: list[dict] = []
    node_id_str = str(body.content_node_id) if body.content_node_id is not None else None
    for card in body.cards:
        if isinstance(card, dict):
            if node_id_str and not card.get("content_node_id"):
                normalized_cards.append({**card, "content_node_id": node_id_str})
            else:
                normalized_cards.append(card)

    metadata: dict = {"count": len(normalized_cards)}
    if node_id_str:
        metadata["content_node_id"] = node_id_str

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


@router.get("/generated/{course_id}", summary="List saved flashcard batches", description="Return all saved flashcard batches for a course.")
async def list_generated_flashcards(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)

    from services.generated_assets import list_generated_asset_batches

    return await list_generated_asset_batches(
        db,
        user_id=user.id,
        course_id=course_id,
        asset_type="flashcards",
    )


@router.get("/lector-order/{course_id}", summary="Get LECTOR-ordered flashcards", description="Return due flashcards ordered by LECTOR semantic priority instead of FSRS due date.")
async def get_lector_ordered_flashcards(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get flashcards ordered by LECTOR semantic priority instead of pure FSRS due date.

    Merges LECTOR concept priority with flashcard content for a semantically-aware review order.
    """
    from services.lector import get_smart_review_session

    await get_course_or_404(db, course_id, user_id=user.id)
    allowed_node_ids = await _resolve_allowed_node_ids(db, course_id, content_node_id, include_descendants)

    # Get LECTOR priority order
    review_items = await get_smart_review_session(db, user.id, course_id, max_items=30)

    # Apply structured session ordering if experiment enables it
    from services.experiments.framework import get_experiment_config
    use_structured = get_experiment_config(
        user.id, "lector_scheduling_v1", "use_structured_session", default=False,
    )
    if use_structured and review_items:
        from services.lector_session import build_structured_session
        review_items = await build_structured_session(review_items, max_items=30)

    concept_priority = {item.concept_name.lower(): (i, item) for i, item in enumerate(review_items)}

    # Get all active flashcard batches
    result = await db.execute(
        select(GeneratedAsset).where(
            GeneratedAsset.user_id == user.id,
            GeneratedAsset.course_id == course_id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    batches = result.scalars().all()

    now = datetime.now(timezone.utc)
    scored_cards: list[tuple[float, int, dict]] = []

    for batch in batches:
        _, cards = _extract_asset_content_and_cards(batch)
        for idx, card in enumerate(cards):
            if not isinstance(card, dict) or card.get("is_archived") is True:
                continue
            if not _card_matches_scope(card, batch, allowed_node_ids):
                continue

            fsrs = card.get("fsrs")
            is_due = True
            if isinstance(fsrs, dict) and fsrs.get("due"):
                try:
                    due_dt = datetime.fromisoformat(fsrs["due"].replace("Z", "+00:00"))
                    is_due = due_dt <= now
                except (ValueError, TypeError) as exc:
                    logger.debug("Failed to parse FSRS due date: %s", exc)

            if not is_due:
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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get flashcards due for review today across all saved batches for a course.

    Scans all active flashcard batches and returns cards whose FSRS `due` date
    is at or before the current time, plus any new cards (no FSRS data yet).
    """
    await get_course_or_404(db, course_id, user_id=user.id)
    allowed_node_ids = await _resolve_allowed_node_ids(db, course_id, content_node_id, include_descendants)

    result = await db.execute(
        select(GeneratedAsset).where(
            GeneratedAsset.user_id == user.id,
            GeneratedAsset.course_id == course_id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    batches = result.scalars().all()

    now = datetime.now(timezone.utc)
    due_cards: list[dict] = []

    for batch in batches:
        _, cards = _extract_asset_content_and_cards(batch)
        for idx, card in enumerate(cards):
            if not isinstance(card, dict) or card.get("is_archived") is True:
                continue
            if not _card_matches_scope(card, batch, allowed_node_ids):
                continue

            card_meta = {
                **card,
                "batch_id": str(batch.batch_id),
                "card_index": idx,
            }
            fsrs = card.get("fsrs")
            if not isinstance(fsrs, dict) or not fsrs:
                # New card — always due
                due_cards.append(card_meta)
            else:
                due_str = fsrs.get("due")
                if due_str:
                    try:
                        due_dt = datetime.fromisoformat(due_str.replace("Z", "+00:00"))
                        if due_dt <= now:
                            due_cards.append(card_meta)
                    except (ValueError, TypeError):
                        due_cards.append(card_meta)
                else:
                    due_cards.append(card_meta)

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
    await get_course_or_404(db, course_id, user_id=user.id)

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
