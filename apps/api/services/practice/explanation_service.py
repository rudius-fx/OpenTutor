"""持久化解析与批量答案/解析补全服务（Cache-Once & Batch Solutions）。

规则：
1. 单题路径：若题目已有非空 ``explanation`` 且 ``force=False``，直接命中缓存返回，不调 LLM。
2. 批量路径：将缺少答案和/或解析的题目按批（默认每批 10 题、最多 3 并发）一次性发给真实 LLM 补全，
   避免一题一次调用；严格遵守「不覆写原文自带答案/解析」「零缺漏零调用」「无 SQLite 写锁等待」。
3. 拒绝 ``MockLLMClient`` 与未就绪 LLM，并对 AI 生成的答案做按题型强校验，防止脏数据污染题库。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
import re
from typing import Any
import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import LLMUnavailableError
from libs.text_utils import parse_llm_json
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from services.llm.errors import is_fatal_llm_error
from services.llm.router import get_llm_client
from services.practice.annotation import (
    normalize_mc_answer,
    normalize_select_all_answer,
    normalize_tf_answer,
)
from services.practice.answers import parse_numeric_answer
from services.practice.source_policy import SOURCE_IMPORTED

logger = logging.getLogger(__name__)

DEFAULT_EXPLANATION_TIMEOUT_SECONDS = 12.0
DEFAULT_BATCH_SOLUTION_SIZE = 10
DEFAULT_BATCH_SOLUTION_CONCURRENCY = 3
DEFAULT_BATCH_SOLUTION_TIMEOUT_SECONDS = 60.0
DEFAULT_COURSE_BACKFILL_MAX_PROBLEMS = 100
_MAX_CONTEXT_CHARS = 1600
_MAX_EXPLANATION_CHARS = 4000
_MAX_ANSWER_CHARS = 5000

_BATCH_SOLUTIONS_SYSTEM_PROMPT = """You are an expert tutor batch-completing missing reference answers, reusable explanations, and optional difficulty ratings for a list of practice problems.

Input: A JSON object containing an array `problems` (any shared course context is provided in this system prompt). Each problem has:
- `id`: string identifier (MUST be returned unchanged)
- `question_type`: mc | select_all | tf | fill_blank | short_answer | coding
- `question`: stem text
- `options`: dict of option keys to text, or null
- `existing_correct_answer`: provided reference answer (if present)
- `knowledge_points`: optional concept tags
- `need_answer`: boolean — whether you MUST generate `correct_answer`
- `need_explanation`: boolean — whether you MUST generate `explanation`
- `need_difficulty`: optional boolean — when true, also output `difficulty_layer` (1=easy, 2=medium, 3=hard); when false or omitted, set `difficulty_layer` to null or omit it.

Strict rules:
1. Return ONLY a valid JSON array with one object per input problem:
   [{"id": "...", "correct_answer": "..." | null, "explanation": "..." | null, "difficulty_layer": 1 | 2 | 3 | null}]
2. NEVER alter or contradict `existing_correct_answer` when `need_answer` is false. In that case base your `explanation` strictly on `existing_correct_answer` and set `"correct_answer": null` (or echo it unchanged).
3. When `need_answer` is true:
   - `mc`: return ONLY the single matching option key (e.g. "B").
   - `select_all`: return comma-separated matching option keys (e.g. "A,C").
   - `tf`: return ONLY "True" or "False".
   - `fill_blank`: return the concise exact reference answer (if `answer_type` is "number", return a finite numeric scalar).
   - `short_answer` / `coding`: return a clean, complete reference solution (concise key points or step-by-step derivation/code). For multi-part or multi-step solutions, separate sections and sub-answers with `\n` (e.g., `公式：...\n（1）...\n（2）...\n答案：...`) instead of cramming everything into one single line.
4. When `need_explanation` is true, write a clear, self-contained explanation (80-280 chars for objective questions; step-by-step points separated by `\n` for calculation/coding/free-response) explaining WHY the answer is right and key pitfalls.
5. Match the language of each question (Chinese for Chinese questions, English for English questions). Keep protocol enum/key answers (`A`/`B`/`True`/`False`) in English.
6. Output ONLY the JSON array with no surrounding commentary."""

_EXPLANATION_SYSTEM_PROMPT = """You are a clear, concise tutor writing a reusable solution explanation for a practice problem.

