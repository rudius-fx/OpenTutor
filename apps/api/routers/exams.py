"""D20 / v0.17.0 模拟考试、试卷模板与试卷库路由（挂载于 /api/exams）。

注意：所有静态前缀路径（``/templates/*``、``/papers/*``、``/rounds/*``）必须注册在
动态路径 ``/{course_id}/*`` 之前，避免 FastAPI 路由表被 ``course_id`` 提前匹配。
"""

from __future__ import annotations

import json
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.exceptions import ValidationError
from models.user import User
from schemas.exam import (
    ExamAbandonResponse,
    ExamFilterRequest,
    ExamHistoryItem,
    ExamPreviewResponse,
    ExamReportResponse,
    ExamRoundActiveResponse,
    ExamStartRequest,
    ExamSubmitRequest,
    GuestExamGradeRequest,
)
from schemas.exam_paper import (
    ExamPaperCreateRequest,
    ExamPaperDetailResponse,
    ExamPaperExportResponse,
    ExamPaperGenerateRequest,
    ExamPaperGenerateResponse,
    ExamPaperImportRequest,
    ExamPaperSummaryResponse,
    ExamPaperUpdateRequest,
    ExamScoreOverrideRequest,
    ExamStartFromPaperRequest,
    ExamTemplateCreateRequest,
    ExamTemplateResponse,
    ExamTemplateUpdateRequest,
    PublishDraftPaperToSetRequest,
    PublishPaperToSetRequest,
    PublishPaperToSetResponse,
    WorkbenchAutofillRequest,
    WorkbenchAutofillResponse,
)
from services.auth.dependency import get_current_user
from services.auth.guest import is_guest_user
from schemas.problem_set import PaperShieldPreferenceRequest, PaperShieldStateResponse
from services.practice.exam_shield import (
    SHIELD_TARGET_COURSE_PAPER,
    compute_paper_shield_states,
    set_paper_shield_preference,
)
from services.problem_sets.exam import start_course_mounted_paper_exam
from services.course_access import get_course_for_read_or_404, get_course_or_404
from services.practice.exam_papers import (
    autofill_exam_paper_workbench,
    create_manual_exam_paper,
    delete_exam_paper,
    export_exam_paper_markdown,
    fill_exam_paper_gaps,
    generate_papers_from_template,
    get_exam_paper_asset_or_404,
    get_exam_paper_for_read_or_404,
    import_exam_paper,
    list_exam_papers,
    publish_exam_paper_to_problem_set,
    serialize_exam_paper_detail,
    update_exam_paper,
)
from services.practice.exam_service import (
    abandon_exam_round,
    get_active_exam_round,
    get_exam_report,
    grade_guest_exam_from_paper,
    list_exam_history,
    override_exam_round_scores,
    preview_exam_pool,
    start_exam_from_paper,
    start_exam_round,
    submit_exam_round,
)
from services.practice.exam_templates import (
    create_exam_template,
    delete_exam_template,
    list_exam_templates,
    update_exam_template,
)
from services.practice.importer import MAX_IMPORT_FILE_BYTES, extract_text_from_upload_bytes
from services.upload_utils import read_upload_bounded

router = APIRouter()


# ── 1. 静态前缀：/templates/* ──


