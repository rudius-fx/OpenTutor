"""Per-problem spaced repetition state (FSRS).

Why this table exists
---------------------
Upstream OpenTutor schedules FSRS at *content-node* granularity: the only
place FSRS state lives is ``learning_progress``, keyed by
``(user_id, course_id, content_node_id)``. Consequences:

* ``practice_problems`` carries no memory state, so two different questions
  under the same knowledge point share one stability/difficulty pair.
* When ``content_node_id`` is NULL (the default for imported/demo problems)
  every such problem collapses onto a single row keyed by ``(user, course, NULL)``
  and pollutes each other's schedule.

This table restores a true "one memory unit = one reviewable item" model:
one row per ``(user_id, problem_id)``. ``learning_progress`` keeps its job
(concept-level mastery / BKT / gap diagnosis) and is NOT replaced.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.compat import CompatUUID


class ProblemSRS(Base):
    """FSRS scheduling state for a single (user, problem) pair."""

    __tablename__ = "problem_srs"
    __table_args__ = (
        UniqueConstraint("user_id", "problem_id", name="uq_problem_srs_user_problem"),
        # Hot path: "what is due for this user in this course".
        Index("ix_problem_srs_user_course_due", "user_id", "course_id", "next_review_at"),
        # Hot path: "what is due for this user in this standalone problem set".
        Index("ix_problem_srs_user_set_due", "user_id", "problem_set_id", "next_review_at"),
        # Secondary: global due list across courses (today queue).
        Index("ix_problem_srs_user_due", "user_id", "next_review_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    problem_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("practice_problems.id", ondelete="CASCADE"), nullable=False
    )
    # Denormalised for queue queries; nullable for standalone Workshop practice.
    course_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("courses.id", ondelete="SET NULL"), nullable=True
    )
    problem_set_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("problem_sets.id", ondelete="SET NULL"), nullable=True
    )

    # --- FSRS 4.5 state (naming mirrors learning_progress for consistency) ---
    fsrs_difficulty: Mapped[float] = mapped_column(Float, default=5.0)  # 1-10
    fsrs_stability: Mapped[float] = mapped_column(Float, default=0.0)  # days to 90% recall
    fsrs_reps: Mapped[int] = mapped_column(Integer, default=0)
    fsrs_lapses: Mapped[int] = mapped_column(Integer, default=0)
    fsrs_state: Mapped[str] = mapped_column(String(20), default="new")
    # new | learning | review | relearning

    next_review_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # --- Provenance / analytics ---
    last_rating: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 1-4
    total_reviews: Mapped[int] = mapped_column(Integer, default=0)
    total_correct: Mapped[int] = mapped_column(Integer, default=0)
    review_suspended: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
