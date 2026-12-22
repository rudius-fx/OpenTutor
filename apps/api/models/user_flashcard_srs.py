"""用户级闪卡 FSRS 复习状态表（彻底隔离多用户对公开课共享闪卡的记忆曲线）。"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.compat import CompatUUID


class UserFlashcardSRS(Base):
    """按 (user_id, batch_id, card_index) 独立存储每名用户的闪卡 FSRS 排期状态。"""

    __tablename__ = "user_flashcard_srs"
    __table_args__ = (
        UniqueConstraint("user_id", "batch_id", "card_index", name="uq_user_flashcard_srs_key"),
        Index("ix_user_flashcard_srs_user_course_due", "user_id", "course_id", "due_at"),
        Index("ix_user_flashcard_srs_user_due", "user_id", "due_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    course_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, index=True, nullable=False)
    card_index: Mapped[int] = mapped_column(Integer, nullable=False)

    fsrs_difficulty: Mapped[float] = mapped_column(
        Float, nullable=False, default=5.0, server_default="5.0"
    )
    fsrs_stability: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    fsrs_reps: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    fsrs_lapses: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    fsrs_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="new", server_default="new"
    )
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_rating: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    total_reviews: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