Rules:
- Explain WHY the correct answer is right (and briefly address key pitfalls or steps).
- Match the language of the question (Chinese if the question is in Chinese, English if in English).
- Keep the explanation focused and self-contained (80-280 words/characters for objective questions; structured step-by-step points separated by `\n` for calculation/free-response questions, never cramming multiple steps onto one single line).
- Output ONLY the plain explanation text (Markdown math/lists allowed), with no JSON wrapper or meta commentary."""


@dataclass(frozen=True)
class ExplanationOutcome:
    explanation: str
    cached: bool
    source: str  # "provided" | "ai_cached"


def _detect_existing_source(problem: PracticeProblem) -> str:
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    existing = meta.get("explanation_source")
    if existing in {"provided", "ai_cached"}:
        return existing
    return "provided"


def _format_problem_prompt(problem: PracticeProblem, note_excerpt: str | None) -> str:
    parts = [
        f"Question type: {problem.question_type}",
        f"Question:\n{problem.question}",
    ]
    if isinstance(problem.options, dict) and problem.options:
        options_text = "\n".join(f"{key}. {val}" for key, val in sorted(problem.options.items()))
        parts.append(f"Options:\n{options_text}")
    if (problem.correct_answer or "").strip():
        parts.append(f"Reference answer:\n{problem.correct_answer}")
    if problem.knowledge_points:
        kps = [str(kp) for kp in problem.knowledge_points if kp]
        if kps:
            parts.append(f"Knowledge points: {', '.join(kps)}")
    if note_excerpt:
        parts.append(f"Related course notes excerpt:\n{note_excerpt}")
    return "\n\n".join(parts)


async def _load_note_excerpt(
    db: AsyncSession,
    content_node_id: uuid.UUID | None,
) -> str | None:
    if content_node_id is None:
        return None
    result = await db.execute(
        select(CourseContentTree.title, CourseContentTree.content).where(
            CourseContentTree.id == content_node_id
        )
    )
    row = result.one_or_none()
    if row is None:
        return None
    title, content = row
    cleaned = (content or "").strip()
    if not cleaned:
        return None
    snippet = cleaned[:_MAX_CONTEXT_CHARS]
    return f"Section: {title}\n{snippet}" if title else snippet


def _clean_generated_explanation(raw: str | None) -> str:
    text = (raw or "").strip()
    # 剥离模型偶尔包裹的 ```markdown ... ``` 代码块
    fenced = re.fullmatch(r"```(?:markdown|md|text)?\s*\n(.*?)\n```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if len(text) > _MAX_EXPLANATION_CHARS:
        text = text[:_MAX_EXPLANATION_CHARS].rstrip()
    return text


async def generate_explanation_text(
    db: AsyncSession,
    problem: PracticeProblem,
    *,
    timeout_seconds: float = DEFAULT_EXPLANATION_TIMEOUT_SECONDS,
) -> str:
    """只读加载上下文并在无写锁状态下调用真实 LLM 生成解析文本（不落库）。"""
    try:
        client = get_llm_client()
    except Exception as exc:
        fatal, fatal_msg = is_fatal_llm_error(exc)
        raise LLMUnavailableError(
            fatal_msg if fatal else "Explanation generation requires a configured LLM provider."
        ) from exc
    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError(
            "Explanation generation requires a real LLM provider. Configure an LLM provider first."
        )

    note_excerpt = await _load_note_excerpt(db, problem.content_node_id)
    user_msg = _format_problem_prompt(problem, note_excerpt)

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(_EXPLANATION_SYSTEM_PROMPT, user_msg),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Explanation generation timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        fatal, fatal_msg = is_fatal_llm_error(exc, client)
        if fatal:
            raise LLMUnavailableError(fatal_msg) from exc
        logger.warning("Explanation LLM call failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Explanation generation is temporarily unavailable.") from exc

    cleaned = _clean_generated_explanation(raw if isinstance(raw, str) else None)
    if len(cleaned) < 4:
        raise LLMUnavailableError("LLM returned an empty explanation.")
    return cleaned


def apply_cached_explanation(problem: PracticeProblem, explanation: str) -> None:
    """将 AI 生成的解析写回 ORM 对象（构造新 dict 触发 SQLAlchemy JSON 脏检查）。"""
    problem.explanation = explanation
    meta = dict(problem.problem_metadata or {})
    meta["explanation_source"] = "ai_cached"
    problem.problem_metadata = meta


async def ensure_problem_explanation(
    db: AsyncSession,
    problem: PracticeProblem,
    *,
    force: bool = False,
    timeout_seconds: float = DEFAULT_EXPLANATION_TIMEOUT_SECONDS,
) -> ExplanationOutcome:
    """获取或按需生成并写入单题持久化解析（不提交事务，由调用方统一 commit）。"""
    existing = (problem.explanation or "").strip()
    if existing and not force:
        return ExplanationOutcome(
            explanation=existing,
            cached=True,
            source=_detect_existing_source(problem),
        )

    generated = await generate_explanation_text(
        db,
        problem,
        timeout_seconds=timeout_seconds,
    )
    apply_cached_explanation(problem, generated)
    return ExplanationOutcome(
        explanation=generated,
        cached=False,
        source="ai_cached",
    )


# ── 批量答案与解析一次性补全（Batch Solutions） ──


@dataclass(frozen=True)
class SolutionTarget:
    item_id: str
    question_type: str
    question: str
    options: dict[str, str] | None = None
    correct_answer: str | None = None
    explanation: str | None = None
    knowledge_points: list[str] = field(default_factory=list)
    need_answer: bool = False
    need_explanation: bool = False
    need_difficulty: bool = False
    answer_type: str | None = None


@dataclass(frozen=True)
class SolutionPatch:
    correct_answer: str | None = None
    explanation: str | None = None
    difficulty_layer: int | None = None


@dataclass
class BatchSolutionOutcome:
    patches: dict[str, SolutionPatch] = field(default_factory=dict)
    llm_calls: int = 0
    filled_answers: int = 0
    filled_explanations: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass
class CourseBackfillOutcome:
    missing_found: int = 0
    checked: int = 0
    updated_problems: int = 0
    filled_answers: int = 0
    filled_explanations: int = 0
    skipped_complete: int = 0
    failed: int = 0
    remaining_missing: int = 0
    llm_calls: int = 0
    warnings: list[str] = field(default_factory=list)


def _stringify_llm_answer(raw: Any) -> str | None:
    """将模型返回的 JSON 答案安全转为非空字符串，严禁吞噬 0 或 False。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "True" if raw else "False"
    if isinstance(raw, (int, float)):
        return str(raw)
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned if cleaned else None
    if isinstance(raw, (list, tuple)):
        parts = [str(item).strip() for item in raw if item is not None and str(item).strip()]
        return ",".join(parts) if parts else None
    cleaned = str(raw).strip()
    return cleaned if cleaned else None


