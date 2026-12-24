"""题目答案与解析 AI 独立核验与修复服务（v0.50.0）。

两步流设计：
1. 只读核验（audit_*）：无 DB 写锁分批并发调用 LLM 独立求解，与现有答案/解析比对，
   输出 ok / needs_fix / uncertain 诊断与新旧对比，绝不静默篡改原题。
2. 确认修复（apply_*）：接收用户勾选（及可选行内微调）的修复项，执行纯内存强校验，
   全部通过后才原地写回 correct_answer / explanation / problem_metadata，杜绝半提交脏写，
   且绝不修改 practice_problems.id 或触碰任何作答/SRS/错题记录。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import LLMUnavailableError
from libs.text_utils import parse_llm_json
from models.practice import PracticeProblem
from models.problem_set import ProblemSet
from models.user import User
from services.course_access import get_course_or_404
from services.practice.annotation import (
    normalize_mc_answer,
    normalize_question_options,
    normalize_select_all_answer,
    normalize_tf_answer,
)
from services.practice.answers import parse_numeric_answer
from services.practice.explanation_service import (
    SolutionTarget,
    _MAX_ANSWER_CHARS,
    _MAX_CONTEXT_CHARS,
    _clean_generated_explanation,
    _load_course_titles_context,
    _resolve_real_llm_client,
    _unwrap_batch_response_items,
    _validate_generated_answer,
)
from services.practice.problem_repo import course_visible_problem_filter
from services.problem_sets.access import (
    can_edit_problem_set,
    get_problem_set_for_edit_or_404,
)

logger = logging.getLogger(__name__)

MAX_AUDIT_PROBLEMS = 50
DEFAULT_AUDIT_BATCH_SIZE = 8
DEFAULT_AUDIT_CONCURRENCY = 3
DEFAULT_AUDIT_TIMEOUT_SECONDS = 90.0

AuditStatus = Literal["ok", "needs_fix", "uncertain"]


# ── 请求 / 响应 Schema（课程路由与题目集路由共用） ─────────────────────────


class AuditSolutionsRequest(BaseModel):
    problem_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=MAX_AUDIT_PROBLEMS)


class AuditSolutionItemResponse(BaseModel):
    problem_id: str
    question_type: str
    question: str
    options: dict[str, str] | None = None
    current_correct_answer: str | None = None
    current_explanation: str | None = None
    status: AuditStatus
    issues: list[str] = Field(default_factory=list)
    suggested_correct_answer: str | None = None
    suggested_explanation: str | None = None
    answer_changed: bool = False
    explanation_changed: bool = False


class AuditSolutionsResponse(BaseModel):
    checked_count: int = 0
    ok_count: int = 0
    needs_fix_count: int = 0
    uncertain_count: int = 0
    skipped_external_count: int = 0
    llm_calls: int = 0
    warnings: list[str] = Field(default_factory=list)
    items: list[AuditSolutionItemResponse] = Field(default_factory=list)


class SolutionFixItemRequest(BaseModel):
    problem_id: uuid.UUID
    apply_answer: bool = False
    correct_answer: str | None = None
    answer_edited: bool = False
    apply_explanation: bool = False
    explanation: str | None = None
    explanation_edited: bool = False


class ApplySolutionFixesRequest(BaseModel):
    fixes: list[SolutionFixItemRequest] = Field(..., min_length=1, max_length=MAX_AUDIT_PROBLEMS)


class ApplySolutionFixesResponse(BaseModel):
    updated_count: int = 0
    skipped_count: int = 0
    updated_ids: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


# ── 内部快照结构（避免 LLM 并发期间持有 ORM 依赖） ─────────────────────────


@dataclass(frozen=True)
class _AuditProblemSnapshot:
    problem_id: str
    question_type: str
    question: str
    options: dict[str, str] | None
    current_correct_answer: str | None
    current_explanation: str | None
    knowledge_points: list[str]
    answer_type: str | None


_AUDIT_SYSTEM_PROMPT = """You are a rigorous academic exam auditor and subject-matter expert.
Your job is to audit existing reference answers and explanations for a batch of quiz problems.

