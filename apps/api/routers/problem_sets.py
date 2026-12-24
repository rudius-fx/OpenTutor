"""独立题目集（ProblemSet）工坊 API 路由（/api/problem-sets）。"""

from __future__ import annotations

import json
import math
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.exceptions import ValidationError
from models.user import User
from schemas.exam import (
    ExamAbandonResponse,
    ExamHistoryItem,
    ExamReportResponse,
    ExamRoundActiveResponse,
    ExamSubmitRequest,
    GuestExamGradeRequest,
)
from schemas.exam_paper import ExamScoreOverrideRequest
from schemas.quiz import BatchCompleteSolutionsRequest, BatchCompleteSolutionsResponse
from services.practice.answer_audit_service import (
    ApplySolutionFixesRequest,
    ApplySolutionFixesResponse,
    AuditSolutionsRequest,
    AuditSolutionsResponse,
    apply_problem_set_solution_fixes,
    audit_problem_set_problems,
)
from schemas.problem_set import (
    PaperShieldPreferenceRequest,
    PaperShieldStateResponse,
    ProblemTransferRequest,
    ProblemTransferResponse,
    PullUpstreamRequest,
    SectionBatchActionRequest,
    SectionBatchActionResponse,
    SectionDeletePreviewResponse,
    SectionReorderRequest,
    SetProblemBatchIdsRequest,
    SetProblemBatchResult,
    SetProblemBatchUpdateRequest,
    ProblemSetCreateRequest,
    ProblemSetDetailResponse,
    ProblemSetExamStartRequest,
    ProblemSetForkRequest,
    ProblemSetListResponse,
    ProblemSetPaperDetailResponse,
    ProblemSetPaperExportResponse,
    ProblemSetPaperImportRequest,
    ProblemSetPaperImportResponse,
    ProblemSetPracticeRequest,
    ProblemSetPreferenceRequest,
    ProblemSetPreferenceResponse,
    ProblemSetProblemCreateRequest,
    ProblemSetProblemUpdateRequest,
    ProblemSetReconcileChaptersRequest,
    ProblemSetReconcileChaptersResponse,
    ProblemSetSectionCreateRequest,
    ProblemSetSectionResponse,
    ProblemSetSectionUpdateRequest,
    ProblemSetUpdateRequest,
)
from services.auth.dependency import get_current_user
from services.practice.exam_service import (
    abandon_exam_round,
    get_exam_report,
    override_exam_round_scores,
    submit_exam_round,
)
from services.practice.importer import (
    MAX_IMPORT_FILE_BYTES,
    extract_text_from_upload_bytes,
)
from services.problem_sets.exam import (
    get_active_set_exam,
    grade_guest_set_paper_exam,
    list_set_exam_history,
    start_set_paper_exam,
)
from services.problem_sets.practice import (
    build_set_practice_set,
    list_set_wrong_answers,
)
from services.problem_sets.service import (
    batch_delete_set_problems,
    batch_manage_chapter_sections,
    batch_update_set_problems,
    create_problem_set,
    create_section,
    create_set_problem,
    delete_problem_set,
    delete_section,
    delete_set_problem,
    export_problem_set_paper_markdown,
    get_problem_set_detail,
    get_problem_set_paper_detail,
    get_section_delete_preview,
    import_problem_set_paper,
    list_problem_sets,
    list_set_problems,
    reorder_sections,
    update_problem_set,
    update_section,
    update_set_problem,
    update_user_set_preference,
)
from services.upload_utils import read_upload_bounded

router = APIRouter()


