"""用户级闪卡 FSRS 状态读写与卡片叠加服务（多用户隔离）。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from models.user_flashcard_srs import UserFlashcardSRS


def default_new_card_fsrs() -> dict[str, Any]:
    """返回干净的新卡初始 FSRS 字典（绝不回退读共享 JSON 中的残留数据）。"""
    return {
        "difficulty": 5.0,
        "stability": 0.0,
        "reps": 0,
        "lapses": 0,
        "state": "new",
        "last_review": None,
        "due": None,
    }


def srs_row_to_fsrs_dict(row: UserFlashcardSRS | None) -> dict[str, Any]:
    if row is None:
        return default_new_card_fsrs()
    due_utc = as_utc(row.due_at) if row.due_at is not None else None
    last_rev_utc = as_utc(row.last_reviewed_at) if row.last_reviewed_at is not None else None
    return {
        "difficulty": float(row.fsrs_difficulty if row.fsrs_difficulty is not None else 5.0),
        "stability": float(row.fsrs_stability if row.fsrs_stability is not None else 0.0),
        "reps": int(row.fsrs_reps or 0),
        "lapses": int(row.fsrs_lapses or 0),
        "state": row.fsrs_state or "new",
        "last_review": last_rev_utc.isoformat() if last_rev_utc is not None else None,
        "due": due_utc.isoformat() if due_utc is not None else None,
    }


def overlay_user_fsrs_on_card(
    card: dict[str, Any],
    srs_row: UserFlashcardSRS | None,
) -> dict[str, Any]:
    """返回浅拷贝后的新卡片字典，fsrs 完全由当前用户 UserFlashcardSRS 构造。"""
    return {
        **card,
        "fsrs": srs_row_to_fsrs_dict(srs_row),
    }


async def load_user_flashcard_srs_map(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    batch_ids: Sequence[uuid.UUID],
) -> dict[tuple[uuid.UUID, int], UserFlashcardSRS]:
    """批量加载当前用户在目标闪卡批次集合下的 FSRS 映射。"""
    unique_bids = list(dict.fromkeys(batch_ids))
    if not unique_bids:
        return {}
    rows = (
        await db.execute(
            select(UserFlashcardSRS).where(
                UserFlashcardSRS.user_id == user_id,
                UserFlashcardSRS.batch_id.in_(unique_bids),
            )
        )
    ).scalars().all()
    return {(row.batch_id, int(row.card_index)): row for row in rows}


def _parse_iso_utc(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return as_utc(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        return as_utc(dt)
    return None


async def upsert_user_flashcard_srs(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    batch_id: uuid.UUID,
    card_index: int,
    updated_fsrs: dict[str, Any],
    rating: int | None = None,
) -> UserFlashcardSRS:
    """原子 upsert 当前用户在 (batch_id, card_index) 的独立闪卡 FSRS 行（不提交事务）。"""
    existing = (
        await db.execute(
            select(UserFlashcardSRS).where(
                UserFlashcardSRS.user_id == user_id,
                UserFlashcardSRS.batch_id == batch_id,
                UserFlashcardSRS.card_index == card_index,
            )
        )
    ).scalar_one_or_none()

    diff = float(updated_fsrs.get("difficulty", 5.0))
    stab = float(updated_fsrs.get("stability", 0.0))
    reps = int(updated_fsrs.get("reps", 0))
    lapses = int(updated_fsrs.get("lapses", 0))
    state = str(updated_fsrs.get("state") or "new")[:20]
    due_dt = _parse_iso_utc(updated_fsrs.get("due"))
    last_rev_dt = _parse_iso_utc(updated_fsrs.get("last_review")) or datetime.now(timezone.utc)

    if existing is None:
        row = UserFlashcardSRS(
            user_id=user_id,
            course_id=course_id,
            batch_id=batch_id,
            card_index=card_index,
            fsrs_difficulty=diff,
            fsrs_stability=stab,
            fsrs_reps=reps,
            fsrs_lapses=lapses,
            fsrs_state=state,
            due_at=due_dt,
            last_reviewed_at=last_rev_dt,
            last_rating=rating,
            total_reviews=max(1, reps),
        )
        db.add(row)
        await db.flush()
        return row

    existing.course_id = course_id
    existing.fsrs_difficulty = diff
    existing.fsrs_stability = stab
    existing.fsrs_reps = reps
    existing.fsrs_lapses = lapses
    existing.fsrs_state = state
    existing.due_at = due_dt
    existing.last_reviewed_at = last_rev_dt
    existing.last_rating = rating
    existing.total_reviews = int(existing.total_reviews or 0) + 1
    await db.flush()
    return existing
