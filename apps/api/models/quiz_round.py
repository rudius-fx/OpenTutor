"""M1d 测验/考试轮次模型（QuizRound & QuizRoundItem）。

支持 D18（整轮做完才归档、未答完可续做）、D19（服务端防重提交唯一真相）与 D20（预留 kind="exam"）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.compat import CompatUUID


class QuizRound(Base):
    """一次测验或模拟考试轮次。"""

    __tablename__ = "quiz_rounds"
    __table_args__ = (
        Index("ix_quiz_round_user_course_status", "user_id", "course_id", "status"),
        Index("ix_quiz_round_user_set_status", "user_id", "problem_set_id", "status"),
        Index(
            "uq_quiz_round_active_user_course_kind",
            "user_id",
            "course_id",
            "kind",
            unique=True,
            sqlite_where=sa.text("status = 'in_progress' AND course_id IS NOT NULL"),
        ),
        Index(
            "uq_quiz_round_active_user_set_kind",
            "user_id",
            "problem_set_id",
            "kind",
            unique=True,
            sqlite_where=sa.text("status = 'in_progress' AND course_id IS NULL AND problem_set_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="CASCADE")
    )
    course_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("courses.id", ondelete="SET NULL"), nullable=True
    )
    problem_set_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("problem_sets.id", ondelete="SET NULL"), nullable=True
    )
    section_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("problem_set_sections.id", ondelete="SET NULL"), nullable=True
    )
    content_node_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("course_content_tree.id", ondelete="SET NULL"), nullable=True
    )

    # quiz | exam
    kind: Mapped[str] = mapped_column(String(20), default="quiz")
    # in_progress | completed | abandoned
    status: Mapped[str] = mapped_column(String(20), default="in_progress")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class QuizRoundItem(Base):
    """轮次内的单题快照与作答状态。"""

    __tablename__ = "quiz_round_items"
    __table_args__ = (
        UniqueConstraint("round_id", "problem_id", name="uq_quiz_round_item_round_problem"),
        Index("ix_quiz_round_item_round_order", "round_id", "order_index"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    round_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("quiz_rounds.id", ondelete="CASCADE")
    )
    problem_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("practice_problems.id", ondelete="CASCADE")
    )
    order_index: Mapped[int] = mapped_column(Integer, default=0)

    user_answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_correct: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