@router.get("", response_model=ProblemSetListResponse)
@router.get("/", response_model=ProblemSetListResponse, include_in_schema=False)
async def get_problem_sets(
    scope: Literal["discover", "mine"] = Query(default="discover"),
    mode: str | None = Query(default=None),
    visibility: str | None = Query(default=None),
    featured: bool = Query(default=False),
    q: str | None = Query(default=None, max_length=200),
    sort_by: Literal["updated", "popular", "problems"] = Query(default="updated"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    include_empty_course_defaults: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await list_problem_sets(
        db,
        user=user,
        scope=scope,
        mode=mode,
        visibility=visibility,
        featured_only=featured,
        q=q,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
        include_empty_course_defaults=include_empty_course_defaults,
    )


@router.post("/problems/transfer", response_model=ProblemTransferResponse)
async def post_transfer_problems(
    body: ProblemTransferRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """R8：跨题目集复制 / 安全移动题目（移动仅限本人私有源题集）。"""
    from services.problem_sets.transfer import transfer_problems

    out = await transfer_problems(
        db,
        user=user,
        mode=body.mode,
        problem_ids=body.problem_ids,
        target_problem_set_id=body.target_problem_set_id,
        new_set_title=body.new_set_title,
        target_section_id=body.target_section_id,
        source_course_id=body.source_course_id,
        mount_target_to_course=body.mount_target_to_course,
        confirm_detach_papers=body.confirm_detach_papers,
    )
    await db.commit()
    return ProblemTransferResponse(**out)


@router.post("", response_model=ProblemSetDetailResponse)
async def post_problem_set(
    body: ProblemSetCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await create_problem_set(
        db,
        user=user,
        title=body.title,
        description=body.description,
        organization_mode=body.organization_mode,
        visibility=body.visibility,
        tags=body.tags,
    )
    await db.commit()
    return data


@router.get("/{set_id}", response_model=ProblemSetDetailResponse)
async def get_problem_set(
    set_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await get_problem_set_detail(db, problem_set_id=set_id, user=user)


@router.patch("/{set_id}", response_model=ProblemSetDetailResponse)
async def patch_problem_set(
    set_id: uuid.UUID,
    body: ProblemSetUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await update_problem_set(
        db,
        problem_set_id=set_id,
        user=user,
        title=body.title,
        description=body.description,
        organization_mode=body.organization_mode,
        visibility=body.visibility,
        is_featured=body.is_featured,
        tags=body.tags,
        fields_set=set(body.model_fields_set),
    )
    await db.commit()
    return data


@router.delete("/{set_id}")
async def remove_problem_set(
    set_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await delete_problem_set(db, problem_set_id=set_id, user=user)
    await db.commit()
    return {"status": "archived", "id": str(set_id)}


@router.post("/{set_id}/fork")
async def post_fork_problem_set(
    set_id: uuid.UUID,
    body: ProblemSetForkRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    from services.problem_sets.mounting import fork_problem_set

    payload = body or ProblemSetForkRequest()
    result = await fork_problem_set(
        db,
        source_problem_set_id=set_id,
        user=user,
        title=payload.title,
        mount_course_id=payload.mount_course_id,
        replace_mount=payload.replace_mount,
        focus_problem_id=payload.focus_problem_id,
    )
    await db.commit()
    return result


@router.post(
    "/{set_id}/reconcile-chapters",
    response_model=ProblemSetReconcileChaptersResponse,
)
async def post_reconcile_set_chapters(
    set_id: uuid.UUID,
    body: ProblemSetReconcileChaptersRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """根据题目集题目自动生成/补充章节目录并批量归属章节。"""
    from services.problem_sets.chapters_ai import reconcile_problem_set_chapters

    req = body or ProblemSetReconcileChaptersRequest()
    result = await reconcile_problem_set_chapters(
        db,
        problem_set_id=set_id,
        user=user,
        allow_create_sections=req.allow_create_sections,
        mode=req.mode,
        problem_ids=req.problem_ids,
        use_llm=req.use_llm,
    )
    await db.commit()
    return ProblemSetReconcileChaptersResponse(**result)


@router.post("/{set_id}/sections", response_model=ProblemSetSectionResponse)
async def post_section(
    set_id: uuid.UUID,
    body: ProblemSetSectionCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await create_section(
        db,
        problem_set_id=set_id,
        user=user,
        title=body.title,
        section_type=body.section_type,
        parent_id=body.parent_id,
        description=body.description,
        order_index=body.order_index,
        paper_config=body.paper_config.model_dump() if body.paper_config else None,
    )
    await db.commit()
    return data


@router.get("/{set_id}/upstream-diff")
async def get_problem_set_upstream_diff(
    set_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """R9：对比 Fork 题目集与上游源题集的新增内容与安全勘误差异。"""
    from services.problem_sets.upstream import get_upstream_diff

    return await get_upstream_diff(db, problem_set_id=set_id, user=user)


@router.post("/{set_id}/pull-upstream")
async def post_problem_set_pull_upstream(
    set_id: uuid.UUID,
    body: PullUpstreamRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """R9：一键拉取上游新增章节/套卷/题目，并对本地未改题安全应用上游勘误。"""
    from services.problem_sets.upstream import pull_upstream_updates

    req = body or PullUpstreamRequest()
    return await pull_upstream_updates(
        db,
        problem_set_id=set_id,
        user=user,
        pull_new_sections=req.pull_new_sections,
        pull_new_problems=req.pull_new_problems,
        apply_safe_errata=req.apply_safe_errata,
    )


@router.put("/{set_id}/sections/reorder", response_model=list[ProblemSetSectionResponse])
async def put_reorder_sections(
    set_id: uuid.UUID,
    body: SectionReorderRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """M3：批量重排题目集章节树顺序与父子关系（含全图环路检测）。"""
    data = await reorder_sections(
        db,
        problem_set_id=set_id,
        user=user,
        items=[it.model_dump() for it in body.items],
    )
    await db.commit()
    return data


@router.post("/{set_id}/sections/batch", response_model=SectionBatchActionResponse)
async def post_batch_sections(
    set_id: uuid.UUID,
    body: SectionBatchActionRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """题目集章节批量管理：批量删除（delete）、批量调层级（reparent）、合并章节（merge）。"""
    data = await batch_manage_chapter_sections(
        db,
        problem_set_id=set_id,
        user=user,
        action=body.action,
        section_ids=body.section_ids,
        target_parent_id=body.target_parent_id,
        target_section_id=body.target_section_id,
    )
    await db.commit()
    return SectionBatchActionResponse(**data)


@router.patch("/{set_id}/sections/{section_id}", response_model=ProblemSetSectionResponse)
async def patch_section(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    body: ProblemSetSectionUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await update_section(
        db,
        problem_set_id=set_id,
        section_id=section_id,
        user=user,
        title=body.title,
        parent_id=body.parent_id,
        clear_parent=body.clear_parent,
        description=body.description,
        order_index=body.order_index,
        paper_config=body.paper_config.model_dump() if body.paper_config else None,
        fields_set=set(body.model_fields_set),
    )
    await db.commit()
    return data


@router.get(
    "/{set_id}/sections/{section_id}/delete-preview",
    response_model=SectionDeletePreviewResponse,
)
async def get_section_delete_preview_route(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await get_section_delete_preview(
        db, problem_set_id=set_id, section_id=section_id, user=user
    )
    return SectionDeletePreviewResponse(**data)


@router.put(
    "/{set_id}/sections/{section_id}/shield-preference",
    response_model=PaperShieldStateResponse,
)
async def put_section_shield_preference(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    body: PaperShieldPreferenceRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """R5：设置/清除个人对固定套卷的模考保护覆盖（访客存本地）。"""
    from libs.exceptions import NotFoundError, PermissionDeniedError
    from services.auth.guest import is_guest_user
    from services.practice.exam_shield import (
        SHIELD_TARGET_SECTION,
        compute_paper_shield_states,
        set_paper_shield_preference,
    )
    from services.problem_sets.access import get_problem_set_for_read_or_404
    from services.problem_sets.exam import get_paper_section_or_404

    if is_guest_user(user):
        raise PermissionDeniedError("Guest shield preferences are stored locally in the browser.")
    ps = await get_problem_set_for_read_or_404(db, set_id, user)
    sec = await get_paper_section_or_404(db, problem_set_id=ps.id, section_id=section_id)
    await set_paper_shield_preference(
        db,
        user_id=user.id,
        target_type=SHIELD_TARGET_SECTION,
        target_id=sec.id,
        shield_override=body.shield_override,
    )
    await db.commit()
    states = await compute_paper_shield_states(db, user_id=user.id, problem_set_ids=[ps.id])
    state = states.get(sec.id)
    if state is None:
        raise NotFoundError("ProblemSetSection", section_id)
    return PaperShieldStateResponse(**state)


@router.delete("/{set_id}/sections/{section_id}")
async def remove_section(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    archive_exclusive_problems: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    archived = await delete_section(
        db,
        problem_set_id=set_id,
        section_id=section_id,
        user=user,
        archive_exclusive_problems=archive_exclusive_problems,
    )
    await db.commit()
    return {"status": "deleted", "id": str(section_id), "archived_problem_count": archived}


@router.get(
    "/{set_id}/sections/{section_id}/paper",
    response_model=ProblemSetPaperDetailResponse,
    summary="Get past_papers section structure and problem previews (D23 answer-free)",
)
async def get_set_paper_detail(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await get_problem_set_paper_detail(
        db, problem_set_id=set_id, section_id=section_id, user=user
    )
    return ProblemSetPaperDetailResponse(**data)


@router.get(
    "/{set_id}/sections/{section_id}/export",
    response_model=ProblemSetPaperExportResponse,
    summary="Export a problem set paper section as Markdown",
)
async def export_set_paper_markdown(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    include_answers: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    out = await export_problem_set_paper_markdown(
        db,
        problem_set_id=set_id,
        section_id=section_id,
        user=user,
        include_answers=include_answers,
    )
    return ProblemSetPaperExportResponse(**out)


@router.post(
    "/{set_id}/papers/import",
    response_model=ProblemSetPaperImportResponse,
    summary="Import a complete exam paper into a past_papers problem set from text/JSON/CSV/Markdown",
)
async def post_import_set_paper(
    set_id: uuid.UUID,
    body: ProblemSetPaperImportRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    out = await import_problem_set_paper(
        db,
        problem_set_id=set_id,
        user=user,
        title=body.title,
        raw_text=body.raw_text,
        input_format=body.input_format,
        duration_minutes=body.duration_minutes,
        year=body.year,
        source_priority=body.source_priority,
        source_label=body.source_label,
        section_points_by_type=body.section_points_by_type,
        use_llm_parser=body.use_llm_parser,
        auto_complete_solutions=body.auto_complete_solutions,
        paper_kind=body.paper_kind,
        exam_shield=body.exam_shield,
    )
    await db.commit()
    return ProblemSetPaperImportResponse(**out)


@router.post(
    "/{set_id}/papers/import-file",
    response_model=ProblemSetPaperImportResponse,
    summary="Import a complete exam paper into a past_papers problem set from an uploaded file",
)
async def post_import_set_paper_file(
    set_id: uuid.UUID,
    file: UploadFile = File(...),
    title: str = Form(..., min_length=1, max_length=200),
    duration_minutes: int | None = Form(default=120, ge=5, le=600),
    year: int | None = Form(default=None, ge=1990, le=2100),
    source_priority: Literal[
        "past_exam", "predicted", "mock", "exercise", "ai_generated"
    ] = Form(default="past_exam"),
    source_label: str | None = Form(default=None, max_length=120),
    section_points_json: str | None = Form(default=None),
    use_llm_parser: bool = Form(default=True),
    auto_complete_solutions: bool = Form(default=True),
    paper_kind: Literal["past_exam", "mock", "practice"] | None = Form(default=None),
    exam_shield: bool | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await read_upload_bounded(file, max_bytes=MAX_IMPORT_FILE_BYTES)
    raw_text, format_hint = await extract_text_from_upload_bytes(file.filename, data)
    section_points: dict[str, float] | None = None
    if section_points_json:
        try:
            loaded = json.loads(section_points_json)
            if not isinstance(loaded, dict):
                raise ValueError("must be a JSON object")
            parsed_pts: dict[str, float] = {}
            for k, v in loaded.items():
                fv = float(v)
                if not math.isfinite(fv) or fv <= 0 or fv > 200:
                    raise ValueError(f"points out of range for {k}")
                parsed_pts[str(k)] = round(fv, 2)
            section_points = parsed_pts
        except (ValueError, TypeError) as exc:
            raise ValidationError("Invalid section_points_json payload.") from exc

    out = await import_problem_set_paper(
        db,
        problem_set_id=set_id,
        user=user,
        title=title,
        raw_text=raw_text,
        input_format=format_hint,
        duration_minutes=duration_minutes,
        year=year,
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
    return ProblemSetPaperImportResponse(**out)


@router.get("/{set_id}/problems")
async def get_set_problems(
    set_id: uuid.UUID,
    section_id: uuid.UUID | None = Query(default=None),
    question_type: str | None = Query(default=None),
    difficulty_layer: int | None = Query(default=None, ge=1, le=3),
    knowledge_point: str | None = Query(default=None),
    source_priority: Literal[
        "all", "past_exam", "predicted", "mock", "exercise", "ai_generated"
    ] | None = Query(default=None),
    exam_eligible_only: bool = Query(default=False),
    status: str | None = Query(default=None),
    attempt_status: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    source_label: str | None = Query(default=None, max_length=120),
    missing_solution_only: bool = Query(default=False),
    unassigned_section_only: bool = Query(default=False),
    include_exam_protected: bool = Query(default=False),
    unlocked_paper_ids: list[str] = Query(default_factory=list),
    locked_paper_ids: list[str] = Query(default_factory=list),
    sort_by: Literal[
        "order_index", "question_type", "priority", "difficulty", "accuracy", "created_at"
    ] = Query(default="order_index"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    from services.practice.exam_shield import parse_client_paper_ids

    return await list_set_problems(
        db,
        problem_set_id=set_id,
        user=user,
        section_id=section_id,
        question_type=question_type,
        difficulty_layer=difficulty_layer,
        knowledge_point=knowledge_point,
        source_priority=source_priority,
        exam_eligible_only=exam_eligible_only,
        status=attempt_status or status,
        q=q,
        limit=limit,
        offset=offset,
        source_label=source_label,
        missing_solution_only=missing_solution_only,
        unassigned_section_only=unassigned_section_only,
        include_exam_protected=include_exam_protected,
        unlocked_paper_ids=parse_client_paper_ids(unlocked_paper_ids),
        locked_paper_ids=parse_client_paper_ids(locked_paper_ids),
        sort_by=sort_by,
    )


@router.post("/{set_id}/problems/batch-update", response_model=SetProblemBatchResult)
async def post_batch_update_set_problems(
    set_id: uuid.UUID,
    body: SetProblemBatchUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    out = await batch_update_set_problems(
        db,
        problem_set_id=set_id,
        user=user,
        problem_ids=body.problem_ids,
        fields_set=set(body.model_fields_set),
        section_id=body.section_id,
        clear_section=body.clear_section,
        difficulty_layer=body.difficulty_layer,
        source_priority=body.source_priority,
        source_label=body.source_label,
        clear_source_label=body.clear_source_label,
        add_knowledge_points=body.add_knowledge_points,
    )
    await db.commit()
    return SetProblemBatchResult(**out)


@router.post("/{set_id}/problems/batch-delete", response_model=SetProblemBatchResult)
async def post_batch_delete_set_problems(
    set_id: uuid.UUID,
    body: SetProblemBatchIdsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    out = await batch_delete_set_problems(
        db, problem_set_id=set_id, user=user, problem_ids=body.problem_ids
    )
    await db.commit()
    return SetProblemBatchResult(**out)


@router.post(
    "/{set_id}/problems/batch-complete-solutions",
    response_model=BatchCompleteSolutionsResponse,
)
async def post_batch_complete_set_solutions(
    set_id: uuid.UUID,
    body: BatchCompleteSolutionsRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.practice.explanation_service import complete_course_missing_solutions
    from services.problem_sets.access import get_problem_set_for_edit_or_404

    ps = await get_problem_set_for_edit_or_404(db, set_id, user)
    req = body or BatchCompleteSolutionsRequest()
    outcome = await complete_course_missing_solutions(
        db,
        None,
        problem_set_id=ps.id,
        problem_ids=req.problem_ids,
        only_imported=req.only_imported,
        max_problems=req.max_problems,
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
    "/{set_id}/problems/audit-solutions",
    response_model=AuditSolutionsResponse,
)
async def post_audit_set_solutions(
    set_id: uuid.UUID,
    body: AuditSolutionsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await audit_problem_set_problems(db, set_id, user, body.problem_ids)


@router.post(
    "/{set_id}/problems/apply-solution-fixes",
    response_model=ApplySolutionFixesResponse,
)
async def post_apply_set_solution_fixes(
    set_id: uuid.UUID,
    body: ApplySolutionFixesRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await apply_problem_set_solution_fixes(db, set_id, user, body.fixes)
    if result.updated_count > 0:
        await db.commit()
    return result


@router.post("/{set_id}/problems")
async def post_set_problem(
    set_id: uuid.UUID,
    body: ProblemSetProblemCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item = await create_set_problem(
        db,
        problem_set_id=set_id,
        user=user,
        question_type=body.question_type,
        question=body.question,
        options=body.options,
        correct_answer=body.correct_answer,
        explanation=body.explanation,
        difficulty_layer=body.difficulty_layer,
        knowledge_points=body.knowledge_points,
        section_id=body.section_id,
        source_priority=body.source_priority,
        source_label=body.source_label,
    )
    await db.commit()
    return item


@router.patch("/{set_id}/problems/{problem_id}")
async def patch_set_problem(
    set_id: uuid.UUID,
    problem_id: uuid.UUID,
    body: ProblemSetProblemUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item = await update_set_problem(
        db,
        problem_set_id=set_id,
        problem_id=problem_id,
        user=user,
        question_type=body.question_type,
        question=body.question,
        options=body.options,
        correct_answer=body.correct_answer,
        explanation=body.explanation,
        difficulty_layer=body.difficulty_layer,
        knowledge_points=body.knowledge_points,
        section_id=body.section_id,
        clear_section=body.clear_section,
        fields_set=set(body.model_fields_set),
        source_priority=body.source_priority,
        source_label=body.source_label,
    )
    await db.commit()
    return item


@router.delete("/{set_id}/problems/{problem_id}")
async def remove_set_problem(
    set_id: uuid.UUID,
    problem_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await delete_set_problem(db, problem_set_id=set_id, problem_id=problem_id, user=user)
    await db.commit()
    return {"status": "archived", "id": str(problem_id)}


@router.post("/{set_id}/practice-set")
async def post_set_practice_set(
    set_id: uuid.UUID,
    body: ProblemSetPracticeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    from services.practice.exam_shield import parse_client_paper_ids

    return await build_set_practice_set(
        db,
        problem_set_id=set_id,
        user=user,
        section_id=body.section_id,
        question_types=body.question_types,
        difficulty_layers=body.difficulty_layers,
        knowledge_point=body.knowledge_point,
        status=body.attempt_status or body.status,
        limit=body.limit,
        shuffle=body.shuffle,
        problem_ids=body.problem_ids,
        source_priorities=body.source_priorities,
        source_labels=body.source_labels,
        q=body.q,
        order=body.order,
        include_exam_protected=body.include_exam_protected,
        unlocked_paper_ids=parse_client_paper_ids(body.unlocked_paper_ids),
        locked_paper_ids=parse_client_paper_ids(body.locked_paper_ids),
        preview_only=body.preview_only,
    )


@router.put("/{set_id}/preference", response_model=ProblemSetPreferenceResponse)
async def put_set_preference(
    set_id: uuid.UUID,
    body: ProblemSetPreferenceRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await update_user_set_preference(
        db,
        user=user,
        problem_set_id=set_id,
        include_in_today_queue=body.include_in_today_queue,
    )
    await db.commit()
    return data


@router.get("/{set_id}/wrong-answers")
async def get_set_wrong_answers(
    set_id: uuid.UUID,
    mastered: bool | None = Query(default=False),
    section_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    return await list_set_wrong_answers(
        db,
        problem_set_id=set_id,
        user=user,
        mastered=mastered,
        section_id=section_id,
        limit=limit,
        offset=offset,
    )


@router.get("/{set_id}/exams/active", response_model=ExamRoundActiveResponse | None)
async def get_set_active_exam(
    set_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await get_active_set_exam(db, problem_set_id=set_id, user=user)
    await db.commit()
    return data


@router.get("/{set_id}/exams/history", response_model=list[ExamHistoryItem])
async def get_set_exam_history(
    set_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await list_set_exam_history(db, problem_set_id=set_id, user=user, limit=limit)


@router.post("/{set_id}/sections/{section_id}/exam/start", response_model=ExamRoundActiveResponse)
async def post_start_set_paper_exam(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    body: ProblemSetExamStartRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    req = body or ProblemSetExamStartRequest()
    data = await start_set_paper_exam(
        db,
        problem_set_id=set_id,
        section_id=section_id,
        user=user,
        force_restart=req.force_restart,
        time_limit_minutes=req.time_limit_minutes,
    )
    await db.commit()
    return data


@router.post(
    "/{set_id}/sections/{section_id}/exam/grade-guest",
    response_model=ExamReportResponse,
)
async def post_grade_guest_set_paper_exam(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    body: GuestExamGradeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await grade_guest_set_paper_exam(
        db,
        problem_set_id=set_id,
        section_id=section_id,
        user=user,
        answers=[a.model_dump() for a in body.answers],
        round_id=body.round_id,
        started_at=body.started_at,
        duration_minutes=body.duration_minutes,
    )


@router.post("/exams/{round_id}/submit", response_model=ExamReportResponse)
async def post_submit_set_exam(
    round_id: uuid.UUID,
    body: ExamSubmitRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await submit_exam_round(
        db,
        user_id=user.id,
        user=user,
        round_id=round_id,
        answers=[a.model_dump() for a in body.answers],
    )
    await db.commit()
    return data


@router.get("/exams/{round_id}/report", response_model=ExamReportResponse)
async def get_set_exam_report(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await get_exam_report(db, user_id=user.id, user=user, round_id=round_id)


@router.patch("/exams/{round_id}/scores", response_model=ExamReportResponse)
async def patch_set_exam_scores(
    round_id: uuid.UUID,
    body: ExamScoreOverrideRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await override_exam_round_scores(
        db,
        user_id=user.id,
        user=user,
        round_id=round_id,
        overrides=[item.model_dump() for item in body.overrides],
    )
    await db.commit()
    return data


@router.post("/exams/{round_id}/abandon", response_model=ExamAbandonResponse)
async def post_abandon_set_exam(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await abandon_exam_round(db, user_id=user.id, user=user, round_id=round_id)
    await db.commit()
    return data
