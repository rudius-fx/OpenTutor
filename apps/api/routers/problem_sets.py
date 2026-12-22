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
from schemas.problem_set import (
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
    create_problem_set,
    create_section,
    create_set_problem,
    delete_problem_set,
    delete_section,
    delete_set_problem,
    export_problem_set_paper_markdown,
    get_problem_set_detail,
    get_problem_set_paper_detail,
    import_problem_set_paper,
    list_problem_sets,
    list_set_problems,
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
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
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
        limit=limit,
        offset=offset,
    )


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
    )
    await db.commit()
    return result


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


@router.delete("/{set_id}/sections/{section_id}")
async def remove_section(
    set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await delete_section(db, problem_set_id=set_id, section_id=section_id, user=user)
    await db.commit()
    return {"status": "deleted", "id": str(section_id)}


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
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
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
        status=status,
        q=q,
        limit=limit,
        offset=offset,
    )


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
    return await build_set_practice_set(
        db,
        problem_set_id=set_id,
        user=user,
        section_id=body.section_id,
        question_types=body.question_types,
        difficulty_layers=body.difficulty_layers,
        knowledge_point=body.knowledge_point,
        status=body.status,
        limit=body.limit,
        shuffle=body.shuffle,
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
