"""Forgetting curve prediction using FSRS retrievability.

Uses R(t) = (1 + t/(9*S))^-1 to predict when each knowledge point
will drop below the retention threshold.
"""

import uuid
import logging
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree
from models.course import Course
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.progress import LearningProgress
from services.spaced_repetition.retention import (
    DEFAULT_DESIRED_RETENTION,
    resolve_user_scheduling_prefs,
)

logger = logging.getLogger(__name__)

# Default retention threshold (90% matches FSRS default)
_RETENTION_THRESHOLD = 0.90

# Warn threshold — below this, the knowledge point needs urgent review
_URGENT_THRESHOLD = 0.70


@dataclass
class ForgettingPrediction:
    """Prediction for a single knowledge point."""
    content_node_id: str | None
    title: str
    current_retrievability: float  # 0.0-1.0
    stability_days: float
    days_until_threshold: float  # days until recall drops below retention threshold
    predicted_drop_date: str  # ISO date
    urgency: str  # ok | warning | urgent | overdue
    last_reviewed: str | None
    mastery_score: float


from libs.datetime_utils import as_utc as _as_utc


def _retrievability(elapsed_days: float, stability: float) -> float:
    """FSRS retrievability: R(t) = (1 + t/(9*S))^-1"""
    if stability <= 0:
        return 0.0
    return pow(1 + elapsed_days / (9 * stability), -1)


def _days_until_retention(stability: float, threshold: float = _RETENTION_THRESHOLD) -> float:
    """Calculate days until retrievability drops to threshold.

    From R(t) = (1 + t/(9*S))^-1, solve for t:
    t = 9 * S * (1/R - 1)
    """
    if stability <= 0 or threshold <= 0 or threshold >= 1:
        return 0.0
    return 9 * stability * (1 / threshold - 1)


async def predict_forgetting(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
) -> dict:
    """Generate forgetting forecast for a course.

    v0.14.0: 优先基于概念级 ConceptMastery + KnowledgeNode 预测（使用课程/全局 desired_retention，
    已暂停概念不计入 urgent_count）；若课程尚无概念练习记录则回退到 LearningProgress。
    """
    now = datetime.now(timezone.utc)
    retention_threshold = _RETENTION_THRESHOLD
    if isinstance(db, AsyncSession):
        course = (
            await db.execute(select(Course).where(Course.id == course_id))
        ).scalars().first()
        prefs = await resolve_user_scheduling_prefs(db, user_id, course=course)
        retention_threshold = prefs.desired_retention

    predictions: list[dict] = []
    urgent_count = 0
    warning_count = 0
    source = "progress"

    # 1. 优先读取概念级 ConceptMastery
    concept_rows = []
    if isinstance(db, AsyncSession):
        concept_res = await db.execute(
            select(ConceptMastery, KnowledgeNode, CourseContentTree.title)
            .join(KnowledgeNode, ConceptMastery.knowledge_node_id == KnowledgeNode.id)
            .outerjoin(CourseContentTree, KnowledgeNode.content_node_id == CourseContentTree.id)
            .where(
                ConceptMastery.user_id == user_id,
                KnowledgeNode.course_id == course_id,
                ConceptMastery.practice_count > 0,
            )
        )
        concept_rows = list(concept_res.all())

    if concept_rows:
        source = "concept"
        for cm, node, chapter_title in concept_rows:
            stability = float(cm.stability_days or 0.0)
            last_review = cm.last_practiced_at
            if not last_review or stability <= 0:
                continue

            elapsed_days = max((now - _as_utc(last_review)).total_seconds() / 86400, 0.0)
            current_r = _retrievability(elapsed_days, stability)
            total_days_to_threshold = _days_until_retention(stability, retention_threshold)
            remaining_days = max(total_days_to_threshold - elapsed_days, 0.0)

            is_suspended = bool(cm.review_suspended)
            if is_suspended:
                urgency = "suspended"
            elif current_r < _URGENT_THRESHOLD:
                urgency = "overdue"
                urgent_count += 1
            elif current_r < retention_threshold:
                urgency = "urgent"
                urgent_count += 1
            elif remaining_days < 2:
                urgency = "warning"
                warning_count += 1
            else:
                urgency = "ok"

            predicted_drop_date = (now + timedelta(days=remaining_days)).isoformat()
            predictions.append({
                "concept_id": str(node.id),
                "content_node_id": str(node.content_node_id) if node.content_node_id else None,
                "title": node.name,
                "chapter_title": chapter_title,
                "current_retrievability": round(current_r, 3),
                "stability_days": round(stability, 1),
                "days_until_threshold": round(remaining_days, 1),
                "predicted_drop_date": predicted_drop_date,
                "due_date": cm.due_date.isoformat() if cm.due_date else None,
                "needs_variant": bool(cm.needs_variant),
                "review_suspended": is_suspended,
                "urgency": urgency,
                "last_reviewed": _as_utc(last_review).isoformat() if last_review else None,
                "mastery_score": round(cm.mastery_score or 0.0, 3),
            })
    else:
        # 2. 回退到传统章节级 LearningProgress
        result = await db.execute(
            select(LearningProgress, CourseContentTree.title)
            .outerjoin(CourseContentTree, LearningProgress.content_node_id == CourseContentTree.id)
            .where(
                LearningProgress.user_id == user_id,
                LearningProgress.course_id == course_id,
                LearningProgress.fsrs_reps > 0,
            )
        )
        rows = result.all()

        for progress, title in rows:
            stability = progress.fsrs_stability
            last_review = progress.last_studied_at

            if not last_review or stability <= 0:
                continue

            elapsed_days = max((now - _as_utc(last_review)).total_seconds() / 86400, 0.0)
            current_r = _retrievability(elapsed_days, stability)

            total_days_to_threshold = _days_until_retention(stability, retention_threshold)
            remaining_days = max(total_days_to_threshold - elapsed_days, 0.0)

            if current_r < _URGENT_THRESHOLD:
                urgency = "overdue"
                urgent_count += 1
            elif current_r < retention_threshold:
                urgency = "urgent"
                urgent_count += 1
            elif remaining_days < 2:
                urgency = "warning"
                warning_count += 1
            else:
                urgency = "ok"

            predicted_drop_date = (now + timedelta(days=remaining_days)).isoformat()

            predictions.append({
                "concept_id": None,
                "content_node_id": str(progress.content_node_id) if progress.content_node_id else None,
                "title": title or "Course-level",
                "chapter_title": title,
                "current_retrievability": round(current_r, 3),
                "stability_days": round(stability, 1),
                "days_until_threshold": round(remaining_days, 1),
                "predicted_drop_date": predicted_drop_date,
                "due_date": None,
                "needs_variant": False,
                "review_suspended": False,
                "urgency": urgency,
                "last_reviewed": _as_utc(last_review).isoformat() if last_review else None,
                "mastery_score": round(progress.mastery_score, 3),
            })

    # Sort by urgency (overdue first, suspended last, then by days_until_threshold ascending)
    urgency_order = {"overdue": 0, "urgent": 1, "warning": 2, "ok": 3, "suspended": 4}
    predictions.sort(key=lambda p: (urgency_order.get(p["urgency"], 5), p["days_until_threshold"]))

    return {
        "course_id": str(course_id),
        "generated_at": now.isoformat(),
        "source": source,
        "desired_retention": round(retention_threshold, 4),
        "total_items": len(predictions),
        "urgent_count": urgent_count,
        "warning_count": warning_count,
        "predictions": predictions,
    }
