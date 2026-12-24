"""原题轻量导入与课程笔记覆盖批量复检路由。"""

from __future__ import annotations

from typing import Literal
import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.exceptions import ValidationError
from models.user import User
from schemas.quiz import (
    BatchCompleteSolutionsRequest,
    BatchCompleteSolutionsResponse,
    CheckCoverageItemResponse,
    CheckCoverageRequest,
    CheckCoverageResponse,
    ImportJobStatusResponse,
    ImportProblemsRequest,
    ImportProblemsResponse,
    ImportSourceJobRequest,
    ReconcileChaptersRequest,
    ReconcileChaptersResponse,
)
from services.auth.dependency import get_current_user
from services.content.chapter_assignment import reconcile_course_chapters
from services.course_access import get_course_or_404
from services.practice.answer_audit_service import (
    ApplySolutionFixesRequest,
    ApplySolutionFixesResponse,
    AuditSolutionsRequest,
    AuditSolutionsResponse,
    apply_course_solution_fixes,
    audit_course_problems,
)
from services.practice.explanation_service import complete_course_missing_solutions
from services.practice.import_jobs import (
    cancel_import_job,
    create_import_job,
    create_source_import_job,
    get_import_job,
    serialize_import_result as _serialize_import_result,
)
from services.practice.importer import (
    MAX_IMPORT_FILE_BYTES,
    extract_upload_payload,
    import_practice_problems,
)
from services.practice.note_coverage import check_course_note_coverage
from services.practice.source_policy import register_course_source_label
from services.upload_utils import read_upload_bounded

router = APIRouter()


@router.post(
    "/import",
    response_model=ImportProblemsResponse,
    summary="Import original practice problems",
    description="Import existing problems verbatim from structured items, JSON, CSV, or numbered text/Markdown with optional dry-run preview and note coverage audit.",
)
async def import_problems(
    body: ImportProblemsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, body.course_id, user_id=user.id)
    result = await import_practice_problems(
        db,
        course_id=body.course_id,
        items=[item.model_dump() for item in body.items] if body.items is not None else None,
        raw_text=body.raw_text,
        input_format=body.format,
        content_node_id=body.content_node_id,
        assignment_mode=body.assignment_mode,
        skip_duplicates=body.skip_duplicates,
        dry_run=body.dry_run,
        check_coverage=body.check_coverage,
        use_llm_parser=body.use_llm_parser,
        auto_complete_solutions=body.auto_complete_solutions,
        source_priority=body.source_priority or "exercise",
        source_label=body.source_label,
    )
    label_registered = False
    if not body.dry_run and body.source_label:
        label_registered = register_course_source_label(course, body.source_label)
    if not body.dry_run and (result.created_count > 0 or label_registered):
        await db.commit()
    return _serialize_import_result(result)