@router.patch(
    "/templates/{template_id}",
    response_model=ExamTemplateResponse,
    summary="Update an exam template",
)
async def patch_exam_template(
    template_id: uuid.UUID,
    body: ExamTemplateUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await update_exam_template(
        db,
        user_id=user.id,
        template_id=template_id,
        fields_set=body.model_fields_set,
        title=body.title,
        description=body.description,
        duration_minutes=body.duration_minutes,
        sections=body.sections,
    )
    await db.commit()
    return ExamTemplateResponse(**res)


@router.delete(
    "/templates/{template_id}",
    summary="Archive an exam template",
)
async def remove_exam_template(
    template_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await delete_exam_template(db, user_id=user.id, template_id=template_id)
    await db.commit()
    return res


# ── 2. 静态前缀：/papers/* ──


@router.get(
    "/papers/{paper_id}",
    response_model=ExamPaperDetailResponse,
    summary="Get exam paper detail",
)
async def fetch_exam_paper(
    paper_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    asset, _ = await get_exam_paper_for_read_or_404(db, paper_id=paper_id, user=user)
    detail = await serialize_exam_paper_detail(db, asset)
    return ExamPaperDetailResponse(**detail)


@router.patch(
    "/papers/{paper_id}",
    response_model=ExamPaperDetailResponse,
    summary="Update an exam paper (title, sections, points, problems)",
)
async def patch_exam_paper(
    paper_id: uuid.UUID,
    body: ExamPaperUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    asset = await get_exam_paper_asset_or_404(db, user_id=user.id, paper_id=paper_id)
    course = await get_course_or_404(db, asset.course_id, user_id=user.id)
    detail = await update_exam_paper(
        db,
        user_id=user.id,
        paper_id=paper_id,
        course=course,
        fields_set=body.model_fields_set,
        title=body.title,
        duration_minutes=body.duration_minutes,
        source_label=body.source_label,
        sections=body.sections,
        paper_kind=body.paper_kind,
        exam_shield=body.exam_shield,
    )
    await db.commit()
    return ExamPaperDetailResponse(**detail)


@router.delete(
    "/papers/{paper_id}",
    summary="Archive an exam paper (keeps question bank problems)",
)
async def remove_exam_paper(
    paper_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await delete_exam_paper(db, user_id=user.id, paper_id=paper_id)
    await db.commit()
    return res


@router.post(
    "/papers/{paper_id}/fill-gaps",
    response_model=ExamPaperDetailResponse,
    summary="Fill missing section gaps in an exam paper via AI",
)
async def fill_paper_gaps(
    paper_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    asset = await get_exam_paper_asset_or_404(db, user_id=user.id, paper_id=paper_id)
    course = await get_course_or_404(db, asset.course_id, user_id=user.id)
    detail = await fill_exam_paper_gaps(db, user_id=user.id, course=course, paper_id=paper_id)
    await db.commit()
    return ExamPaperDetailResponse(**detail)


@router.post(
    "/papers/{paper_id}/start",
    response_model=ExamRoundActiveResponse,
    summary="Start a mock exam session from a saved paper",
)
async def start_from_paper(
    paper_id: uuid.UUID,
    body: ExamStartFromPaperRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    req = body or ExamStartFromPaperRequest()
    guest = is_guest_user(user)
    paper, _ = await get_exam_paper_for_read_or_404(db, paper_id=paper_id, user=user)
    detail = await start_exam_from_paper(
        db,
        user_id=user.id,
        paper_id=paper_id,
        replace_active_exam=req.replace_active_exam,
        duration_minutes=req.duration_minutes,
        paper=paper,
        is_guest=guest,
    )
    if not guest:
        await db.commit()
    return ExamRoundActiveResponse(**detail)


@router.post(
    "/papers/{paper_id}/grade-guest",
    response_model=ExamReportResponse,
    summary="Statelessly grade a guest mock exam without writing to the database",
)
async def grade_guest_paper(
    paper_id: uuid.UUID,
    body: GuestExamGradeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    paper, _ = await get_exam_paper_for_read_or_404(db, paper_id=paper_id, user=user)
    report = await grade_guest_exam_from_paper(
        db,
        paper=paper,
        answers=[item.model_dump() for item in body.answers],
        round_id=body.round_id,
        started_at=body.started_at,
        duration_minutes=body.duration_minutes,
    )
    return ExamReportResponse(**report)


@router.get(
    "/papers/{paper_id}/export",
    response_model=ExamPaperExportResponse,
    summary="Export an exam paper as Markdown",
)
async def export_paper_markdown(
    paper_id: uuid.UUID,
    include_answers: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    paper, _ = await get_exam_paper_for_read_or_404(db, paper_id=paper_id, user=user)
    out = await export_exam_paper_markdown(
        db,
        user_id=user.id,
        paper_id=paper_id,
        include_answers=include_answers,
        paper=paper,
        is_guest=is_guest_user(user),
    )
    return ExamPaperExportResponse(**out)


@router.put(
    "/papers/{paper_id}/shield-preference",
    response_model=PaperShieldStateResponse,
    summary="Set or clear personal exam-shield override for a course exam paper",
)
async def put_course_paper_shield_preference(
    paper_id: uuid.UUID,
    body: PaperShieldPreferenceRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from libs.exceptions import NotFoundError, PermissionDeniedError

    if is_guest_user(user):
        raise PermissionDeniedError("Guest shield preferences are stored locally in the browser.")
    paper, course = await get_exam_paper_for_read_or_404(db, paper_id=paper_id, user=user)
    await set_paper_shield_preference(
        db,
        user_id=user.id,
        target_type=SHIELD_TARGET_COURSE_PAPER,
        target_id=paper.id,
        shield_override=body.shield_override,
    )
    await db.commit()
    states = await compute_paper_shield_states(db, user_id=user.id, course_ids=[course.id])
    state = states.get(paper.id)
    if state is None:
        raise NotFoundError("Exam paper not found")
    return PaperShieldStateResponse(**state)


@router.post(
    "/papers/{paper_id}/publish-to-set",
    response_model=PublishPaperToSetResponse,
    summary="Publish a saved course exam paper to a past_papers problem set",
)
async def publish_saved_paper_to_set(
    paper_id: uuid.UUID,
    body: PublishPaperToSetRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    asset = await get_exam_paper_asset_or_404(db, user_id=user.id, paper_id=paper_id)
    if asset.course_id is None:
        raise ValidationError("Exam paper is not bound to a course.")
    course = await get_course_or_404(db, asset.course_id, user_id=user.id)
    content = asset.content if isinstance(asset.content, dict) else {}
    meta = asset.metadata_ if isinstance(asset.metadata_, dict) else {}
    raw_sections = content.get("sections") if isinstance(content.get("sections"), list) else []

    out = await publish_exam_paper_to_problem_set(
        db,
        user=user,
        course=course,
        title=(body.paper_title or asset.title),
        sections=raw_sections,
        duration_minutes=(
            body.duration_minutes
            if body.duration_minutes is not None
            else content.get("duration_minutes")
        ),
        source_label=(
            body.source_label
            if body.source_label is not None
            else meta.get("source_label")
        ),
        target_problem_set_id=body.target_problem_set_id,
        new_set_title=body.new_set_title,
        new_set_description=body.new_set_description,
        new_set_visibility=body.new_set_visibility,
        mount_to_course=body.mount_to_course,
        year=body.year,
    )
    await db.commit()
    return PublishPaperToSetResponse(**out)


# ── 3. 静态前缀：/rounds/* ──


@router.get(
    "/rounds/{round_id}",
    response_model=ExamReportResponse,
    summary="Get completed exam report",
    description="Return score breakdown and per-question review for a submitted or abandoned exam round.",
)
async def fetch_exam_report(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    report = await get_exam_report(db, user_id=user.id, round_id=round_id, user=user)
    return ExamReportResponse(**report)


@router.post(
    "/rounds/{round_id}/submit",
    response_model=ExamReportResponse,
    summary="Submit an entire mock exam",
    description="Grade all answers, persist results/wrong-answers/FSRS/concept mastery atomically, and return the exam report.",
)
async def submit_exam(
    round_id: uuid.UUID,
    body: ExamSubmitRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    report = await submit_exam_round(
        db,
        user_id=user.id,
        round_id=round_id,
        answers=[item.model_dump() for item in body.answers],
        is_guest=is_guest_user(user),
        user=user,
    )
    await db.commit()
    return ExamReportResponse(**report)


@router.patch(
    "/rounds/{round_id}/scores",
    response_model=ExamReportResponse,
    summary="Manually adjust per-question earned points for a completed exam",
)
async def patch_exam_round_scores(
    round_id: uuid.UUID,
    body: ExamScoreOverrideRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    report = await override_exam_round_scores(
        db,
        user_id=user.id,
        round_id=round_id,
        overrides=[item.model_dump() for item in body.overrides],
        user=user,
    )
    await db.commit()
    return ExamReportResponse(**report)


@router.post(
    "/rounds/{round_id}/abandon",
    response_model=ExamAbandonResponse,
    summary="Abandon an in-progress mock exam",
)
async def abandon_exam(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await abandon_exam_round(db, user_id=user.id, round_id=round_id, user=user)
    await db.commit()
    return ExamAbandonResponse(**res)


# ── 4. 课程级动态路由：/{course_id}/* ──


@router.get(
    "/{course_id}/templates",
    response_model=list[ExamTemplateResponse],
    summary="List exam templates for a course",
)
async def fetch_exam_templates(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)
    items = await list_exam_templates(db, user_id=course.user_id, course_id=course_id)
    return [ExamTemplateResponse(**it) for it in items]


@router.post(
    "/{course_id}/templates",
    response_model=ExamTemplateResponse,
    summary="Create an exam template for a course",
)
async def create_course_exam_template(
    course_id: uuid.UUID,
    body: ExamTemplateCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    res = await create_exam_template(
        db,
        user_id=user.id,
        course_id=course_id,
        title=body.title,
        description=body.description,
        duration_minutes=body.duration_minutes,
        sections=body.sections,
    )
    await db.commit()
    return ExamTemplateResponse(**res)


@router.get(
    "/{course_id}/papers",
    response_model=list[ExamPaperSummaryResponse],
    summary="List saved exam papers for a course",
)
async def fetch_exam_papers(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)
    items = await list_exam_papers(db, user_id=course.user_id, course_id=course_id, viewer_user=user)
    return [ExamPaperSummaryResponse(**it) for it in items]


@router.post(
    "/{course_id}/papers",
    response_model=ExamPaperDetailResponse,
    summary="Create an exam paper manually from question bank problems",
)
async def create_course_manual_paper(
    course_id: uuid.UUID,
    body: ExamPaperCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    detail = await create_manual_exam_paper(
        db,
        user_id=user.id,
        course=course,
        title=body.title,
        duration_minutes=body.duration_minutes,
        source_label=body.source_label,
        source_priority=body.source_priority,
        sections=body.sections,
        paper_kind=body.paper_kind,
        exam_shield=body.exam_shield,
    )
    await db.commit()
    return ExamPaperDetailResponse(**detail)


@router.post(
    "/{course_id}/papers/workbench-autofill",
    response_model=WorkbenchAutofillResponse,
    summary="Auto-pick candidate problems from course visible pool for workbench gaps (read-only)",
)
async def workbench_autofill_course_paper(
    course_id: uuid.UUID,
    body: WorkbenchAutofillRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    out = await autofill_exam_paper_workbench(
        db,
        user_id=user.id,
        course=course,
        sections=[s.model_dump() for s in body.sections],
        template_id=body.template_id,
        problem_set_id=body.problem_set_id,
        content_node_ids=body.content_node_ids,
        unanswered_only=body.unanswered_only,
    )
    return WorkbenchAutofillResponse(**out)


@router.post(
    "/{course_id}/papers/publish-to-set",
    response_model=PublishPaperToSetResponse,
    summary="Publish an unsaved workbench draft directly to a past_papers problem set",
)
async def publish_draft_paper_to_set(
    course_id: uuid.UUID,
    body: PublishDraftPaperToSetRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    out = await publish_exam_paper_to_problem_set(
        db,
        user=user,
        course=course,
        title=(body.paper_title or body.title),
        sections=[s.model_dump() for s in body.sections],
        duration_minutes=body.duration_minutes,
        source_label=body.source_label,
        target_problem_set_id=body.target_problem_set_id,
        new_set_title=body.new_set_title,
        new_set_description=body.new_set_description,
        new_set_visibility=body.new_set_visibility,
        mount_to_course=body.mount_to_course,
        year=body.year,
    )
    await db.commit()
    return PublishPaperToSetResponse(**out)


@router.post(
    "/{course_id}/papers/generate",
    response_model=ExamPaperGenerateResponse,
    summary="Batch generate 1-10 parallel exam papers from a template",
)
async def generate_course_papers(
    course_id: uuid.UUID,
    body: ExamPaperGenerateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    out = await generate_papers_from_template(
        db,
        user_id=user.id,
        course=course,
        template_id=body.template_id,
        count=body.count,
        title_prefix=body.title_prefix,
        shortage_strategy=body.shortage_strategy,
        unanswered_only=body.unanswered_only,
    )
    await db.commit()
    return ExamPaperGenerateResponse(**out)


@router.post(
    "/{course_id}/papers/import",
    response_model=ExamPaperDetailResponse,
    summary="Import a complete exam paper from text/JSON/CSV/Markdown",
)
async def import_course_exam_paper(
    course_id: uuid.UUID,
    body: ExamPaperImportRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    detail = await import_exam_paper(
        db,
        user_id=user.id,
        course=course,
        title=body.title,
        raw_text=body.raw_text,
        input_format=body.input_format,
        duration_minutes=body.duration_minutes,
        source_priority=body.source_priority,
        source_label=body.source_label,
        section_points_by_type=body.section_points_by_type,
        use_llm_parser=body.use_llm_parser,
        auto_complete_solutions=body.auto_complete_solutions,
        paper_kind=body.paper_kind,
        exam_shield=body.exam_shield,
    )
    await db.commit()
    return ExamPaperDetailResponse(**detail)


@router.post(
    "/{course_id}/papers/import-file",
    response_model=ExamPaperDetailResponse,
    summary="Import a complete exam paper from an uploaded file (PDF/DOCX/MD/JSON/CSV/TXT)",
)
async def import_course_exam_paper_file(
    course_id: uuid.UUID,
    file: UploadFile = File(...),
    title: str = Form(...),
    duration_minutes: int | None = Form(default=120),
    source_priority: Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"] = Form(default="past_exam"),
    source_label: str | None = Form(default=None),
    section_points_json: str | None = Form(default=None),
    use_llm_parser: bool = Form(default=True),
    auto_complete_solutions: bool = Form(default=True),
    paper_kind: Literal["past_exam", "mock", "practice"] | None = Form(default=None),
    exam_shield: bool | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    data = await read_upload_bounded(file, max_bytes=MAX_IMPORT_FILE_BYTES)
    raw_text, format_hint = await extract_text_from_upload_bytes(file.filename, data)
    section_points: dict[str, float] | None = None
    if section_points_json:
        try:
            loaded = json.loads(section_points_json)
            if isinstance(loaded, dict):
                section_points = {str(k): float(v) for k, v in loaded.items()}
        except (ValueError, TypeError) as exc:
            raise ValidationError("Invalid section_points_json payload.") from exc

    detail = await import_exam_paper(
        db,
        user_id=user.id,
        course=course,
        title=title,
        raw_text=raw_text,
        input_format=format_hint,
        duration_minutes=duration_minutes,
        source_priority=source_priority,
        source_label=source_label,
        section_points_by_type=section_points,
        use_llm_parser=use_llm_parser,
        auto_complete_solutions=auto_complete_solutions,
        filename=file.filename,
        paper_kind=paper_kind,
        exam_shield=exam_shield,
    )
    await db.commit()
    return ExamPaperDetailResponse(**detail)


@router.post(
    "/{course_id}/mounted-papers/{problem_set_id}/{section_id}/start",
    response_model=ExamRoundActiveResponse,
    summary="Start an in-course mock exam from a mounted problem set's fixed paper",
)
async def start_mounted_paper_exam(
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    body: ExamStartFromPaperRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    req = body or ExamStartFromPaperRequest()
    detail = await start_course_mounted_paper_exam(
        db,
        course_id=course_id,
        problem_set_id=problem_set_id,
        section_id=section_id,
        user=user,
        replace_active_exam=req.replace_active_exam,
        duration_minutes=req.duration_minutes,
    )
    await db.commit()
    return ExamRoundActiveResponse(**detail)


@router.post(
    "/{course_id}/preview",
    response_model=ExamPreviewResponse,
    summary="Preview eligible problems for a free-form mock exam",
)
async def preview_exam(
    course_id: uuid.UUID,
    body: ExamFilterRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    req = body or ExamFilterRequest()
    res = await preview_exam_pool(
        db,
        user_id=user.id,
        course_id=course_id,
        content_node_ids=req.content_node_ids,
        concept_ids=req.concept_ids,
        question_types=req.question_types,
        difficulty_layers=req.difficulty_layers,
        source_priorities=req.source_priorities,
        source_labels=req.source_labels,
        unanswered_only=req.unanswered_only,
    )
    return ExamPreviewResponse(**res)


@router.post(
    "/{course_id}/start",
    response_model=ExamRoundActiveResponse,
    summary="Start a free-form mock exam round",
)
async def start_exam(
    course_id: uuid.UUID,
    body: ExamStartRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    req = body or ExamStartRequest()
    detail = await start_exam_round(
        db,
        user_id=user.id,
        course_id=course_id,
        content_node_ids=req.content_node_ids,
        concept_ids=req.concept_ids,
        question_types=req.question_types,
        difficulty_layers=req.difficulty_layers,
        source_priorities=req.source_priorities,
        source_labels=req.source_labels,
        unanswered_only=req.unanswered_only,
        total_count=req.total_count,
        difficulty_quotas=req.difficulty_quotas,
        duration_minutes=req.duration_minutes,
        replace_active_exam=req.replace_active_exam,
    )
    await db.commit()
    return ExamRoundActiveResponse(**detail)


@router.get(
    "/{course_id}/active",
    response_model=ExamRoundActiveResponse | None,
    summary="Get current in-progress mock exam",
)
async def fetch_active_exam(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    if is_guest_user(user):
        return None
    detail, mutated = await get_active_exam_round(db, user_id=user.id, course_id=course_id)
    if mutated:
        await db.commit()
    return ExamRoundActiveResponse(**detail) if detail is not None else None


@router.get(
    "/{course_id}/history",
    response_model=list[ExamHistoryItem],
    summary="List past mock exam rounds for a course",
)
async def fetch_exam_history(
    course_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    if is_guest_user(user):
        return []
    items = await list_exam_history(db, user_id=user.id, course_id=course_id, limit=limit)
    return [ExamHistoryItem(**item) for item in items]