CRITICAL WORKFLOW (follow strictly for EVERY problem):
1. First, read ONLY `question` and `options`, and SOLVE the problem independently from scratch using sound domain reasoning and exact calculations.
2. Second, compare your independent solution against `current_correct_answer` and `current_explanation`.
3. Do NOT blindly trust `current_correct_answer` or `current_explanation`. Imported question banks frequently contain wrong option keys, arithmetic errors, reversed True/False answers, or explanations that contradict the answer.
4. At the same time, do NOT nitpick or rewrite already-correct answers and accurate explanations just for stylistic polish. If the current answer is correct and the current explanation is accurate and clear enough, mark `status = "ok"`.

Return ONLY a valid JSON array (no markdown fences, no commentary outside JSON).
Each element must correspond to an input problem and have this exact schema:
{
  "id": "exact input id string",
  "status": "ok" | "needs_fix" | "uncertain",
  "issues": ["concise issue description in the same language as the question"],
  "suggested_correct_answer": "corrected answer or null",
  "suggested_explanation": "corrected explanation or null"
}

Status rules:
- "ok": current_correct_answer is correct AND current_explanation is factually accurate and consistent (set issues=[], suggested_correct_answer=null, suggested_explanation=null).
- "needs_fix": current_correct_answer is wrong/missing, OR answer contradicts explanation, OR calculation/formula/concept in explanation is wrong or severely incomplete.
  - Set suggested_correct_answer ONLY when the answer itself needs correction or is missing; otherwise null.
  - Set suggested_explanation ONLY when the explanation needs correction, completion, or alignment with the corrected answer; otherwise null.
- "uncertain": the question stem is incomplete, missing a referenced figure/diagram, or genuinely ambiguous so no single reliable answer can be determined (explain why in issues; set suggested_correct_answer=null, suggested_explanation=null).

