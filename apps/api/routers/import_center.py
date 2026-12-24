"""v0.30.0 统一多文件导入中心路由（前缀 /api/import-center）。"""

from __future__ import annotations

from typing import Literal
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from config import resolve_import_llm_concurrency, resolve_import_llm_max_concurrency
from database import get_db
from models.user import User
from services.auth.dependency import get_current_user
from services.import_center.pipeline import (
    apply_unified_import_job,
    cancel_unified_import_job,
    create_unified_import_job,
    get_unified_import_job,
    resume_unified_import_job,
)

router = APIRouter()

SourceRole = Literal["auto", "questions", "answers", "mixed", "outline"]
SourcePriority = Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"]
ImportMode = Literal["bank", "single_paper", "multi_paper"]
PaperKind = Literal["past_exam", "mock", "practice"]


class UnifiedImportSourceSpec(BaseModel):
    source_id: uuid.UUID
    role: SourceRole = "auto"
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    max_pages: int | None = Field(default=None, ge=1)
    use_vision_ocr: bool = False
    paper_group_id: str | None = Field(default=None, max_length=64)


class UnifiedImportInlineTextSpec(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=500_000)
    role: SourceRole = "mixed"
    paper_group_id: str | None = Field(default=None, max_length=64)


class UnifiedImportPaperGroupSpec(BaseModel):
    group_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    paper_kind: PaperKind = "past_exam"
    exam_shield: bool | None = None
    duration_minutes: int = Field(default=90, ge=5, le=600)
    year: int | None = Field(default=None, ge=1900, le=2100)


class CreateUnifiedImportJobRequest(BaseModel):
    course_id: uuid.UUID | None = None
    target_problem_set_id: uuid.UUID | None = None
    sources: list[UnifiedImportSourceSpec] = Field(default_factory=list, max_length=20)
    inline_texts: list[UnifiedImportInlineTextSpec] = Field(default_factory=list, max_length=10)
    import_mode: ImportMode = "bank"
    paper_groups: list[UnifiedImportPaperGroupSpec] = Field(default_factory=list, max_length=20)
    extract_outline: bool = True
    extract_problems: bool = True
    extract_answers: bool = True
    extract_flashcards: bool = False
    reorder_by_file: bool = False
    use_llm_parser: bool = True
    skip_duplicates: bool = True
    auto_complete_solutions: bool = False
    source_priority: SourcePriority = "exercise"
    source_label: str | None = Field(default=None, max_length=80)
    llm_concurrency: int | None = Field(default=None, ge=1, le=4096)


class ApplyUnifiedImportJobRequest(BaseModel):
    apply_chapters: bool = True
    create_new_chapters: bool = True
    reorder_by_file: bool | None = None
    apply_problems: bool = True
    apply_flashcards: bool = True
    skip_duplicates: bool | None = None
    auto_complete_solutions: bool | None = None
    source_priority: SourcePriority | None = None
    source_label: str | None = Field(default=None, max_length=80)
    target_mode: Literal["course_default", "new_set", "existing_set"] = "course_default"
    target_problem_set_id: uuid.UUID | None = None
    target_section_id: uuid.UUID | None = None
    target_content_node_id: uuid.UUID | None = None
    new_set_title: str | None = Field(default=None, max_length=200)
    new_set_description: str | None = Field(default=None, max_length=2000)
    new_set_organization_mode: Literal["flat", "workbook", "past_papers"] = "flat"
    new_set_visibility: Literal["private", "internal_public", "guest_public"] = "private"
    create_sections_from_chapters: bool = False
    section_chapter_strategy: Literal["from_files", "ai_reorganize", "none"] | None = None
    mount_to_course: bool = True
    import_mode: ImportMode | None = None
    paper_groups: list[UnifiedImportPaperGroupSpec] | None = None
    single_paper_config: UnifiedImportPaperGroupSpec | None = None