@router.post(
    "/import-file",
    response_model=ImportProblemsResponse,
    summary="Import original practice problems from file",
    description="Upload .txt, .md, .json, .csv, .docx, or .pdf to parse and import original problems verbatim.",
)
async def import_problems_file(
    course_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
    content_node_id: uuid.UUID | None = Form(default=None),
    assignment_mode: Literal["auto", "fixed"] = Form(default="auto"),
    skip_duplicates: bool = Form(default=True),
    dry_run: bool = Form(default=False),
    check_coverage: bool = Form(default=True),
    use_llm_parser: bool = Form(default=True),
    auto_complete_solutions: bool = Form(default=True),
    source_priority: Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"] = Form(default="exercise"),
    source_label: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    data = await read_upload_bounded(file, max_bytes=MAX_IMPORT_FILE_BYTES)
    extracted = await extract_upload_payload(file.filename, data)
    result = await import_practice_problems(
        db,
        course_id=course_id,
        items=extracted.items,
        raw_text=extracted.raw_text,
        input_format=extracted.format_hint,
        content_node_id=content_node_id,
        assignment_mode=assignment_mode,
        skip_duplicates=skip_duplicates,
        dry_run=dry_run,
        check_coverage=check_coverage,
        use_llm_parser=use_llm_parser,
        auto_complete_solutions=auto_complete_solutions,
        source_priority=source_priority,
        source_label=source_label,
        filename=file.filename,
        image_payload=extracted.image_payload,
        pre_warnings=extracted.warnings,
    )
    label_registered = False
    if not dry_run and source_label:
        label_registered = register_course_source_label(course, source_label)
    if not dry_run and (result.created_count > 0 or label_registered):
        await db.commit()
    return _serialize_import_result(result)


@router.post(
    "/import-jobs",
    response_model=ImportJobStatusResponse,
    summary="Start async import preview job from text",
    description="Create a background parsing job for text/JSON/CSV import preview and return job_id immediately for resilient progress polling.",
)
async def start_import_job(
    body: ImportProblemsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, body.course_id, user_id=user.id)
    return await create_import_job(
        db,
        user_id=user.id,
        course_id=body.course_id,
        items=[item.model_dump() for item in body.items] if body.items is not None else None,
        raw_text=body.raw_text,
        input_format=body.format,
        content_node_id=body.content_node_id,
        assignment_mode=body.assignment_mode,
        skip_duplicates=body.skip_duplicates,
        check_coverage=body.check_coverage,
        use_llm_parser=body.use_llm_parser,
        auto_complete_solutions=body.auto_complete_solutions,
        source_priority=body.source_priority or "exercise",
        source_label=body.source_label,
    )


@router.post(
    "/import-jobs/file",
    response_model=ImportJobStatusResponse,
    summary="Start async import preview job from file",
    description="Upload .txt, .md, .json, .csv, .docx, or .pdf, extract text safely, and parse asynchronously in the background.",
)
async def start_import_file_job(
    course_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
    content_node_id: uuid.UUID | None = Form(default=None),
    assignment_mode: Literal["auto", "fixed"] = Form(default="auto"),
    skip_duplicates: bool = Form(default=True),
    check_coverage: bool = Form(default=True),
    use_llm_parser: bool = Form(default=True),
    auto_complete_solutions: bool = Form(default=True),
    source_priority: Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"] = Form(default="exercise"),
    source_label: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    data = await read_upload_bounded(file, max_bytes=MAX_IMPORT_FILE_BYTES)
    extracted = await extract_upload_payload(file.filename, data)
    return await create_import_job(
        db,
        user_id=user.id,
        course_id=course_id,
        items=extracted.items,
        raw_text=extracted.raw_text,
        input_format=extracted.format_hint,
        content_node_id=content_node_id,
        assignment_mode=assignment_mode,
        skip_duplicates=skip_duplicates,
        check_coverage=check_coverage,
        use_llm_parser=use_llm_parser,
        auto_complete_solutions=auto_complete_solutions,
        source_priority=source_priority,
        source_label=source_label,
        filename=file.filename,
        image_payload=extracted.image_payload,
        pre_warnings=extracted.warnings,
    )


@router.post(
    "/import-jobs/from-source",
    response_model=ImportJobStatusResponse,
    summary="Start async import preview job from an uploaded source",
    description="Create a background parsing preview job from a chunked-uploaded source (supports text PDF page range and scanned PDF VLM OCR).",
)
async def start_import_source_job(
    body: ImportSourceJobRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, body.course_id, user_id=user.id)
    return await create_source_import_job(
        db,
        user_id=user.id,
        course_id=body.course_id,
        source_id=body.source_id,
        content_node_id=body.content_node_id,
        assignment_mode=body.assignment_mode,
        skip_duplicates=body.skip_duplicates,
        check_coverage=body.check_coverage,
        use_llm_parser=body.use_llm_parser,
        auto_complete_solutions=body.auto_complete_solutions,
        source_priority=body.source_priority,
        source_label=body.source_label,
        page_start=body.page_start,
        page_end=body.page_end,
        max_pages=body.max_pages,
        use_vision_ocr=body.use_vision_ocr,
    )


@router.get(
    "/import-jobs/{job_id}",
    response_model=ImportJobStatusResponse,
    summary="Get async import preview job status",
    description="Return current chunk progress and preview result once completed.",
)
async def get_import_job_status(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await get_import_job(db, user_id=user.id, job_id=job_id)


@router.post(
    "/import-jobs/{job_id}/cancel",
    response_model=ImportJobStatusResponse,
    summary="Cancel an async import preview job",
    description="Request cancellation of an active background import parsing job.",
)
async def cancel_import_job_endpoint(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await cancel_import_job(db, user_id=user.id, job_id=job_id)


@router.post(
    "/{course_id}/check-note-coverage",
    response_model=CheckCoverageResponse,
    summary="Batch check note coverage for imported problems",
    description="Re-evaluate whether imported problems' knowledge points appear in current course notes.",
)
async def batch_check_note_coverage(
    course_id: uuid.UUID,
    body: CheckCoverageRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    req = body or CheckCoverageRequest()
    report = await check_course_note_coverage(
        db,
        course_id,
        problem_ids=req.problem_ids,
        only_imported=req.only_imported,
        include_out_of_scope=req.include_out_of_scope,
        use_llm=req.use_llm,
    )
    if report["checked"] > 0:
        await db.commit()
    return CheckCoverageResponse(
        checked=report["checked"],
        covered=report["covered"],
        uncovered=report["uncovered"],
        skipped_out_of_scope=report["skipped_out_of_scope"],
        knowledge_node_count=report["knowledge_node_count"],
        items=[CheckCoverageItemResponse(**item) for item in report["items"]],
    )


@router.post(
    "/{course_id}/reconcile-chapters",
    response_model=ReconcileChaptersResponse,
    summary="Reconcile chapter assignments for problems and flashcards",
    description="Assign unassigned or orphaned problems and flashcards to matching course chapters without altering unaffected valid assignments.",
)
async def reconcile_chapters(
    course_id: uuid.UUID,
    body: ReconcileChaptersRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    req = body or ReconcileChaptersRequest()
    report = await reconcile_course_chapters(
        db,
        course_id,
        user_id=user.id,
        mode=req.mode,
        use_llm=req.use_llm,
        problem_ids=req.problem_ids,
        override_manual=req.override_manual,
    )
    await db.commit()
    return ReconcileChaptersResponse(**report)


@router.post(
    "/{course_id}/batch-complete-solutions",
    response_model=BatchCompleteSolutionsResponse,
    summary="Batch complete missing answers and explanations",
    description="Complete missing reference answers and explanations for existing problems in batches to avoid per-problem LLM calls.",
)
async def batch_complete_course_solutions(
    course_id: uuid.UUID,
    body: BatchCompleteSolutionsRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    req = body or BatchCompleteSolutionsRequest()
    outcome = await complete_course_missing_solutions(
        db,
        course_id,
        problem_ids=req.problem_ids,
        only_imported=req.only_imported,
        max_problems=req.max_problems,
        owner_user_id=course.user_id,
    )
    if outcome.updated_problems > 0:
        await db.commit()
    return BatchCompleteSolutionsResponse(
        missing_found=outcome.missing_found,
        checked=outcome.checked,
        updated_problems=outcome.updated_problems,
        filled_answers=outcome.filled_answers,
        filled_explanations=outcome.filled_explanations,
        skipped_complete=outcome.skipped_complete,
        failed=outcome.failed,
        remaining_missing=outcome.remaining_missing,
        llm_calls=outcome.llm_calls,
        warnings=outcome.warnings,
    )


@router.post(
    "/{course_id}/audit-solutions",
    response_model=AuditSolutionsResponse,
    summary="Audit selected problems' answers and explanations with AI",
    description="Independently solve and audit selected editable course problems without mutating the database.",
)
async def audit_course_solutions(
    course_id: uuid.UUID,
    body: AuditSolutionsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await audit_course_problems(db, course_id, user, body.problem_ids)


@router.post(
    "/{course_id}/apply-solution-fixes",
    response_model=ApplySolutionFixesResponse,
    summary="Apply confirmed AI solution fixes for selected course problems",
    description="Validate and persist user-confirmed answer/explanation fixes in place without altering problem IDs.",
)
async def apply_course_solutions_fixes(
    course_id: uuid.UUID,
    body: ApplySolutionFixesRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await apply_course_solution_fixes(db, course_id, user, body.fixes)
    if result.updated_count > 0:
        await db.commit()
    return result