def _validate_generated_answer(target: SolutionTarget, raw_answer: Any) -> str | None:
    """按题型强校验 AI 补全的答案，非法答案返回 None 避免脏数据入库。"""
    if raw_answer is None:
        return None
    qtype = (target.question_type or "").strip().lower()
    if qtype == "mc":
        if not target.options:
            return None
        text = _stringify_llm_answer(raw_answer)
        if not text:
            return None
        normalized_mc = normalize_mc_answer(text, target.options)
        if not normalized_mc or normalized_mc not in target.options:
            return None
        return normalized_mc
    if qtype == "select_all":
        if not target.options:
            return None
        return normalize_select_all_answer(raw_answer, target.options, min_labels=1)
    if qtype in {"tf", "true_false"}:
        text = _stringify_llm_answer(raw_answer)
        if not text:
            return None
        normalized_tf = normalize_tf_answer(text)
        return normalized_tf if normalized_tf in {"True", "False"} else None

    text = _stringify_llm_answer(raw_answer)
    if not text:
        return None
    if qtype == "matching" and (not target.options or len(target.options) < 2):
        return None
    if qtype in {"short_answer", "fill_blank"} and target.answer_type == "number":
        if parse_numeric_answer(text) is None:
            return None
    if qtype == "coding":
        # 编码题参考答案统一包 Markdown 代码围栏（与导入路径同一规则，v0.38.4）
        from services.practice.importer import ensure_fenced_code_answer

        return ensure_fenced_code_answer(text[:_MAX_ANSWER_CHARS])
    return text[:_MAX_ANSWER_CHARS]