class ResumeUnifiedImportJobRequest(BaseModel):
    mode: Literal["retry_llm", "fallback_rules"] = "retry_llm"
    llm_concurrency: int | None = Field(default=None, ge=1, le=4096)


@router.get("/config", summary="Get unified import concurrency defaults and server limits")
async def get_import_center_config(
    _user: User = Depends(get_current_user),
):
    return {
        "default_llm_concurrency": resolve_import_llm_concurrency(),
        "max_llm_concurrency": resolve_import_llm_max_concurrency(),
    }


@router.post("/jobs", status_code=201, summary="Create and launch a multi-file unified import analysis job")
async def start_unified_import(
    body: CreateUnifiedImportJobRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await create_unified_import_job(
        db,
        user_id=user.id,
        user=user,
        course_id=body.course_id,
        target_problem_set_id=body.target_problem_set_id,
        sources=[s.model_dump() for s in body.sources],
        inline_texts=[t.model_dump() for t in body.inline_texts],
        options={
            "import_mode": body.import_mode,
            "paper_groups": [g.model_dump() for g in body.paper_groups],
            "extract_outline": body.extract_outline,
            "extract_problems": body.extract_problems,
            "extract_answers": body.extract_answers,
            "extract_flashcards": body.extract_flashcards,
            "reorder_by_file": body.reorder_by_file,
            "use_llm_parser": body.use_llm_parser,
            "skip_duplicates": body.skip_duplicates,
            "auto_complete_solutions": body.auto_complete_solutions,
            "source_priority": body.source_priority,
            "source_label": body.source_label,
            "llm_concurrency": body.llm_concurrency,
        },
    )


@router.get("/jobs/{job_id}", summary="Get unified import job progress and review plan")
async def fetch_unified_import(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await get_unified_import_job(db, user_id=user.id, job_id=job_id)


@router.post("/jobs/{job_id}/apply", summary="Apply a reviewed unified import plan to the course")
async def apply_unified_import(
    job_id: uuid.UUID,
    body: ApplyUnifiedImportJobRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    req = body or ApplyUnifiedImportJobRequest()
    return await apply_unified_import_job(
        db,
        user_id=user.id,
        user=user,
        job_id=job_id,
        apply_chapters=req.apply_chapters,
        create_new_chapters=req.create_new_chapters,
        reorder_by_file=req.reorder_by_file,
        apply_problems=req.apply_problems,
        apply_flashcards=req.apply_flashcards,
        skip_duplicates=req.skip_duplicates,
        auto_complete_solutions=req.auto_complete_solutions,
        source_priority=req.source_priority,
        source_label=req.source_label,
        target_mode=req.target_mode,
        target_problem_set_id=req.target_problem_set_id,
        target_section_id=req.target_section_id,
        target_content_node_id=req.target_content_node_id,
        new_set_title=req.new_set_title,
        new_set_description=req.new_set_description,
        new_set_organization_mode=req.new_set_organization_mode,
        new_set_visibility=req.new_set_visibility,
        create_sections_from_chapters=req.create_sections_from_chapters,
        section_chapter_strategy=req.section_chapter_strategy,
        mount_to_course=req.mount_to_course,
        import_mode=req.import_mode,
        paper_groups=[g.model_dump() for g in req.paper_groups] if req.paper_groups is not None else None,
        single_paper_config=req.single_paper_config.model_dump() if req.single_paper_config is not None else None,
    )


@router.post("/jobs/{job_id}/resume", summary="Resume a paused unified import job from checkpoint")
async def resume_unified_import(
    job_id: uuid.UUID,
    body: ResumeUnifiedImportJobRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await resume_unified_import_job(
        db,
        user_id=user.id,
        job_id=job_id,
        mode=body.mode,
        llm_concurrency=body.llm_concurrency,
    )


@router.post("/jobs/{job_id}/cancel", summary="Cancel an active or pending-review unified import job")
async def cancel_unified_import(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await cancel_unified_import_job(db, user_id=user.id, job_id=job_id)
