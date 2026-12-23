"""独立题目集（ProblemSet）工坊核心模型（v0.44.0 / v0.47.0）。

包含：
- ProblemSet：独立于课程的一等公民题目集（flat | workbook | past_papers）
- ProblemSetSection：集内章节目录（chapter）或固定套卷元数据（paper）
- CourseProblemSet：课程动态挂载题目集关联
- CourseProblemBinding：课程维度的单题章节映射与单题隐藏覆写
- UserProblemSetPreference：用户级题目集偏好（如主动开启「加入今日复习」）
- UserPaperPreference：用户级单套卷模考保护偏好覆盖（v0.47.0 · sqlite_20261222_05）
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base
from models.compat import CompatJSONB, CompatUUID


class ProblemSet(Base):
    """独立题目集（自由题集 / 练习册 / 真题试卷集）。"""

    __tablename__ = "problem_sets"
    __table_args__ = (
        Index("ix_problem_sets_owner", "owner_id"),
        Index("ix_problem_sets_visibility_featured", "visibility", "is_featured", "is_archived"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # flat | workbook | past_papers
    organization_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="flat", server_default="flat"
    )
    # private | internal_public | guest_public
    visibility: Mapped[str] = mapped_column(
        String(20), nullable=False, default="private", server_default="private"
    )
    is_featured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    is_course_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    tags: Mapped[Optional[list]] = mapped_column(CompatJSONB, nullable=True)
    metadata_: Mapped[Optional[dict]] = mapped_column("metadata", CompatJSONB, nullable=True)
    is_archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    sections = relationship("ProblemSetSection", back_populates="problem_set", cascade="all, delete-orphan")


class ProblemSetSection(Base):
    """题目集内部分组：章节目录（chapter）或固定套卷（paper）。"""

    __tablename__ = "problem_set_sections"
    __table_args__ = (
        Index("ix_problem_set_sections_set_order", "problem_set_id", "order_index"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    problem_set_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("problem_sets.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("problem_set_sections.id", ondelete="SET NULL"), nullable=True
    )
    # chapter | paper
    section_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="chapter", server_default="chapter"
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    order_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # 当 section_type == "paper" 时存储套卷配置（duration_minutes, total_points, year, source_label, paper_kind, exam_shield, sections 等）
    paper_config: Mapped[Optional[dict]] = mapped_column(CompatJSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    problem_set = relationship("ProblemSet", back_populates="sections")


class CourseProblemSet(Base):
    """课程动态挂载题目集关联。"""

    __tablename__ = "course_problem_sets"
    __table_args__ = (
        UniqueConstraint("course_id", "problem_set_id", name="uq_course_problem_set"),
        Index("ix_course_problem_sets_course", "course_id", "sort_order"),
        Index("ix_course_problem_sets_set", "problem_set_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    problem_set_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("problem_sets.id", ondelete="CASCADE"), nullable=False
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CourseProblemBinding(Base):
    """课程维度对单道题目的覆写（章节映射与单题隐藏）。"""

    __tablename__ = "course_problem_bindings"
    __table_args__ = (
        UniqueConstraint("course_id", "problem_id", name="uq_course_problem_binding"),
        Index("ix_course_problem_bindings_course_node", "course_id", "content_node_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    problem_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("practice_problems.id", ondelete="CASCADE"), nullable=False
    )
    content_node_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("course_content_tree.id", ondelete="SET NULL"), nullable=True
    )
    is_hidden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserProblemSetPreference(Base):
    """用户对独立题目集的个人偏好（如主动纳入首页今日复习队列）。"""

    __tablename__ = "user_problem_set_preferences"
    __table_args__ = (
        UniqueConstraint("user_id", "problem_set_id", name="uq_user_problem_set_pref"),
        Index("ix_user_problem_set_pref_user_today", "user_id", "include_in_today_queue"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    problem_set_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("problem_sets.id", ondelete="CASCADE"), nullable=False
    )
    include_in_today_queue: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserPaperPreference(Base):
    """用户对单套固定套卷或课程动态试卷的模考保护个人偏好覆盖（v0.47.0 · sqlite_20261222_05）。"""

    __tablename__ = "user_paper_preferences"
    __table_args__ = (
        UniqueConstraint("user_id", "target_type", "target_id", name="uq_user_paper_pref"),
        Index("ix_user_paper_pref_user_type", "user_id", "target_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # section (ProblemSetSection) | course_paper (GeneratedAsset exam_paper)
    target_type: Mapped[str] = mapped_column(String(20), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(CompatUUID, nullable=False)
    # lock | unlock
    shield_override: Mapped[str] = mapped_column(String(10), nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
