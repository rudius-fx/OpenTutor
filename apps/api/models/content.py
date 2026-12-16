"""Course content tree model — stores parsed document structure (PageIndex pattern)."""

import uuid
from typing import Optional
from datetime import datetime

from sqlalchemy import String, DateTime, ForeignKey, Text, Integer, Index, func, Boolean, Float
from models.compat import CompatUUID, CompatJSONB, CompatTSVECTOR, CompatVector
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base


# Categories that contain course metadata/logistics rather than learnable knowledge
INFO_CATEGORIES: set[str] = {"syllabus", "assignment", "exam_schedule"}


class CourseContentTree(Base):
    """Hierarchical content tree node.

    Follows PageIndex pattern: PDF → Markdown → tree structure.
    Each node represents a section/subsection of the document.
    """

    __tablename__ = "course_content_tree"

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, ForeignKey("courses.id", ondelete="CASCADE"))
    parent_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("course_content_tree.id", ondelete="CASCADE"), nullable=True
    )

    # Tree structure
    title: Mapped[str] = mapped_column(String(500))
    content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    level: Mapped[int] = mapped_column(Integer, default=0)  # 0=root, 1=chapter, 2=section, etc.
    order_index: Mapped[int] = mapped_column(Integer, default=0)  # Sibling ordering

    # Source info
    source_file: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    source_type: Mapped[str] = mapped_column(String(20), default="pdf")  # pdf, url, manual

    # Content classification: knowledge (lecture_slides, textbook, notes) vs info (assignment, exam_schedule, syllabus)
    content_category: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    # Block editor content (source of truth when present; legacy nodes use `content`)
    blocks_json: Mapped[Optional[dict]] = mapped_column(CompatJSONB, nullable=True)

    # Search & embedding
    search_vector: Mapped[Optional[str]] = mapped_column(CompatTSVECTOR, nullable=True)
    embedding: Mapped[Optional[list]] = mapped_column(CompatVector(1536), nullable=True)

    # Identity for cross-sync stability (docs/design/CONCEPT-SCHEDULING-DESIGN.md §8).
    # `identity_key` is assigned ONLY by the ingest identity matcher; never
    # recompute it from title/path anywhere else. `content_sha` is the normalised
    # content fingerprint used as a matching signal. `retired_at` marks a node
    # whose source section disappeared, so it can be restored within N days
    # instead of being hard-deleted. All three are nullable on purpose: step 1 of
    # the migration only adds the columns, the backfill is a separate command.
    identity_key: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    content_sha: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    retired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Metadata
    metadata_: Mapped[Optional[dict]] = mapped_column("metadata", CompatJSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    course = relationship("Course", back_populates="content_tree")
    children = relationship("CourseContentTree", back_populates="parent", cascade="all, delete-orphan")
    parent = relationship("CourseContentTree", back_populates="children", remote_side=[id])

Index("ix_content_tree_search_vector", CourseContentTree.search_vector)
Index("ix_content_tree_course_parent", CourseContentTree.course_id, CourseContentTree.parent_id)
Index("ix_content_tree_course_order", CourseContentTree.course_id, CourseContentTree.order_index)
Index(
    "uq_content_tree_course_identity_key",
    CourseContentTree.course_id,
    CourseContentTree.identity_key,
    unique=True,
)


class ContentSyncRun(Base):
    """One Markdown sync attempt and the identity verdict it produced.

    Written by the ingest gate (``services/ingestion/sync_gate.py``) so that a
    409 refusal, a dry run and an applied sync all leave the same auditable row.
    ``report_json`` holds the full old→new mapping; the scalar columns are the
    parts you want to query in SQL without parsing JSON.
    """

    __tablename__ = "content_sync_run"

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, ForeignKey("courses.id", ondelete="CASCADE"))
    source_file: Mapped[str] = mapped_column(String(500))

    # applied | blocked | dry_run
    status: Mapped[str] = mapped_column(String(20), default="dry_run")
    force: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)

    old_count: Mapped[int] = mapped_column(Integer, default=0)
    new_count: Mapped[int] = mapped_column(Integer, default=0)
    matched_count: Mapped[int] = mapped_column(Integer, default=0)
    min_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    report_json: Mapped[Optional[dict]] = mapped_column(CompatJSONB, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


Index("ix_content_sync_run_course_started", ContentSyncRun.course_id, ContentSyncRun.started_at)


class ContentSourceAlias(Base):
    """Old logical source path -> new one, after a note was moved between files.

    Append-only by contract: the ingest gate only ever inserts here, and nothing
    updates or deletes rows. It exists because a single ``source_file`` match
    cannot see a rename of the file itself (docs/design/CONCEPT-SCHEDULING-DESIGN.md §8.1).
    """

    __tablename__ = "content_source_alias"

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, ForeignKey("courses.id", ondelete="CASCADE"))
    old_source_file: Mapped[str] = mapped_column(String(500))
    new_source_file: Mapped[str] = mapped_column(String(500))
    run_id: Mapped[Optional[uuid.UUID]] = mapped_column(CompatUUID, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Index("ix_content_source_alias_course", ContentSourceAlias.course_id, ContentSourceAlias.old_source_file)
