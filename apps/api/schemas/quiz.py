"""Pydantic schemas for quiz endpoints."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from services.practice.annotation import normalize_question_options
from services.practice.source_policy import (
    SourcePriority,
    extract_note_coverage,
    problem_bank_status,
    problem_source_category,
    problem_source_label,
    problem_source_priority,
    problem_source_weight,
)


class ExtractRequest(BaseModel):
    course_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    count: int | None = None
    mode: str | None = None  # learning mode: course_following, self_paced, exam_prep, maintenance
    difficulty: str | None = None  # easy | medium | hard


class ExecutionEvidenceRequest(BaseModel):
    passed: int = Field(..., ge=0, le=10000)
    total: int = Field(..., ge=1, le=10000)
    stdout: str | None = Field(default=None, max_length=4000)
    stderr: str | None = Field(default=None, max_length=4000)
    runtime: str | None = Field(default=None, max_length=80)
    command: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def validate_passed_le_total(self) -> "ExecutionEvidenceRequest":
        if self.passed > self.total:
            raise ValueError("passed cannot exceed total.")
        return self


class SubmitAnswerRequest(BaseModel):
    problem_id: uuid.UUID
    user_answer: str = Field(..., max_length=5000)
    answer_time_ms: int | None = None  # Time from question display to answer submission
    round_id: uuid.UUID | None = None
    execution_evidence: ExecutionEvidenceRequest | None = None
    problem_version: int | None = None
    content_hash: str | None = Field(default=None, max_length=64)
    context: Literal["course", "problem_set"] | None = None
    course_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None


class ProblemCodeResponse(BaseModel):
    problem_id: uuid.UUID
    code: str


class ResolveProblemResponse(BaseModel):
    """白名单响应：绝不返回 correct_answer / explanation。"""

    problem_id: uuid.UUID
    course_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None
    course_name: str
    code: str
    question_type: str
    question: str
    language: str
    starter_code: str | None = None
    test_cases: Any | None = None
    knowledge_points: list[str] = Field(default_factory=list)
    difficulty_layer: int | None = None
    source_version: int = 1
    content_hash: str


class SaveGeneratedRequest(BaseModel):
    course_id: uuid.UUID
    raw_content: str = Field(..., max_length=50000)
    title: str | None = Field(default=None, max_length=500)
    replace_batch_id: uuid.UUID | None = None


class QuizNodeFailureResponse(BaseModel):
    node_id: str | None = None
    title: str
    reason: str
    discarded_count: int = 0
    errors: list[str] = Field(default_factory=list)


class ExtractResponse(BaseModel):
    status: str
    problems_created: int
    validated_count: int = 0
    repaired_count: int = 0
    discarded_count: int = 0
    node_failures: list[QuizNodeFailureResponse] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class NoteCoverageResponse(BaseModel):
    status: Literal["covered", "uncovered", "out_of_scope", "missing_note"]
    matched_node_ids: list[str] = Field(default_factory=list)
    matched_node_titles: list[str] = Field(default_factory=list)
    matched_keywords: list[str] = Field(default_factory=list)
    missing_concepts: list[str] = Field(default_factory=list)
    checked_at: str | None = None
    user_confirmed_at: str | None = None
    note: str | None = None


class ProblemResponse(BaseModel):
    id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    question_type: str
    question: str
    options: dict[str, str] | None
    order_index: int
    difficulty_layer: int | None = None
    problem_metadata: dict[str, Any] | None = None
    source: str | None = None
    source_category: Literal["imported", "ai_generated"] = "ai_generated"
    source_priority: SourcePriority = "ai_generated"
    source_label: str | None = None
    bank_status: Literal["in_bank", "staging"] = "in_bank"
    source_weight: float = 1.0
    has_explanation: bool = False
    review_suspended: bool = False
    note_coverage: NoteCoverageResponse | None = None

    model_config = {"from_attributes": True}

    @model_validator(mode="before")
    @classmethod
    def populate_derived_fields(cls, value: Any) -> Any:
        if isinstance(value, dict):
            from services.practice.question_types import normalize_question_type

            data = dict(value)
            if data.get("question_type"):
                data["question_type"] = normalize_question_type(str(data["question_type"]))
            source = data.get("source")
            metadata = data.get("problem_metadata")
            data.setdefault("source_category", problem_source_category(source))
            data.setdefault("source_priority", problem_source_priority(source, metadata))
            data.setdefault("source_label", problem_source_label(metadata))
            data.setdefault("bank_status", problem_bank_status(source, metadata))
            data.setdefault("source_weight", problem_source_weight(source, metadata))
            if "has_explanation" not in data:
                data["has_explanation"] = bool((data.get("explanation") or "").strip())
            if "review_suspended" not in data:
                data["review_suspended"] = False
            if "note_coverage" not in data:
                data["note_coverage"] = extract_note_coverage(metadata)
            return data

        # ORM PracticeProblem 对象：只显式映射允许暴露的字段，绝不泄漏 explanation/correct_answer
        if hasattr(value, "id") and hasattr(value, "question"):
            from services.practice.question_types import normalize_question_type

            source = getattr(value, "source", None)
            metadata = getattr(value, "problem_metadata", None)
            explanation = getattr(value, "explanation", None)
            base: dict[str, Any] = {
                "id": value.id,
                "content_node_id": getattr(value, "content_node_id", None),
                "question_type": normalize_question_type(value.question_type),
                "question": value.question,
                "options": getattr(value, "options", None),
                "order_index": getattr(value, "order_index", 0),
                "difficulty_layer": getattr(value, "difficulty_layer", None),
                "problem_metadata": metadata,
                "source": source,
                "source_category": problem_source_category(source),
                "source_priority": problem_source_priority(source, metadata),
                "source_label": problem_source_label(metadata),
                "bank_status": problem_bank_status(source, metadata),
                "source_weight": problem_source_weight(source, metadata),
                "has_explanation": bool((explanation or "").strip()),
                "review_suspended": False,
                "note_coverage": extract_note_coverage(metadata),
            }
            # 若目标模型是 ProblemDetailResponse，则补充可编辑详情字段
            if "correct_answer" in cls.model_fields:
                base["correct_answer"] = getattr(value, "correct_answer", None)
                base["explanation"] = explanation
                base["knowledge_points"] = getattr(value, "knowledge_points", None)
            return base
        return value

    @field_validator("options", mode="before")
    @classmethod
    def normalize_options(cls, value: Any) -> dict[str, str] | None:
        return normalize_question_options(value)


class ProblemDetailResponse(ProblemResponse):
    correct_answer: str | None = None
    explanation: str | None = None
    knowledge_points: list[str] | None = None


class ProblemUpdateRequest(BaseModel):
    question: str | None = Field(default=None, max_length=5000)
    options: dict[str, str] | None = None
    correct_answer: str | None = Field(default=None, max_length=5000)
    explanation: str | None = Field(default=None, max_length=10000)
    difficulty_layer: int | None = Field(default=None, ge=1, le=3)
    content_node_id: uuid.UUID | None = None
    source_priority: SourcePriority | None = None
    source_label: str | None = Field(default=None, max_length=80)
    knowledge_points: list[str] | None = Field(default=None, max_length=15)


class BatchArchiveRequest(BaseModel):
    problem_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class PrerequisiteGap(BaseModel):
    concept: str
    concept_id: str
    mastery: float
    gap_severity: float


class QuizRoundStartRequest(BaseModel):
    course_id: uuid.UUID
    kind: Literal["quiz", "exam"] = "quiz"
    content_node_id: uuid.UUID | None = None
    problem_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    limit: int = Field(default=20, ge=1, le=200)


class QuizRoundItemResponse(BaseModel):
    problem_id: uuid.UUID
    order_index: int
    user_answer: str | None = None
    is_correct: bool | None = None
    answered_at: datetime | None = None


class QuizRoundProgressResponse(BaseModel):
    round_id: uuid.UUID
    status: Literal["in_progress", "completed", "abandoned"]
    total_count: int
    answered_count: int
    correct_count: int
    completed_at: datetime | None = None


class QuizRoundDetailResponse(BaseModel):
    id: uuid.UUID
    course_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    kind: Literal["quiz", "exam"]
    status: Literal["in_progress", "completed", "abandoned"]
    created_at: datetime | None = None
    completed_at: datetime | None = None
    expires_at: datetime | None = None
    total_count: int
    answered_count: int
    correct_count: int
    items: list[QuizRoundItemResponse] = Field(default_factory=list)


class QuizRoundSummaryResponse(BaseModel):
    id: uuid.UUID
    course_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    kind: Literal["quiz", "exam"]
    status: Literal["in_progress", "completed", "abandoned"]
    created_at: datetime | None = None
    completed_at: datetime | None = None
    total_count: int
    answered_count: int
    correct_count: int


class QuizRoundAbandonResponse(BaseModel):
    id: uuid.UUID
    status: Literal["in_progress", "completed", "abandoned"]


class JudgePointResponse(BaseModel):
    id: str
    label: str
    hit: bool
    note: str = ""


class AnswerResponse(BaseModel):
    is_correct: bool
    correct_answer: str | None
    explanation: str | None
    explanation_cached: bool | None = None
    grading_feedback: str | None = None
    result_score: float | None = None
    quality_score: float | None = None
    judge_points: list[JudgePointResponse] | None = None
    judge_mode: str | None = None
    prerequisite_gaps: list[PrerequisiteGap] | None = None
    round_progress: QuizRoundProgressResponse | None = None
    warnings: list[str] = Field(default_factory=list)


# ── Phase 2A: Import, Cached Explanation & Note Coverage ──


class ImportProblemItem(BaseModel):
    question: str = Field(..., min_length=2, max_length=5000)
    question_type: str | None = Field(default=None, max_length=40)
    options: dict[str, str] | list[str] | None = None
    correct_answer: str | None = Field(default=None, max_length=5000)
    explanation: str | None = Field(default=None, max_length=10000)
    knowledge_points: list[str] | str | None = None
    difficulty_layer: int | None = Field(default=None, ge=1, le=3)
    content_node_id: uuid.UUID | None = None
    source_priority: SourcePriority | None = None
    is_code_answer: bool | None = None


class ImportProblemsRequest(BaseModel):
    course_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    assignment_mode: Literal["auto", "fixed"] = "auto"
    source_priority: SourcePriority | None = None
    source_label: str | None = Field(default=None, max_length=80)
    items: list[ImportProblemItem] | None = Field(default=None, max_length=3000)
    raw_text: str | None = Field(default=None, max_length=2000000)
    format: Literal["auto", "json", "csv", "text"] = "auto"
    skip_duplicates: bool = True
    dry_run: bool = False
    check_coverage: bool = True
    use_llm_parser: bool = True
    auto_complete_solutions: bool = True


class ImportFailureResponse(BaseModel):
    index: int
    reason: str
    snippet: str = ""


class ImportPreviewItem(BaseModel):
    index: int
    question_type: str
    question: str
    options: dict[str, str] | None = None
    correct_answer: str | None = None
    explanation: str | None = None
    has_explanation: bool = False
    missing_answer: bool = False
    knowledge_points: list[str] = Field(default_factory=list)
    difficulty_layer: int = 2
    chapter_hint: str | None = None
    is_code_answer: bool | None = None


class ImportProblemsResponse(BaseModel):
    dry_run: bool
    detected_format: str
    parser_used: str = "deterministic"
    parsed_count: int
    created_count: int
    skipped_duplicates: int
    failed_items: list[ImportFailureResponse] = Field(default_factory=list)
    preview_items: list[ImportPreviewItem] = Field(default_factory=list)
    problems: list[ProblemResponse] = Field(default_factory=list)
    coverage_summary: dict[str, int] = Field(default_factory=dict)
    solutions_completed: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ImportJobStatusResponse(BaseModel):
    job_id: uuid.UUID
    course_id: uuid.UUID | None = None
    center_task_id: uuid.UUID | None = None
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    total_chunks: int = 0
    completed_chunks: int = 0
    failed_chunks: int = 0
    parsed_count: int = 0
    parser_used: str | None = None
    error: str | None = None
    result: ImportProblemsResponse | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ImportSourceJobRequest(BaseModel):
    course_id: uuid.UUID
    source_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    assignment_mode: Literal["auto", "fixed"] = "auto"
    skip_duplicates: bool = True
    check_coverage: bool = True
    use_llm_parser: bool = True
    auto_complete_solutions: bool = True
    source_priority: SourcePriority = "exercise"
    source_label: str | None = Field(default=None, max_length=80)
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    max_pages: int | None = Field(default=None, ge=1)
    use_vision_ocr: bool = False


class BatchCompleteSolutionsRequest(BaseModel):
    problem_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    only_imported: bool = False
    max_problems: int = Field(default=100, ge=1, le=200)


class BatchCompleteSolutionsResponse(BaseModel):
    missing_found: int
    checked: int
    updated_problems: int
    filled_answers: int
    filled_explanations: int
    skipped_complete: int
    failed: int
    remaining_missing: int = 0
    llm_calls: int = 0
    warnings: list[str] = Field(default_factory=list)


class GenerateExplanationRequest(BaseModel):
    force: bool = False


class GenerateExplanationResponse(BaseModel):
    problem_id: uuid.UUID
    explanation: str
    cached: bool
    source: Literal["provided", "ai_cached"]


class UpdateCoverageRequest(BaseModel):
    status: Literal["covered", "out_of_scope", "missing_note"]
    note: str | None = Field(default=None, max_length=500)


class UpdateCoverageResponse(BaseModel):
    problem_id: uuid.UUID
    note_coverage: NoteCoverageResponse


class CheckCoverageRequest(BaseModel):
    problem_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    only_imported: bool = True
    include_out_of_scope: bool = False
    use_llm: bool = True


class CheckCoverageItemResponse(BaseModel):
    problem_id: str
    note_coverage: NoteCoverageResponse


class CheckCoverageResponse(BaseModel):
    checked: int
    covered: int
    uncovered: int
    skipped_out_of_scope: int
    knowledge_node_count: int
    items: list[CheckCoverageItemResponse] = Field(default_factory=list)


class ReconcileChaptersRequest(BaseModel):
    mode: Literal["unassigned_only", "reclassify_auto"] = "unassigned_only"
    use_llm: bool = True
    problem_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=200)
    override_manual: bool = False

    @model_validator(mode="after")
    def _validate_override_manual(self) -> "ReconcileChaptersRequest":
        if self.override_manual and self.problem_ids is None:
            raise ValueError("override_manual requires explicit problem_ids.")
        return self


class ReconcileChaptersResponse(BaseModel):
    problems_assigned: int
    problems_still_unassigned: int
    problems_unchanged: int
    flashcards_assigned: int
    flashcards_still_unassigned: int
    flashcards_unchanged: int
    knowledge_node_count: int


class ProblemSrsActionRequest(BaseModel):
    action: Literal["easy", "suspend", "resume"]
    context: Literal["course", "problem_set"] | None = None
    course_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None


class ProblemSrsActionResponse(BaseModel):
    problem_id: uuid.UUID
    action: Literal["easy", "suspend", "resume"]
    review_suspended: bool
    skipped_same_day: bool = False
    next_review_at: datetime | None = None
    fsrs_stability: float | None = None
    fsrs_state: str | None = None


class MasterySnapshotResponse(BaseModel):
    mastery_score: float
    gap_type: str | None
    content_node_id: str | None
    recorded_at: datetime


# ── CAT Pre-test ──

class PretestStartRequest(BaseModel):
    course_id: uuid.UUID


class PretestAnswerRequest(BaseModel):
    course_id: uuid.UUID
    concept_id: uuid.UUID
    correct: bool  # Frontend evaluates MC answer and sends boolean