Answer format rules (strict):
- mc: EXACT single option key from options (e.g. "A").
- select_all: comma-separated valid option keys from options (e.g. "A,C").
- tf / true_false: strictly "True" or "False".
- fill_blank / short_answer: concise and accurate canonical answer; if answer_type is "number", return a valid numeric value.
- coding: valid reference code block.
- For multi-step explanations or sub-questions (1)(2)(3), separate steps clearly with \\n newlines and keep the same language as the question.
"""


def _dedupe_uuids(ids: list[uuid.UUID]) -> list[uuid.UUID]:
    seen: set[uuid.UUID] = set()
    ordered: list[uuid.UUID] = []
    for item in ids:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _build_snapshot(problem: PracticeProblem) -> _AuditProblemSnapshot:
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    raw_kps = problem.knowledge_points if isinstance(problem.knowledge_points, list) else []
    kps = [str(kp).strip() for kp in raw_kps if kp and str(kp).strip()][:5]
    raw_at = meta.get("answer_type")
    answer_type = str(raw_at).strip().lower() if isinstance(raw_at, str) and raw_at.strip() else None
    normalized_options = normalize_question_options(problem.options)
    return _AuditProblemSnapshot(
        problem_id=str(problem.id),
        question_type=(problem.question_type or "mc").strip().lower(),
        question=(problem.question or "").strip(),
        options=normalized_options,
        current_correct_answer=(
            problem.correct_answer.strip()
            if isinstance(problem.correct_answer, str) and problem.correct_answer.strip()
            else None
        ),
        current_explanation=(
            problem.explanation.strip()
            if isinstance(problem.explanation, str) and problem.explanation.strip()
            else None
        ),
        knowledge_points=kps,
        answer_type=answer_type,
    )


def _normalize_for_compare(snapshot: _AuditProblemSnapshot, answer: str | None) -> str | None:
    if answer is None:
        return None
    cleaned = answer.strip()
    if not cleaned:
        return None
    qtype = snapshot.question_type
    if qtype == "mc" and snapshot.options:
        return normalize_mc_answer(cleaned, snapshot.options) or cleaned
    if qtype == "select_all" and snapshot.options:
        return normalize_select_all_answer(cleaned, snapshot.options, min_labels=1) or cleaned
    if qtype in {"tf", "true_false"}:
        return normalize_tf_answer(cleaned) or cleaned
    return cleaned


def _coerce_issues(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if x is not None and str(x).strip()][:6]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


async def audit_problems_solutions(
    snapshots: list[_AuditProblemSnapshot],
    *,
    course_context: str | None = None,
    batch_size: int = DEFAULT_AUDIT_BATCH_SIZE,
    max_concurrency: int = DEFAULT_AUDIT_CONCURRENCY,
    timeout_seconds: float = DEFAULT_AUDIT_TIMEOUT_SECONDS,
) -> AuditSolutionsResponse:
    """无 DB 写锁分批并发调用真实 LLM 核验答案与解析。"""
    if not snapshots:
        return AuditSolutionsResponse()

    client = _resolve_real_llm_client(raise_on_unavailable=True)
    effective_batch_size = max(1, min(batch_size, 12))
    batches = [
        snapshots[i : i + effective_batch_size]
        for i in range(0, len(snapshots), effective_batch_size)
    ]
    sem = asyncio.Semaphore(max(1, max_concurrency))
    trimmed_context = (course_context or "").strip()[:_MAX_CONTEXT_CHARS] or None
    effective_system_prompt = (
        f"{_AUDIT_SYSTEM_PROMPT}\n\nShared course context:\n{trimmed_context}"
        if trimmed_context
        else _AUDIT_SYSTEM_PROMPT
    )

    async def _run_batch(
        batch_index: int,
        batch: list[_AuditProblemSnapshot],
    ) -> tuple[dict[str, AuditSolutionItemResponse], int, list[str]]:
        payload_problems: list[dict[str, Any]] = []
        for snap in batch:
            entry: dict[str, Any] = {
                "id": snap.problem_id,
                "question_type": snap.question_type,
                "question": snap.question,
                "options": snap.options,
                "current_correct_answer": snap.current_correct_answer,
                "current_explanation": snap.current_explanation,
            }
            if snap.knowledge_points:
                entry["knowledge_points"] = snap.knowledge_points
            if snap.answer_type:
                entry["answer_type"] = snap.answer_type
            payload_problems.append(entry)

        user_msg = json.dumps({"problems": payload_problems}, ensure_ascii=False)

        async with sem:
            try:
                raw, _ = await asyncio.wait_for(
                    client.chat(effective_system_prompt, user_msg),
                    timeout=timeout_seconds,
                )
            except LLMUnavailableError:
                # 严禁静默降级为 uncertain，直接向上抛出返回 HTTP 503
                raise
            except asyncio.TimeoutError:
                logger.warning("Solution audit timed out on batch %d", batch_index)
                return _build_failed_batch(
                    batch,
                    "AI 核验请求超时，请稍后重试",
                    f"audit_timeout_batch_{batch_index}",
                )
            except Exception as exc:
                logger.warning("Solution audit LLM call failed on batch %d (%s)", batch_index, type(exc).__name__)
                return _build_failed_batch(
                    batch,
                    "AI 核验请求失败，请稍后重试",
                    f"audit_failed_batch_{batch_index}",
                )

        parsed = parse_llm_json(raw, default=None) if isinstance(raw, str) else None
        raw_entries = _unwrap_batch_response_items(parsed)
        if not raw_entries:
            return _build_failed_batch(
                batch,
                "AI 核验返回格式无法解析，请稍后重试",
                f"audit_unparsable_batch_{batch_index}",
            )

        by_id: dict[str, dict[str, Any]] = {}
        for entry in raw_entries:
            raw_id = entry.get("id")
            if raw_id is not None and str(raw_id).strip():
                by_id[str(raw_id).strip()] = entry

        use_positional = not by_id and len(raw_entries) == len(batch)
        items_map: dict[str, AuditSolutionItemResponse] = {}
        batch_warnings: list[str] = []

        for idx, snap in enumerate(batch):
            matched = by_id.get(snap.problem_id)
            if matched is None and use_positional:
                matched = raw_entries[idx]
            if matched is None:
                items_map[snap.problem_id] = AuditSolutionItemResponse(
                    problem_id=snap.problem_id,
                    question_type=snap.question_type,
                    question=snap.question,
                    options=snap.options,
                    current_correct_answer=snap.current_correct_answer,
                    current_explanation=snap.current_explanation,
                    status="uncertain",
                    issues=["AI 核验未返回该题结果，请稍后重试"],
                )
                batch_warnings.append(f"audit_missing_item_{snap.problem_id}")
                continue

            items_map[snap.problem_id] = _normalize_audit_entry(snap, matched)

        return items_map, 1, batch_warnings

    results = await asyncio.gather(*[_run_batch(i + 1, b) for i, b in enumerate(batches)])

    merged_items: dict[str, AuditSolutionItemResponse] = {}
    llm_calls = 0
    warnings: list[str] = []
    for batch_map, calls, batch_warnings in results:
        llm_calls += calls
        warnings.extend(batch_warnings)
        merged_items.update(batch_map)

    ordered_items = [merged_items[snap.problem_id] for snap in snapshots if snap.problem_id in merged_items]
    ok_count = sum(1 for it in ordered_items if it.status == "ok")
    needs_fix_count = sum(1 for it in ordered_items if it.status == "needs_fix")
    uncertain_count = sum(1 for it in ordered_items if it.status == "uncertain")

    return AuditSolutionsResponse(
        checked_count=len(ordered_items),
        ok_count=ok_count,
        needs_fix_count=needs_fix_count,
        uncertain_count=uncertain_count,
        skipped_external_count=0,
        llm_calls=llm_calls,
        warnings=warnings,
        items=ordered_items,
    )


def _build_failed_batch(
    batch: list[_AuditProblemSnapshot],
    issue_msg: str,
    warning_code: str,
) -> tuple[dict[str, AuditSolutionItemResponse], int, list[str]]:
    items_map: dict[str, AuditSolutionItemResponse] = {}
    for snap in batch:
        items_map[snap.problem_id] = AuditSolutionItemResponse(
            problem_id=snap.problem_id,
            question_type=snap.question_type,
            question=snap.question,
            options=snap.options,
            current_correct_answer=snap.current_correct_answer,
            current_explanation=snap.current_explanation,
            status="uncertain",
            issues=[issue_msg],
        )
    return items_map, 1, [warning_code]


def _normalize_audit_entry(
    snap: _AuditProblemSnapshot,
    matched: dict[str, Any],
) -> AuditSolutionItemResponse:
    raw_status = str(matched.get("status") or "").strip().lower()
    status: AuditStatus = (
        raw_status if raw_status in {"ok", "needs_fix", "uncertain"} else "uncertain"  # type: ignore[assignment]
    )
    issues = _coerce_issues(matched.get("issues"))

    if status == "ok":
        return AuditSolutionItemResponse(
            problem_id=snap.problem_id,
            question_type=snap.question_type,
            question=snap.question,
            options=snap.options,
            current_correct_answer=snap.current_correct_answer,
            current_explanation=snap.current_explanation,
            status="ok",
            issues=[],
            suggested_correct_answer=None,
            suggested_explanation=None,
            answer_changed=False,
            explanation_changed=False,
        )

    suggested_answer: str | None = None
    suggested_explanation: str | None = None
    answer_changed = False
    explanation_changed = False

    if status == "needs_fix":
        target = SolutionTarget(
            item_id=snap.problem_id,
            question_type=snap.question_type,
            question=snap.question,
            options=snap.options,
            correct_answer=snap.current_correct_answer,
            explanation=snap.current_explanation,
            knowledge_points=snap.knowledge_points,
            need_answer=True,
            need_explanation=True,
            answer_type=snap.answer_type,
        )
        raw_ans = matched.get("suggested_correct_answer")
        if raw_ans is not None and str(raw_ans).strip():
            validated_ans = _validate_generated_answer(target, raw_ans)
            if validated_ans is None:
                # 绝不把非法建议答案推给前端，降级为 uncertain 提醒人工核对
                status = "uncertain"
                issues.append("AI 建议的答案格式不符合该题型要求，请人工核对")
            else:
                norm_current = _normalize_for_compare(snap, snap.current_correct_answer)
                norm_suggested = _normalize_for_compare(snap, validated_ans)
                if norm_suggested != norm_current:
                    suggested_answer = validated_ans
                    answer_changed = True

        raw_expl = matched.get("suggested_explanation")
        if status == "needs_fix" and isinstance(raw_expl, str) and raw_expl.strip():
            cleaned_expl = _clean_generated_explanation(raw_expl)
            current_expl_cleaned = _clean_generated_explanation(snap.current_explanation)
            if len(cleaned_expl) >= 4 and cleaned_expl != current_expl_cleaned:
                suggested_explanation = cleaned_expl
                explanation_changed = True

        if status == "needs_fix" and not answer_changed and not explanation_changed:
            # 校验后与原答案/解析无实际变化，归为 ok 避免空修复项
            status = "ok"
            issues = []

    if status == "uncertain" and not issues:
        issues = ["题干信息可能不完整或存在歧义，建议人工核对"]

    return AuditSolutionItemResponse(
        problem_id=snap.problem_id,
        question_type=snap.question_type,
        question=snap.question,
        options=snap.options,
        current_correct_answer=snap.current_correct_answer,
        current_explanation=snap.current_explanation,
        status=status,
        issues=issues,
        suggested_correct_answer=suggested_answer if status == "needs_fix" else None,
        suggested_explanation=suggested_explanation if status == "needs_fix" else None,
        answer_changed=answer_changed if status == "needs_fix" else False,
        explanation_changed=explanation_changed if status == "needs_fix" else False,
    )


# ── 权限隔离加载（课程模式 & 题目集模式） ──────────────────────────────────


async def _load_course_editable_problems(
    db: AsyncSession,
    course_id: uuid.UUID,
    user: User,
    problem_ids: list[uuid.UUID],
) -> tuple[list[PracticeProblem], int]:
    """加载课程内可编辑的目标题目，并统计被跳过的外部只读题数量。"""
    unique_ids = _dedupe_uuids(problem_ids)
    if not unique_ids:
        return [], 0

    rows = (
        await db.execute(
            select(PracticeProblem, ProblemSet)
            .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
            .where(
                course_visible_problem_filter(course_id, include_hidden=True),
                PracticeProblem.id.in_(unique_ids),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).all()

    by_id: dict[uuid.UUID, tuple[PracticeProblem, ProblemSet | None]] = {
        problem.id: (problem, ps) for problem, ps in rows
    }

    editable: list[PracticeProblem] = []
    skipped_external = 0
    for pid in unique_ids:
        entry = by_id.get(pid)
        if entry is None:
            continue
        problem, ps = entry
        if problem.problem_set_id is None:
            editable.append(problem)
        elif ps is not None and can_edit_problem_set(ps, user):
            editable.append(problem)
        else:
            skipped_external += 1

    return editable, skipped_external


async def _load_problem_set_editable_problems(
    db: AsyncSession,
    problem_set_id: uuid.UUID,
    problem_ids: list[uuid.UUID],
) -> list[PracticeProblem]:
    unique_ids = _dedupe_uuids(problem_ids)
    if not unique_ids:
        return []

    rows = (
        await db.execute(
            select(PracticeProblem).where(
                PracticeProblem.problem_set_id == problem_set_id,
                PracticeProblem.id.in_(unique_ids),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).scalars().all()
    by_id = {p.id: p for p in rows}
    return [by_id[pid] for pid in unique_ids if pid in by_id]


async def audit_course_problems(
    db: AsyncSession,
    course_id: uuid.UUID,
    user: User,
    problem_ids: list[uuid.UUID],
) -> AuditSolutionsResponse:
    """课程题库入口：仅核验当前用户拥有编辑权的题目，外部只读题短路跳过。"""
    await get_course_or_404(db, course_id, user_id=user.id)
    editable_problems, skipped_external = await _load_course_editable_problems(
        db, course_id, user, problem_ids
    )
    if not editable_problems:
        return AuditSolutionsResponse(skipped_external_count=skipped_external)

    snapshots = [_build_snapshot(p) for p in editable_problems]
    course_context = await _load_course_titles_context(db, course_id)
    result = await audit_problems_solutions(snapshots, course_context=course_context)
    result.skipped_external_count = skipped_external
    return result


async def audit_problem_set_problems(
    db: AsyncSession,
    set_id: uuid.UUID,
    user: User,
    problem_ids: list[uuid.UUID],
) -> AuditSolutionsResponse:
    """题目集入口：校验编辑权后核验指定题目。"""
    ps = await get_problem_set_for_edit_or_404(db, set_id, user)
    problems = await _load_problem_set_editable_problems(db, ps.id, problem_ids)
    if not problems:
        return AuditSolutionsResponse()

    snapshots = [_build_snapshot(p) for p in problems]
    context = f"Problem set: {ps.title}" if ps.title else None
    return await audit_problems_solutions(snapshots, course_context=context)


# ── 先校验、后写回的原子修复（杜绝半提交脏写与隐式改题型） ─────────────────


def _validate_fix_payload(
    problem: PracticeProblem,
    item: SolutionFixItemRequest,
) -> tuple[str | None, bool, str | None, bool, str | None]:
    """纯内存预校验单题修复项（零 ORM 修改）。

    Returns:
        (normalized_answer, will_update_answer, normalized_explanation, will_update_explanation, error_message)
    """
    qtype = (problem.question_type or "mc").strip().lower()
    options = normalize_question_options(problem.options)
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}

    normalized_answer: str | None = None
    will_update_answer = False
    if item.apply_answer:
        raw_ans = item.correct_answer.strip() if isinstance(item.correct_answer, str) else ""
        if qtype == "coding":
            if raw_ans:
                from services.practice.importer import ensure_fenced_code_answer

                normalized_answer = ensure_fenced_code_answer(raw_ans[:_MAX_ANSWER_CHARS])
            else:
                normalized_answer = None
            will_update_answer = True
        else:
            if not raw_ans:
                return None, False, None, False, "正确答案不能为空"
            if qtype == "mc":
                if not options or len(options) < 2:
                    return None, False, None, False, "单选题缺少有效选项列表"
                matched = normalize_mc_answer(raw_ans, options)
                if not matched or matched not in options:
                    return None, False, None, False, f"无效的单选题选项键：{raw_ans}"
                normalized_answer = matched
            elif qtype == "select_all":
                if not options or len(options) < 2:
                    return None, False, None, False, "多选题缺少有效选项列表"
                raw_parts = [part.strip() for part in re.split(r"[,/;|]", raw_ans) if part.strip()]
                key_lookup = {key.lower(): key for key in options}
                resolved_keys: list[str] = []
                seen_keys: set[str] = set()
                for part in raw_parts:
                    matched_key = key_lookup.get(part.lower())
                    if not matched_key:
                        return None, False, None, False, f"无效的多选题选项键：{part}"
                    if matched_key in seen_keys:
                        return None, False, None, False, f"多选题答案包含重复选项键：{matched_key}"
                    seen_keys.add(matched_key)
                    resolved_keys.append(matched_key)
                if not resolved_keys:
                    return None, False, None, False, "多选题至少需要一个有效选项键"
                # 绝不隐式改写 problem.question_type
                normalized_answer = ",".join(resolved_keys)
            elif qtype in {"tf", "true_false"}:
                matched_tf = normalize_tf_answer(raw_ans)
                if matched_tf not in {"True", "False"}:
                    return None, False, None, False, f"判断题答案必须为 True 或 False：{raw_ans}"
                normalized_answer = matched_tf
            elif qtype in {"short_answer", "fill_blank"} and meta.get("answer_type") == "number":
                if parse_numeric_answer(raw_ans) is None:
                    return None, False, None, False, f"数值题需要合法的数值答案：{raw_ans}"
                normalized_answer = raw_ans[:_MAX_ANSWER_CHARS]
            else:
                normalized_answer = raw_ans[:_MAX_ANSWER_CHARS]
            will_update_answer = True

    normalized_explanation: str | None = None
    will_update_explanation = False
    if item.apply_explanation:
        cleaned_expl = _clean_generated_explanation(item.explanation)
        if not cleaned_expl:
            return None, False, None, False, "解析内容不能为空"
        normalized_explanation = cleaned_expl
        will_update_explanation = True

    return normalized_answer, will_update_answer, normalized_explanation, will_update_explanation, None


def _apply_validated_fixes_to_orm(
    editable_by_id: dict[uuid.UUID, PracticeProblem],
    fixes: list[SolutionFixItemRequest],
) -> ApplySolutionFixesResponse:
    updated_ids: list[str] = []
    errors: list[str] = []
    skipped_count = 0
    seen_ids: set[uuid.UUID] = set()

    for fix in fixes:
        if fix.problem_id in seen_ids:
            skipped_count += 1
            continue
        seen_ids.add(fix.problem_id)

        if not fix.apply_answer and not fix.apply_explanation:
            skipped_count += 1
            continue

        problem = editable_by_id.get(fix.problem_id)
        if problem is None:
            skipped_count += 1
            continue

        # 阶段 1：纯内存校验，失败立即退出且零修改 ORM
        norm_ans, upd_ans, norm_expl, upd_expl, err = _validate_fix_payload(problem, fix)
        if err is not None:
            errors.append(f"{problem.id}: {err}")
            continue

        if not upd_ans and not upd_expl:
            skipped_count += 1
            continue

        # 阶段 2：校验全部通过后一次性写回 ORM
        meta = dict(problem.problem_metadata or {})
        if upd_ans:
            problem.correct_answer = norm_ans
            if norm_ans is None:
                meta.pop("answer_source", None)
            else:
                meta["answer_source"] = "provided" if fix.answer_edited else "ai_generated"
        if upd_expl:
            problem.explanation = norm_expl
            meta["explanation_source"] = "provided" if fix.explanation_edited else "ai_cached"

        problem.problem_metadata = meta
        if getattr(problem, "source_owner", None) in (None, "", "ai"):
            problem.source_owner = "ai+user_edited"

        updated_ids.append(str(problem.id))

    return ApplySolutionFixesResponse(
        updated_count=len(updated_ids),
        skipped_count=skipped_count,
        updated_ids=updated_ids,
        errors=errors,
    )


async def apply_course_solution_fixes(
    db: AsyncSession,
    course_id: uuid.UUID,
    user: User,
    fixes: list[SolutionFixItemRequest],
) -> ApplySolutionFixesResponse:
    """课程题库应用修复（不主动 commit，由路由层统一提交）。"""
    await get_course_or_404(db, course_id, user_id=user.id)
    target_ids = [f.problem_id for f in fixes]
    editable_problems, _ = await _load_course_editable_problems(db, course_id, user, target_ids)
    editable_by_id = {p.id: p for p in editable_problems}
    return _apply_validated_fixes_to_orm(editable_by_id, fixes)


async def apply_problem_set_solution_fixes(
    db: AsyncSession,
    set_id: uuid.UUID,
    user: User,
    fixes: list[SolutionFixItemRequest],
) -> ApplySolutionFixesResponse:
    """题目集应用修复（不主动 commit，由路由层统一提交）。"""
    ps = await get_problem_set_for_edit_or_404(db, set_id, user)
    target_ids = [f.problem_id for f in fixes]
    editable_problems = await _load_problem_set_editable_problems(db, ps.id, target_ids)
    editable_by_id = {p.id: p for p in editable_problems}
    return _apply_validated_fixes_to_orm(editable_by_id, fixes)