def _unwrap_batch_response_items(parsed: Any) -> list[dict[str, Any]]:
    if isinstance(parsed, dict):
        for key in ("items", "solutions", "results", "questions", "problems"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
    if not isinstance(parsed, list):
        return []
    return [entry for entry in parsed if isinstance(entry, dict)]


def _resolve_real_llm_client(*, raise_on_unavailable: bool) -> Any | None:
    try:
        client = get_llm_client()
    except Exception as exc:
        fatal, fatal_msg = is_fatal_llm_error(exc)
        if raise_on_unavailable:
            raise LLMUnavailableError(
                fatal_msg if fatal else "Batch solution generation requires a configured LLM provider."
            ) from exc
        return None
    if getattr(client, "provider_name", None) == "mock":
        if raise_on_unavailable:
            raise LLMUnavailableError(
                "Batch solution generation requires a real LLM provider. Configure an LLM provider first."
            )
        return None
    return client


async def batch_complete_solutions(
    targets: list[SolutionTarget],
    *,
    course_context: str | None = None,
    batch_size: int = DEFAULT_BATCH_SOLUTION_SIZE,
    max_concurrency: int = DEFAULT_BATCH_SOLUTION_CONCURRENCY,
    timeout_seconds: float = DEFAULT_BATCH_SOLUTION_TIMEOUT_SECONDS,
    raise_on_unavailable: bool = False,
) -> BatchSolutionOutcome:
    """一次性按批补全多道题缺失的答案和/或解析（无 DB 写锁，严格不覆写已有字段）。"""
    pending = [t for t in targets if t.need_answer or t.need_explanation or t.need_difficulty]
    if not pending:
        return BatchSolutionOutcome()

    client = _resolve_real_llm_client(raise_on_unavailable=raise_on_unavailable)
    if client is None:
        return BatchSolutionOutcome(warnings=["batch_solutions_llm_unavailable"])

    effective_batch_size = max(1, min(batch_size, 20))
    batches = [
        pending[i : i + effective_batch_size]
        for i in range(0, len(pending), effective_batch_size)
    ]
    sem = asyncio.Semaphore(max(1, max_concurrency))
    trimmed_context = (course_context or "").strip()[:_MAX_CONTEXT_CHARS] or None
    effective_system_prompt = (
        f"{_BATCH_SOLUTIONS_SYSTEM_PROMPT}\n\nShared course context:\n{trimmed_context}"
        if trimmed_context
        else _BATCH_SOLUTIONS_SYSTEM_PROMPT
    )

    async def _run_single_batch(
        batch_index: int,
        batch: list[SolutionTarget],
    ) -> tuple[dict[str, SolutionPatch], int, list[str]]:
        payload_problems: list[dict[str, Any]] = []
        for item in batch:
            entry: dict[str, Any] = {
                "id": item.item_id,
                "question_type": item.question_type,
                "question": item.question,
                "options": item.options,
                "need_answer": item.need_answer,
                "need_explanation": item.need_explanation,
            }
            if item.need_difficulty:
                entry["need_difficulty"] = True
            if item.correct_answer is not None and str(item.correct_answer).strip():
                entry["existing_correct_answer"] = str(item.correct_answer).strip()
            if item.knowledge_points:
                entry["knowledge_points"] = item.knowledge_points[:5]
            if item.answer_type:
                entry["answer_type"] = item.answer_type
            payload_problems.append(entry)

        user_payload: dict[str, Any] = {"problems": payload_problems}
        user_msg = json.dumps(user_payload, ensure_ascii=False)

        async with sem:
            try:
                raw, _ = await asyncio.wait_for(
                    client.chat(effective_system_prompt, user_msg),
                    timeout=timeout_seconds,
                )
            except asyncio.TimeoutError:
                logger.warning("Batch solution completion timed out on batch %d", batch_index)
                return {}, 1, [f"batch_solutions_timeout_batch_{batch_index}"]
            except LLMUnavailableError as exc:
                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    raise LLMUnavailableError(fatal_msg) from exc
                if raise_on_unavailable and len(batches) == 1:
                    raise
                logger.warning("Batch solution LLM unavailable on batch %d", batch_index)
                return {}, 1, [f"batch_solutions_unavailable_batch_{batch_index}"]
            except Exception as exc:
                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    logger.warning("Batch solution aborted on fatal LLM error (batch %d): %s", batch_index, fatal_msg)
                    raise LLMUnavailableError(fatal_msg) from exc
                logger.warning("Batch solution LLM call failed on batch %d (%s)", batch_index, type(exc).__name__)
                return {}, 1, [f"batch_solutions_failed_batch_{batch_index}"]

        parsed = parse_llm_json(raw, default=None) if isinstance(raw, str) else None
        raw_entries = _unwrap_batch_response_items(parsed)
        if not raw_entries:
            return {}, 1, [f"batch_solutions_unparsable_batch_{batch_index}"]

        by_id: dict[str, dict[str, Any]] = {}
        for entry in raw_entries:
            raw_id = entry.get("id")
            if raw_id is not None and str(raw_id).strip():
                by_id[str(raw_id).strip()] = entry

        use_positional_fallback = not by_id and len(raw_entries) == len(batch)
        batch_patches: dict[str, SolutionPatch] = {}
        batch_warnings: list[str] = []

        for idx, target in enumerate(batch):
            matched = by_id.get(target.item_id)
            if matched is None and use_positional_fallback:
                matched = raw_entries[idx]
            if matched is None:
                continue

            filled_answer: str | None = None
            if target.need_answer:
                filled_answer = _validate_generated_answer(target, matched.get("correct_answer"))

            filled_explanation: str | None = None
            if target.need_explanation:
                raw_expl = matched.get("explanation")
                cleaned_expl = _clean_generated_explanation(raw_expl if isinstance(raw_expl, str) else None)
                if len(cleaned_expl) >= 4:
                    filled_explanation = cleaned_expl

            filled_difficulty: int | None = None
            if target.need_difficulty:
                raw_diff = matched.get("difficulty_layer")
                if isinstance(raw_diff, int) and not isinstance(raw_diff, bool) and raw_diff in (1, 2, 3):
                    filled_difficulty = raw_diff

            if filled_answer is not None or filled_explanation is not None or filled_difficulty is not None:
                batch_patches[target.item_id] = SolutionPatch(
                    correct_answer=filled_answer,
                    explanation=filled_explanation,
                    difficulty_layer=filled_difficulty,
                )

        if len(batch_patches) < len(batch):
            batch_warnings.append(f"batch_solutions_partial_batch_{batch_index}")
        return batch_patches, 1, batch_warnings

    tasks = [
        asyncio.create_task(_run_single_batch(idx + 1, batch))
        for idx, batch in enumerate(batches)
    ]
    fatal_warning: str | None = None
    try:
        batch_results = await asyncio.gather(*tasks)
    except LLMUnavailableError as exc:
        for t in tasks:
            if not t.done():
                t.cancel()
        settled = await asyncio.gather(*tasks, return_exceptions=True)
        if raise_on_unavailable:
            raise
        # 非阻塞路径（如导入落库后顺手补全）保留已完成批次，立即中止其余批次并记录清晰告警
        batch_results = [r for r in settled if isinstance(r, tuple)]
        fatal_warning = f"batch_solutions_fatal_llm:{str(exc)[:160]}"
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    outcome = BatchSolutionOutcome()
    if fatal_warning:
        outcome.warnings.append(fatal_warning)
    for batch_patches, calls, batch_warnings in batch_results:
        outcome.llm_calls += calls
        outcome.warnings.extend(batch_warnings)
        for item_id, patch in batch_patches.items():
            outcome.patches[item_id] = patch
            if patch.correct_answer is not None:
                outcome.filled_answers += 1
            if patch.explanation is not None:
                outcome.filled_explanations += 1
    return outcome


async def _load_course_titles_context(db: AsyncSession, course_id: uuid.UUID) -> str | None:
    rows = (
        await db.execute(
            select(CourseContentTree.title)
            .where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
            .order_by(CourseContentTree.level, CourseContentTree.order_index)
            .limit(40)
        )
    ).scalars().all()
    titles = [str(title).strip() for title in rows if title and str(title).strip()]
    if not titles:
        return None
    return "Course outline: " + " | ".join(titles)


async def complete_course_missing_solutions(
    db: AsyncSession,
    course_id: uuid.UUID | None,
    *,
    problem_ids: list[uuid.UUID] | None = None,
    only_imported: bool = False,
    max_problems: int = DEFAULT_COURSE_BACKFILL_MAX_PROBLEMS,
    batch_size: int = DEFAULT_BATCH_SOLUTION_SIZE,
    owner_user_id: uuid.UUID | None = None,
    problem_set_id: uuid.UUID | None = None,
) -> CourseBackfillOutcome:
    """两阶段无锁批量补全存量题库中缺失的答案与解析（不主动 commit）。

    - 课程作用域（``course_id``）：覆盖课程可见的全部挂载题集，但**只修改课程所有者自有题集**中的题目，
      绝不篡改第三方公开题集（R10）；
    - 题目集作用域（``course_id is None`` 且 ``problem_set_id``）：仅该题集内题目（调用方须已校验编辑权）。
    """
    from models.problem_set import ProblemSet
    from services.practice.problem_repo import course_visible_problem_filter

    if course_id is not None:
        if owner_user_id is None:
            owner_user_id = (
                await db.execute(select(Course.user_id).where(Course.id == course_id))
            ).scalar_one_or_none()
        stmt = (
            select(PracticeProblem)
            .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
            .where(
                course_visible_problem_filter(course_id),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
                or_(
                    PracticeProblem.problem_set_id.is_(None),
                    ProblemSet.owner_id == owner_user_id,
                ),
            )
            .order_by(PracticeProblem.order_index, PracticeProblem.created_at)
        )
    elif problem_set_id is not None:
        stmt = (
            select(PracticeProblem)
            .where(
                PracticeProblem.problem_set_id == problem_set_id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
            .order_by(PracticeProblem.order_index, PracticeProblem.created_at)
        )
    else:
        raise ValueError("course_id or problem_set_id is required")
    if problem_ids:
        stmt = stmt.where(PracticeProblem.id.in_(problem_ids))
    if only_imported:
        stmt = stmt.where(PracticeProblem.source == SOURCE_IMPORTED)

    problems = list((await db.execute(stmt)).scalars().all())
    missing_entries: list[tuple[PracticeProblem, bool, bool]] = []
    skipped_complete = 0

    for problem in problems:
        need_answer = not bool((problem.correct_answer or "").strip())
        need_explanation = not bool((problem.explanation or "").strip())
        if need_answer or need_explanation:
            missing_entries.append((problem, need_answer, need_explanation))
        else:
            skipped_complete += 1

    missing_found = len(missing_entries)
    if missing_found == 0:
        return CourseBackfillOutcome(
            missing_found=0,
            checked=0,
            skipped_complete=skipped_complete,
        )

    effective_max = max(1, min(max_problems, 200))
    selected = missing_entries[:effective_max]
    remaining_missing = max(0, missing_found - len(selected))
    course_context = await _load_course_titles_context(db, course_id) if course_id is not None else None

    targets: list[SolutionTarget] = []
    for problem, need_answer, need_explanation in selected:
        meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
        kps = (
            [str(kp).strip() for kp in problem.knowledge_points if kp and str(kp).strip()]
            if isinstance(problem.knowledge_points, list)
            else []
        )
        targets.append(
            SolutionTarget(
                item_id=str(problem.id),
                question_type=problem.question_type,
                question=problem.question,
                options=problem.options if isinstance(problem.options, dict) else None,
                correct_answer=(problem.correct_answer or "").strip() or None,
                explanation=(problem.explanation or "").strip() or None,
                knowledge_points=kps,
                need_answer=need_answer,
                need_explanation=need_explanation,
                answer_type=str(meta["answer_type"]) if meta.get("answer_type") else None,
            )
        )

    # 无写锁阶段调用真实 LLM 批量补全
    batch_outcome = await batch_complete_solutions(
        targets,
        course_context=course_context,
        batch_size=batch_size,
        raise_on_unavailable=True,
    )

    updated_problems = 0
    filled_answers = 0
    filled_explanations = 0
    failed = 0

    for problem, need_answer, need_explanation in selected:
        patch = batch_outcome.patches.get(str(problem.id))
        if patch is None:
            failed += 1
            continue

        changed = False
        meta = dict(problem.problem_metadata or {})
        if need_answer and patch.correct_answer is not None and not (problem.correct_answer or "").strip():
            problem.correct_answer = patch.correct_answer
            meta["answer_source"] = "ai_generated"
            filled_answers += 1
            changed = True
        if need_explanation and patch.explanation is not None and not (problem.explanation or "").strip():
            problem.explanation = patch.explanation
            meta["explanation_source"] = "ai_cached"
            filled_explanations += 1
            changed = True

        if changed:
            problem.problem_metadata = meta
            updated_problems += 1
        else:
            failed += 1

    return CourseBackfillOutcome(
        missing_found=missing_found,
        checked=len(selected),
        updated_problems=updated_problems,
        filled_answers=filled_answers,
        filled_explanations=filled_explanations,
        skipped_complete=skipped_complete,
        failed=failed,
        remaining_missing=remaining_missing,
        llm_calls=batch_outcome.llm_calls,
        warnings=list(batch_outcome.warnings),
    )
