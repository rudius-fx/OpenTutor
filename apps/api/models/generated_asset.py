"""Versioned generated assets for notes, study plans, and flashcards."""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, func
from models.compat import CompatJSONB, CompatUUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class GeneratedAsset(Base):
    """Stores versioned AI-generated assets outside the core question bank."""

    __tablename__ = "generated_assets"
    __table_args__ = (
        Index("ix_generated_assets_user_course_type", "user_id", "course_id", "asset_type"),
        Index("ix_generated_assets_course_type_archived", "course_id", "asset_type", "is_archived"),
        Index("ix_generated_assets_user_type_updated", "user_id", "asset_type", "updated_at"),
        Index("ix_generated_assets_batch_id", "batch_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[Optional[uuid.UUID]] = mapped_column(CompatUUID, ForeignKey("courses.id", ondelete="SET NULL"), nullable=True)
    asset_type: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[dict] = mapped_column(CompatJSONB, nullable=False)
    metadata_: Mapped[Optional[dict]] = mapped_column("metadata", CompatJSONB, nullable=True)
    batch_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, nullable=False, default=uuid.uuid4)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
