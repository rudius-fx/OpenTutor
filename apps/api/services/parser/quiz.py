from __future__ import annotations

"""Quiz extraction service.

Extracts practice problems from content using structured LLM output and writes
consistent problem metadata for downstream review, assessment, and mastery
tracking. The metadata schema is generic learning analytics, not domain-specific.
"""

from dataclasses import dataclass, field
import inspect
import json
import logging
import math
import re
from typing import Any
import uuid

from models.practice import PracticeProblem
from services.llm.router import get_llm_client
from services.practice.annotation import (
    UNGRADABLE_QUESTION_TYPES,
    build_practice_problem,
    build_question_dedupe_key,
    normalize_problem_annotation,
    normalize_question_options,
    parse_question_array,
    validate_question_payload,
)
from services.practice.explanation_service import SolutionTarget, batch_complete_solutions

logger = logging.getLogger(__name__)

# 6 canonical question types
QUESTION_TYPES = {
    "mc": "Multiple Choice — one correct answer from 4 options",
    "select_all": "Select All That Apply — multiple correct answers",
    "tf": "True/False — statement is true or false",
    "fill_blank": "Fill in the Blank — complete the sentence",
    "short_answer": "Written Response — short answer, calculation, derivation, or proof",
    "coding": "Coding — write code to solve a problem (LLM-graded, no execution)",
}

EXTRACTION_PROMPT = """You are an expert educator creating practice questions from learning materials.

Given the content below, design original, transfer-oriented practice questions grounded in its concepts. Follow these HARD constraints strictly:

1. Generate a balanced mix of gradable question types ONLY from: `mc` (multiple choice), `select_all` (multiple answers), `tf` (true/false), `fill_blank`, `short_answer` (written response, including quantitative/math/formula derivation and conceptual explanation), and `coding` (for programming/technical content). Keep any single `question_type` to at most 60% of the batch.
2. Strict in-scope constraint (NO out-of-syllabus drift): EVERY question's tested concept MUST be directly grounded in the provided source material. NEVER jump to unmentioned chapters, unrelated libraries, or prerequisite/advanced topics absent from the source.
3. Coverage self-check: Distribute questions across the distinct core concepts and sub-sections present in the provided source material rather than clustering multiple redundant questions on a single sentence. Before outputting JSON, verify every item maps cleanly to a concrete concept in the source.
4. Anti-parroting & transfer: Treat concrete examples, identifiers, and numbers in the source notes (such as a single struct/variable name like `date`/`today`) ONLY as teaching vehicles, NOT as the quiz stem itself. NEVER copy the source's concrete example names repeatedly across questions. For every scenario or code question, invent a FRESH equivalent domain/identifier (e.g. `Student`, `Point`, `Book`, `Rectangle`, `Node`) to test understanding, code-output tracing, syntax bug-spotting, and boundary traps.
5. Pitfall correction & adjacent extension boundary:
   - NEVER treat a syntax typo or conceptual mistake in rough source notes as correct; you may design a `tf` or `mc` bug-spotting question (marking flawed syntax as `"False"` / incorrect) and gently explain the standard rule in `explanation`.
   - You may include immediately adjacent practical nuances/pitfalls of the SAME topic (e.g. default zero-initialization of omitted designated fields, pointer arrow `->`, `typedef`, shallow copy with pointer members) and tag those notes with `[延伸]` (or `[Extension]` in English) inside `explanation`, while NEVER jumping to unrelated chapters.
6. For multiple choice (`mc`), always provide exactly 4 strictly distinct options (A, B, C, D — never duplicate option text).
7. Markdown formatting: wrap inline code/identifiers/syntax snippets in backticks (e.g. `` `struct Book` ``), wrap multi-line code in fenced blocks (e.g. ```c ... ```), and wrap mathematical formulas in `$...$` or `$$...$$`.
8. For EVERY question, include BOTH the exact `correct_answer` AND a complete, self-contained `explanation` in one shot (explain why the correct answer is right, key reasoning steps, and common pitfalls — never leave explanation empty or stubbed).
9. Generate 3-8 questions depending on content length and complexity.
10. For EACH question, anchor metadata to the source topic and follow exact validator mappings:
   - `knowledge_points`: 1-3 concise domain concept tags; put the source note's core concept FIRST (never only the fresh example's domain noun like "book management") so chapter auto-assignment stays anchored
   - `difficulty_layer` & valid `bloom_level` pairing:
     - Layer 1 (basic): `remember` | `understand` | `apply`
     - Layer 2 (standard application): `understand` | `apply` | `analyze`
     - Layer 3 (advanced/tricky transfer): `apply` | `analyze` | `evaluate` | `create`
   - `core_concept`: the main source-note concept being tested (anchored to the source topic)
   - `potential_traps`: specific misconceptions or pitfalls (empty list if none)
   - `layer_justification`: one short reason for the difficulty_layer choice
   - `skill_focus`: what ability is being tested (for example recall, comparison, derivation, interpretation, debugging)
   - `source_section`: the section title if obvious from context
11. Language rule: Match the primary language of the provided source material. When the source material is in Chinese (or another non-English language), write `question`, `options` text, `explanation`, `core_concept`, `potential_traps`, `layer_justification`, and `source_section` in that same language (keep technical terms/code identifiers as written in the source). Always keep protocol enum/key fields in English: `question_type`, `bloom_level`, `mc` option keys (`A`/`B`/`C`/`D`), and `tf` `correct_answer` (`"True"` or `"False"`).

Output ONLY a valid JSON array with this structure:
```json
[
  {
    "question_type": "mc",
    "question": "What is the primary purpose of...?",
    "options": {"A": "Option 1", "B": "Option 2", "C": "Option 3", "D": "Option 4"},
    "correct_answer": "B",
    "explanation": "Option B is correct because...",
    "knowledge_points": ["main idea", "related concept"],
    "difficulty_layer": 2,
    "problem_metadata": {
      "core_concept": "main idea",
      "bloom_level": "apply",
      "potential_traps": ["common confusion 1"],
      "layer_justification": "Requires applying the idea to a new example",
      "skill_focus": "application",
      "source_section": "Section title"
    }
  },
  {
    "question_type": "tf",
    "question": "The process of X always results in Y.",
    "options": null,
    "correct_answer": "False",
    "explanation": "This is false because...",
    "difficulty_layer": 1,
    "problem_metadata": {
      "core_concept": "X versus Y",
      "bloom_level": "understand",
      "potential_traps": [],
      "layer_justification": "Direct comprehension check",
      "skill_focus": "concept check",
      "source_section": "Section title"
    }
  },
  {
    "question_type": "short_answer",
    "question": "Explain the difference between X and Y.",
    "options": null,
    "correct_answer": "X differs from Y in that...",
    "explanation": "The key distinction is...",
    "difficulty_layer": 2,
    "problem_metadata": {
      "core_concept": "difference between X and Y",
      "bloom_level": "analyze",
      "potential_traps": ["mixing the definitions"],
      "layer_justification": "Requires comparison rather than recall",
      "skill_focus": "comparison",
      "source_section": "Section title"
    }
  },
  {
    "question_type": "fill_blank",
    "question": "The _____ algorithm is used for finding shortest paths.",
    "options": null,
    "correct_answer": "Dijkstra's",
    "explanation": "Dijkstra's algorithm...",
    "difficulty_layer": 1,
    "problem_metadata": {
      "core_concept": "shortest path algorithms",
      "bloom_level": "remember",
      "potential_traps": [],
      "layer_justification": "Direct recall of a named algorithm",
      "skill_focus": "recall",
      "source_section": "Section title"
    }
  },
  {
    "question_type": "coding",
    "question": "Write a Python function that returns the factorial of n using recursion.",
    "options": null,
    "correct_answer": "def factorial(n):\n    if n <= 1:\n        return 1\n    return n * factorial(n - 1)",
    "explanation": "The recursive case multiplies n by factorial(n-1), with the base case returning 1 when n <= 1.",
    "difficulty_layer": 2,
    "problem_metadata": {
      "core_concept": "recursion",
      "bloom_level": "apply",
      "potential_traps": ["forgetting the base case", "not handling n=0"],
      "layer_justification": "Requires translating a mathematical definition into working code",
      "skill_focus": "implementation",
      "source_section": "Section title"
    }
  }
]
```

IMPORTANT: Output ONLY the JSON array, no other text."""

_REPAIR_PROMPT = """You are repairing ONE invalid practice question so it can be safely saved.

Return ONLY one valid JSON object using the shared schema:
{
  "question_type": "...",
  "question": "...",
  "options": {"A": "...", "B": "...", "C": "...", "D": "..."} | null,
  "correct_answer": "...",
  "explanation": "...",
  "difficulty_layer": 1 | 2 | 3,
  "problem_metadata": {
    "core_concept": "...",
    "bloom_level": "remember|understand|apply|analyze|evaluate|create",
    "potential_traps": [],
    "layer_justification": "...",
    "skill_focus": "...",
    "source_section": "..."
  }
}

Rules:
- Fix only the validation issues called out below.
- Keep the question anchored to the topic of the provided source excerpt while preserving fresh transfer scenarios, standard correct syntax (do NOT revert valid corrections back to typos in the excerpt), and adjacent-topic `[延伸]` boundaries.
- For `mc`, provide exactly 4 distinct options and ensure `correct_answer` is one option label.
- For `tf`, use `True` or `False`.
- Always provide a non-empty `correct_answer` and `explanation`.
- Match the primary language of the provided source excerpt for natural-language fields (`question`, `options` text, `explanation`, `core_concept`, `potential_traps`, `layer_justification`, `source_section`) while keeping protocol enum/key values in English.
- Never add commentary outside the JSON object."""

_SHORT_CONTENT_THRESHOLD = 500
_MIN_VALID_QUESTIONS_SHORT = 1
_MIN_VALID_QUESTIONS_DEFAULT = 2
_MAX_NODE_ERRORS = 5
_QUESTION_TYPE_SHARE_CAP = 0.6
_QUESTION_TYPE_MIN_CAP = 2
_SIMILARITY_DUPLICATE_THRESHOLD = 0.85


@dataclass
class QuizNodeFailure:
    title: str
    reason: str
    node_id: str | None = None
    discarded_count: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "title": self.title,
            "reason": self.reason,
            "discarded_count": self.discarded_count,
            "errors": self.errors,
        }


@dataclass
class QuizExtractionOutcome:
    problems: list[PracticeProblem] = field(default_factory=list)
    validated_count: int = 0
    repaired_count: int = 0
    discarded_count: int = 0
    warnings: list[str] = field(default_factory=list)
    node_failures: list[QuizNodeFailure] = field(default_factory=list)

    def extend(self, other: "QuizExtractionOutcome") -> None:
        self.problems.extend(other.problems)
        self.validated_count += other.validated_count
        self.repaired_count += other.repaired_count
        self.discarded_count += other.discarded_count
        self.warnings.extend(other.warnings)
        self.node_failures.extend(other.node_failures)


@dataclass
class _PreparedQuestionBatch:
    questions: list[dict[str, Any]] = field(default_factory=list)
    repaired_count: int = 0
    discarded_count: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _normalize_problem_metadata(
    question: dict,
    *,
    title: str,
) -> tuple[int | None, dict]:
    normalized = normalize_problem_annotation(question, title=title, source="extracted")
    return normalized["difficulty_layer"], normalized["problem_metadata"]


_MODE_QUIZ_HINTS: dict[str, str] = {
    "exam_prep": "\n\nMode: EXAM PREP — Bias toward Layer 2-3 difficulty. Prefer application, debugging, and pitfall-transfer questions using fresh scenarios.",
    "maintenance": "\n\nMode: MAINTENANCE — Stay anchored to previously-covered core concepts (do not jump to unrelated chapters), while using fresh transfer scenarios rather than verbatim source examples.",
    "self_paced": "\n\nMode: SELF-PACED — Include deeper analytical and adjacent-concept transfer questions within the topic.",
    "course_following": "\n\nMode: COURSE FOLLOWING — Stay anchored to the provided topic and its immediately adjacent pitfalls/nuances (do not jump to unrelated chapters), while STILL inventing fresh transfer scenarios rather than parroting the source's literal examples.",
}

_DIFFICULTY_HINTS: dict[str, str] = {
    "easy": "\n\nDifficulty: EASY — Mostly Layer 1-2 questions. Focus on core definitions and basic checks.",
    "medium": "\n\nDifficulty: MEDIUM — Balanced Layer 1-3 mix. Emphasize applied understanding.",
    "hard": "\n\nDifficulty: HARD — Bias strongly toward Layer 2-3. Include tricky distractors and transfer scenarios.",
}


def _minimum_valid_questions(content: str) -> int:
    if len(content.strip()) <= _SHORT_CONTENT_THRESHOLD:
        return _MIN_VALID_QUESTIONS_SHORT
    return _MIN_VALID_QUESTIONS_DEFAULT


_CJK_SPAN_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]+")


def _question_token_set(text: str) -> set[str]:
    tokens: set[str] = set()
    for word in build_question_dedupe_key(text).split():
        for span in _CJK_SPAN_RE.findall(word):
            if len(span) >= 2:
                for idx in range(len(span) - 1):
                    tokens.add(span[idx : idx + 2])
            else:
                tokens.add(span)
        for non_cjk in _CJK_SPAN_RE.split(word):
            if len(non_cjk) >= 3:
                tokens.add(non_cjk)
    return tokens


def _questions_are_too_similar(first: str, second: str) -> bool:
    first_tokens = _question_token_set(first)
    second_tokens = _question_token_set(second)
    if not first_tokens or not second_tokens:
        return False
    union = first_tokens | second_tokens
    if not union:
        return False
    overlap = len(first_tokens & second_tokens) / len(union)
    return overlap >= _SIMILARITY_DUPLICATE_THRESHOLD


def _enforce_type_balance(
    questions: list[dict[str, Any]],
    *,
    title: str,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    if len(questions) < 3:
        return questions, 0, []

    max_per_type = max(_QUESTION_TYPE_MIN_CAP, math.ceil(len(questions) * _QUESTION_TYPE_SHARE_CAP))
    type_counts: dict[str, int] = {}
    kept: list[dict[str, Any]] = []
    warnings: list[str] = []
    discarded = 0

    for question in questions:
        question_type = str(question.get("question_type") or "mc")
        if type_counts.get(question_type, 0) >= max_per_type:
            discarded += 1
            warnings.append(
                f"Dropped extra {question_type} question in {title} to keep the quiz batch diverse."
            )
            continue
        type_counts[question_type] = type_counts.get(question_type, 0) + 1
        kept.append(question)

    return kept, discarded, warnings


async def _call_chat_zero_temp(client: Any, system_prompt: str, user_message: str) -> tuple[str, dict]:
    """以 temperature=0.0 调用 LLM 出题/修复接口，并兼容不接收 temperature 的测试替身。"""
    chat_fn = getattr(client, "chat", None)
    if chat_fn is not None:
        try:
            sig = inspect.signature(chat_fn)
            params = sig.parameters
            accepts_temp = "temperature" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts_temp = False
        if accepts_temp:
            return await chat_fn(system_prompt, user_message, temperature=0.0)
        return await chat_fn(system_prompt, user_message)
    return await client.extract(system_prompt, user_message)


async def _repair_question(
    *,
    client: Any,
    question: dict[str, Any],
    title: str,
    content: str,
    errors: list[str],
) -> dict[str, Any] | None:
    source_excerpt = content[:3000]
    user_msg = (
        f"Title: {title}\n\n"
        f"Validation errors:\n- " + "\n- ".join(errors[:6]) + "\n\n"
        f"Source excerpt:\n{source_excerpt}\n\n"
        f"Invalid question JSON:\n{question}"
    )
    try:
        repaired_raw, _ = await _call_chat_zero_temp(client, _REPAIR_PROMPT, user_msg)
    except (ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        logger.warning("Quiz repair call failed for %s: %s", title, exc)
        return None

    repaired_questions = parse_question_array(repaired_raw)
    if repaired_questions:
        return repaired_questions[0]
    return None


_BATCH_REPAIR_PROMPT = """You are batch-repairing invalid practice questions so they can be safely saved in ONE pass.

Input: A JSON object containing `title`, `source_excerpt`, and `invalid_questions` (each entry has `id`, `errors`, and `question`).

Return ONLY a valid JSON array where each object preserves its `id` and uses the shared question schema:
[
  {
    "id": 0,
    "question_type": "...",
    "question": "...",
    "options": {"A": "...", "B": "...", "C": "...", "D": "..."} | null,
    "correct_answer": "...",
    "explanation": "...",
    "knowledge_points": ["..."],
    "difficulty_layer": 1 | 2 | 3,
    "problem_metadata": {
      "core_concept": "...",
      "bloom_level": "remember|understand|apply|analyze|evaluate|create",
      "potential_traps": [],
      "layer_justification": "...",
      "skill_focus": "...",
      "source_section": "..."
    }
  }
]

Rules:
- Fix ONLY the validation issues listed in `errors` for each item and preserve its `id`.
- Keep every question anchored to the topic of `source_excerpt` while preserving fresh transfer scenarios, standard correct syntax (do NOT revert valid corrections back to typos in the excerpt), and adjacent-topic `[延伸]` boundaries.
- For `mc`, provide exactly 4 distinct options and ensure `correct_answer` matches one option key.
- For `tf`, use `"True"` or `"False"`.
- Always provide a non-empty `correct_answer` and an informative, self-contained `explanation` (>= 12 chars).
- Match the primary language of the provided source excerpt for natural-language fields while keeping protocol enum/key values in English.
- Output ONLY the JSON array with no surrounding commentary."""


async def _repair_questions_batch(
    *,
    client: Any,
    invalid_entries: list[tuple[int, dict[str, Any], list[str]]],
    title: str,
    content: str,
) -> tuple[dict[int, dict[str, Any]], list[str]]:
    """一次性批量修复同批校验失败的题目，避免逐题串行调用 LLM。"""
    if not invalid_entries or client is None:
        return {}, []

    payload = {
        "title": title,
        "source_excerpt": content[:3000],
        "invalid_questions": [
            {
                "id": entry_idx,
                "errors": errors[:6],
                "question": question,
            }
            for entry_idx, question, errors in invalid_entries
        ],
    }
    user_msg = json.dumps(payload, ensure_ascii=False)
    try:
        repaired_raw, _ = await _call_chat_zero_temp(client, _BATCH_REPAIR_PROMPT, user_msg)
    except (ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        logger.warning("Batch quiz repair call failed for %s: %s", title, exc)
        return {}, [f"{title}: batch quiz repair failed."]
    except Exception as exc:
        logger.warning("Unexpected batch quiz repair failure for %s (%s)", title, type(exc).__name__)
        return {}, [f"{title}: batch quiz repair failed."]

    repaired_list = parse_question_array(repaired_raw)
    if not repaired_list:
        return {}, [f"{title}: batch quiz repair returned no parsable questions."]

    expected_ids = {entry_idx for entry_idx, _, _ in invalid_entries}
    mapped: dict[int, dict[str, Any]] = {}
    for item in repaired_list:
        raw_id = item.get("id")
        if isinstance(raw_id, int) and raw_id in expected_ids:
            mapped[raw_id] = item
        elif isinstance(raw_id, str) and raw_id.strip().isdigit():
            parsed_id = int(raw_id.strip())
            if parsed_id in expected_ids:
                mapped[parsed_id] = item

    # 模型未返回 id 且数量与待修复数完全一致时按顺序兜底映射
    if not mapped and len(repaired_list) == len(invalid_entries):
        for (entry_idx, _, _), item in zip(invalid_entries, repaired_list):
            mapped[entry_idx] = item

    return mapped, []


async def _prepare_question_batch(
    *,
    questions: list[dict[str, Any]],
    title: str,
    content: str,
    client: Any,
    allow_repair: bool,
) -> _PreparedQuestionBatch:
    prepared = _PreparedQuestionBatch()
    seen_questions: set[str] = set()

    # 第一阶段：全量初检，保序收集通过项与待修复项
    slot_results: list[tuple[dict[str, Any] | None, list[str], bool]] = []
    invalid_entries: list[tuple[int, dict[str, Any], list[str]]] = []

    for idx, question in enumerate(questions):
        validation = validate_question_payload(question, title=title, source="extracted")
        normalized = validation.question
        errors = list(validation.errors)
        if errors or normalized is None:
            slot_results.append((None, errors, False))
            invalid_entries.append((idx, question, errors))
        else:
            slot_results.append((normalized, [], False))

    # 第二阶段：存在不合格项时仅发起 1 次批量修复调用（不再逐题循环）
    if invalid_entries and allow_repair and client is not None:
        repaired_map, repair_warnings = await _repair_questions_batch(
            client=client,
            invalid_entries=invalid_entries,
            title=title,
            content=content,
        )
        prepared.warnings.extend(repair_warnings)
        for idx, _, original_errors in invalid_entries:
            repaired_question = repaired_map.get(idx)
            if repaired_question is None:
                continue
            repaired_validation = validate_question_payload(
                repaired_question,
                title=title,
                source="extracted",
            )
            repaired_errors = list(repaired_validation.errors)
            if not repaired_errors and repaired_validation.question is not None:
                slot_results[idx] = (repaired_validation.question, [], True)
            else:
                slot_results[idx] = (None, repaired_errors or original_errors, False)

    # 第三阶段：按原顺序汇总、去重与题型均衡
    for normalized, errors, repaired in slot_results:
        if errors or normalized is None:
            prepared.discarded_count += 1
            prepared.errors.append("; ".join(errors[:3]) if errors else "question: validation failed")
            continue

        dedupe_key = build_question_dedupe_key(normalized["question"])
        if dedupe_key in seen_questions:
            prepared.discarded_count += 1
            prepared.warnings.append(f"Dropped duplicate question in {title}.")
            continue
        if any(
            existing.get("question_type") == normalized["question_type"]
            and _questions_are_too_similar(existing["question"], normalized["question"])
            for existing in prepared.questions
        ):
            prepared.discarded_count += 1
            prepared.warnings.append(f"Dropped near-duplicate question in {title}.")
            continue

        seen_questions.add(dedupe_key)
        prepared.questions.append(normalized)
        if repaired:
            prepared.repaired_count += 1

    prepared.questions, type_balance_discards, type_balance_warnings = _enforce_type_balance(
        prepared.questions,
        title=title,
    )
    prepared.discarded_count += type_balance_discards
    prepared.warnings.extend(type_balance_warnings)
    return prepared


async def prepare_generated_questions(
    *,
    raw_content: str,
    title: str,
    auto_complete_solutions: bool = False,
) -> _PreparedQuestionBatch:
    """Validate a raw assistant quiz payload before saving a generated set."""
    questions = parse_question_array(raw_content)
    if not questions:
        return _PreparedQuestionBatch(errors=["payload: no valid question array found"])

    working_questions: list[dict[str, Any]] = [dict(q) for q in questions]
    answer_provided_flags: list[bool] = []
    explanation_provided_flags: list[bool] = []
    completion_targets: list[SolutionTarget] = []

    for idx, q in enumerate(working_questions):
        qtype = str(q.get("question_type") or "mc").strip().lower()
        stem = str(q.get("question") or "").strip()
        raw_ans = q.get("correct_answer")
        has_answer = raw_ans is not None and bool(str(raw_ans).strip())
        raw_expl = q.get("explanation")
        cleaned_expl = str(raw_expl).strip() if raw_expl is not None else ""
        has_explanation = len(cleaned_expl) >= 6
        answer_provided_flags.append(has_answer)
        explanation_provided_flags.append(has_explanation)

        if not auto_complete_solutions:
            continue
        if qtype in UNGRADABLE_QUESTION_TYPES or len(stem) < 8:
            continue
        options = normalize_question_options(q.get("options"))
        if qtype == "mc" and (not options or len(options) != 4):
            continue
        if qtype == "select_all" and (not options or len(options) < 4):
            continue
        if qtype == "matching" and (not options or len(options) < 2):
            continue
        if has_answer and has_explanation:
            continue

        meta = q.get("problem_metadata") if isinstance(q.get("problem_metadata"), dict) else {}
        raw_kps = q.get("knowledge_points")
        kps = [str(k).strip() for k in raw_kps if k and str(k).strip()] if isinstance(raw_kps, list) else []
        completion_targets.append(
            SolutionTarget(
                item_id=str(idx),
                question_type=qtype,
                question=stem,
                options=options,
                correct_answer=str(raw_ans).strip() if has_answer else None,
                explanation=cleaned_expl or None,
                knowledge_points=kps,
                need_answer=not has_answer,
                need_explanation=not has_explanation,
                answer_type=str(meta["answer_type"]) if meta.get("answer_type") else None,
            )
        )

    completion_warnings: list[str] = []
    if auto_complete_solutions and completion_targets:
        outcome = await batch_complete_solutions(
            completion_targets,
            course_context=f"Section: {title}",
            raise_on_unavailable=False,
        )
        completion_warnings.extend(outcome.warnings)
        for idx, q in enumerate(working_questions):
            patch = outcome.patches.get(str(idx))
            if patch is None:
                continue
            if not answer_provided_flags[idx] and patch.correct_answer is not None:
                q["correct_answer"] = patch.correct_answer
            if not explanation_provided_flags[idx] and patch.explanation is not None:
                q["explanation"] = patch.explanation

    prepared = _PreparedQuestionBatch(warnings=completion_warnings)
    seen_questions: set[str] = set()
    for idx, question in enumerate(working_questions):
        extra_meta = {
            "answer_source": "ai_generated",
            "explanation_source": "ai_cached",
        }
        validation = validate_question_payload(
            question,
            title=title,
            source="generated",
            extra_metadata=extra_meta,
        )
        normalized = validation.question
        if validation.errors or normalized is None:
            prepared.discarded_count += 1
            prepared.errors.append("; ".join(validation.errors[:3]) if validation.errors else "question: validation failed")
            continue

        dedupe_key = build_question_dedupe_key(normalized["question"])
        if dedupe_key in seen_questions:
            prepared.discarded_count += 1
            prepared.warnings.append(f"Dropped duplicate generated question in {title}.")
            continue
        if any(
            existing.get("question_type") == normalized["question_type"]
            and _questions_are_too_similar(existing["question"], normalized["question"])
            for existing in prepared.questions
        ):
            prepared.discarded_count += 1
            prepared.warnings.append(f"Dropped near-duplicate generated question in {title}.")
            continue

        seen_questions.add(dedupe_key)
        prepared.questions.append(normalized)

    prepared.questions, type_balance_discards, type_balance_warnings = _enforce_type_balance(
        prepared.questions,
        title=title,
    )
    prepared.discarded_count += type_balance_discards
    prepared.warnings.extend(type_balance_warnings)
    return prepared


def _build_low_quality_failure(
    *,
    title: str,
    content_node_id: uuid.UUID | None,
    validated_count: int,
    required_count: int,
    discarded_count: int,
    errors: list[str],
) -> QuizNodeFailure:
    reason = (
        f"Only {validated_count} validated question(s) survived quality checks; "
        f"required at least {required_count} to save this node."
    )
    return QuizNodeFailure(
        node_id=str(content_node_id) if content_node_id else None,
        title=title,
        reason=reason,
        discarded_count=discarded_count,
        errors=errors[:_MAX_NODE_ERRORS],
    )


async def extract_questions(
    content: str,
    title: str,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = None,
    mode: str | None = None,
    difficulty: str | None = None,
    known_concepts: list[str] | None = None,
    problem_set_id: uuid.UUID | None = None,
) -> QuizExtractionOutcome:
    """Extract practice questions from content using LLM.

    Args:
        content: Text content to generate questions from
        title: Section title for context
        course_id: Course UUID
        content_node_id: Optional reference to content tree node
        mode: Learning mode hint for question generation style
        difficulty: Optional difficulty hint
        known_concepts: Optional canonical course concepts to anchor knowledge_points

    Returns:
        QuizExtractionOutcome with validated PracticeProblem objects and stats.
    """
    client = get_llm_client()

    user_msg = f"## {title}\n\n{content}"
    if mode and mode in _MODE_QUIZ_HINTS:
        user_msg += _MODE_QUIZ_HINTS[mode]
    if difficulty and difficulty in _DIFFICULTY_HINTS:
        user_msg += _DIFFICULTY_HINTS[difficulty]
    if known_concepts:
        from services.knowledge.problem_concept_aligner import format_known_concepts_prompt_hint

        user_msg += format_known_concepts_prompt_hint(known_concepts)

    response, _ = await _call_chat_zero_temp(
        client,
        EXTRACTION_PROMPT,
        user_msg,
    )

    questions = parse_question_array(response)
    if not questions:
        return QuizExtractionOutcome(
            warnings=[f"No parsable quiz questions were returned for {title}."],
            node_failures=[
                QuizNodeFailure(
                    node_id=str(content_node_id) if content_node_id else None,
                    title=title,
                    reason="LLM output did not contain a valid question array.",
                ),
            ],
        )

    prepared = await _prepare_question_batch(
        questions=questions,
        title=title,
        content=content,
        client=client,
        allow_repair=True,
    )

    validated_count = len(prepared.questions)
    minimum_valid = _minimum_valid_questions(content)
    if validated_count < minimum_valid:
        return QuizExtractionOutcome(
            validated_count=validated_count,
            repaired_count=prepared.repaired_count,
            discarded_count=prepared.discarded_count + validated_count,
            warnings=[
                f"{title}: discarded low-confidence quiz batch after validation ({validated_count}/{minimum_valid} usable questions).",
                *prepared.warnings,
            ],
            node_failures=[
                _build_low_quality_failure(
                    title=title,
                    content_node_id=content_node_id,
                    validated_count=validated_count,
                    required_count=minimum_valid,
                    discarded_count=prepared.discarded_count + validated_count,
                    errors=prepared.errors,
                ),
            ],
        )

    problems: list[PracticeProblem] = []
    for i, question in enumerate(prepared.questions):
        problem = build_practice_problem(
            course_id=course_id,
            problem_set_id=problem_set_id,
            content_node_id=content_node_id,
            title=title,
            question=question,
            order_index=i,
            source="extracted",
            extra_metadata={
                "answer_source": "ai_generated",
                "explanation_source": "ai_cached",
            },
        )
        problems.append(problem)

    return QuizExtractionOutcome(
        problems=problems,
        validated_count=validated_count,
        repaired_count=prepared.repaired_count,
        discarded_count=prepared.discarded_count,
        warnings=prepared.warnings,
    )


async def extract_all_questions(
    nodes: list[dict],
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID | None = None,
) -> list[PracticeProblem]:
    """Extract questions from all content tree nodes that have content."""
    all_problems = []
    for node in nodes:
        if node.get("content") and len(node["content"]) > 100:
            outcome = await extract_questions(
                node["content"],
                node["title"],
                course_id,
                content_node_id=node.get("id"),
                problem_set_id=problem_set_id,
            )
            all_problems.extend(outcome.problems)
    return all_problems


_CONCEPT_GAP_PROMPT = """你是一位严谨的课程出题专家。请严格围绕以下单个核心概念，按指定的难度层级与题量生成高质量测验题。

核心概念：{concept_name}
概念说明：{concept_description}

目标题量分布（严格遵守）：
{quota_lines}

出题要求：
1. 每道题必须精准考察「{concept_name}」，禁止照搬参考片段中的原变量名/原例子（请替换新场景与新标识符以检验迁移能力）。
2. 每道题必须同时提供 `question_type`（仅限 mc / tf / fill_blank / short_answer）、`question`、`options`（仅 mc 需填 {{"A": "...", "B": "...", "C": "...", "D": "..."}}，其他题型填 null）、`correct_answer`、`explanation`（简洁清晰解析）、`difficulty_layer`（1=基础概念记忆，2=标准应用，3=边界/易错陷阱）。
3. 保持与参考笔记一致的语言，严格只输出合法 JSON 数组，不要输出任何额外说明。

参考笔记上下文：
{context_excerpt}"""


async def generate_concept_questions(
    *,
    concept_name: str,
    concept_description: str | None,
    context_excerpt: str,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None,
    missing_by_difficulty: dict[str, int],
    llm_client=None,
    target_question_type: str | None = None,
    bank_status: str = "staging",
    source_label: str | None = None,
    attach_concept_tag: bool = True,
    problem_set_id: uuid.UUID | None = None,
) -> tuple[list[PracticeProblem], list[str]]:
    """D16 / v0.17.0 专用精准缺口出题器（不改动既有 extract_questions 契约，调用时不持有 DB 写锁）。"""
    quotas: dict[int, int] = {}
    for k in ("1", "2", "3"):
        n = int(missing_by_difficulty.get(k, 0) or 0)
        if n > 0:
            quotas[int(k)] = min(n, 15)
    if not quotas:
        return [], []

    warnings: list[str] = []
    client = llm_client or get_llm_client("standard")
    if client.__class__.__name__.startswith("Mock"):
        return [], ["llm_unavailable_for_concept_gap_generation"]

    level_desc = {
        1: "1 级（基础概念与定义）",
        2: "2 级（标准应用与常规分析）",
        3: "3 级（边界条件、易错陷阱与综合辨析）",
    }
    quota_lines = "\n".join(f"- {level_desc[lvl]}：{cnt} 道" for lvl, cnt in sorted(quotas.items()))
    prompt = _CONCEPT_GAP_PROMPT.format(
        concept_name=concept_name,
        concept_description=(concept_description or "无补充说明")[:300],
        quota_lines=quota_lines,
        context_excerpt=(context_excerpt or concept_name)[:3000],
    )
    cleaned_qtype = (target_question_type or "").strip() or None
    if cleaned_qtype:
        _QTYPE_FORMAT_HINTS = {
            "fill_blank": (
                "【填空题格式硬性要求】：每道题的 `question` 题干中**必须包含至少一处明确的空白占位符 `______`**"
                "（例如在核心概念陈述句中挖空，或在代码片段中用 `______` 挖掉关键运算符/关键字/表达式），"
                "`correct_answer` 为填入空白处的精确短答案；**严禁**写成“阅读下列程序写出输出结果”或无空白占位符的问答题。"
            ),
            "mc": "【单选题格式要求】：提供严格 4 个互不重复的选项（A/B/C/D），`correct_answer` 为单个正确选项字母。",
            "select_all": "【多选题格式要求】：提供至少 4 个互不重复的选项（A/B/C/D），至少 2 个正确答案，`correct_answer` 用英文逗号分隔（如 `A,C`）。",
            "tf": "【判断题格式要求】：题干必须是明确的陈述句，`options` 填 null，`correct_answer` 严格填 `True` 或 `False`。",
            "short_answer": "【简答题格式要求】：题干为开放性简答/分析/程序输出问题，`options` 填 null，`correct_answer` 给出精炼参考答案要点。",
            "calculation": "【计算题格式要求】：题干给出明确已知条件与求解目标，`options` 填 null，`correct_answer` 给出关键推导步骤与最终数值/表达式。",
            "coding": "【编程题格式要求】：题干明确输入输出或函数签名要求，`options` 填 null，`correct_answer` 给出标准参考代码。",
        }
        extra_hint = _QTYPE_FORMAT_HINTS.get(cleaned_qtype, "")
        prompt += (
            f"\n\n【强制题型约束】：本次生成的每一道题的 `question_type` 必须严格等于 `{cleaned_qtype}`，"
            f"不得生成其他题型。{extra_hint}"
        )

    try:
        chat_fn = getattr(client, "chat", None)
        use_chat_zero_temp = False
        if chat_fn is not None:
            try:
                params = inspect.signature(chat_fn).parameters
                use_chat_zero_temp = "temperature" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                use_chat_zero_temp = False
        sys_msg = "You are a precise curriculum quiz author. Output a valid JSON array only."
        if use_chat_zero_temp:
            raw, _ = await _call_chat_zero_temp(client, sys_msg, prompt)
        else:
            raw, _ = await client.extract(sys_msg, prompt)
    except Exception as exc:
        logger.warning("Concept gap question generation failed for '%s': %s", concept_name, exc)
        return [], [f"concept_gap_generation_failed:{type(exc).__name__}"]

    parsed: list = []
    start = raw.find("[")
    end = raw.rfind("]") + 1
    if start >= 0 and end > start:
        try:
            loaded = json.loads(raw[start:end])
            if isinstance(loaded, list):
                parsed = loaded
        except json.JSONDecodeError:
            parsed = []
    if not parsed:
        return [], ["concept_gap_generation_empty_response"]

    # 按各难度层配额收集有效题（复用 validate_question_payload + build_practice_problem）
    created: list[PracticeProblem] = []
    remaining = dict(quotas)
    for item in parsed:
        if not isinstance(item, dict):
            continue
        raw_lvl = item.get("difficulty_layer")
        lvl = int(raw_lvl) if isinstance(raw_lvl, int) and raw_lvl in (1, 2, 3) else None
        if lvl is None or remaining.get(lvl, 0) <= 0:
            # 若模型未标明或超出该层配额，分配给仍有缺口的最低层
            open_lvls = [l for l in (1, 2, 3) if remaining.get(l, 0) > 0]
            if not open_lvls:
                break
            lvl = open_lvls[0]

        val = validate_question_payload(item, title=concept_name, difficulty_layer_default=lvl)
        if not val.is_valid or not val.question:
            continue
        q_dict = dict(val.question)
        if cleaned_qtype and q_dict.get("question_type") != cleaned_qtype:
            continue
        if cleaned_qtype == "fill_blank":
            q_text = str(q_dict.get("question") or "")
            if not re.search(r"_{2,}|（\s*）|\(\s*\)|\[\s*\]|【\s*】", q_text):
                continue
        q_dict["difficulty_layer"] = lvl
        kps_to_attach = [concept_name] if attach_concept_tag and concept_name else None
        if kps_to_attach:
            q_dict["knowledge_points"] = kps_to_attach
        extra_meta: dict[str, Any] = {
            "answer_source": "ai_generated",
            "explanation_source": "ai_cached",
            "bank_status": "in_bank" if bank_status == "in_bank" else "staging",
        }
        if attach_concept_tag and concept_name:
            extra_meta["generated_for_concept"] = concept_name
        if source_label:
            extra_meta["source_label"] = source_label
        prob = build_practice_problem(
            course_id=course_id,
            problem_set_id=problem_set_id,
            content_node_id=content_node_id,
            title=concept_name,
            question=q_dict,
            order_index=len(created),
            source="ai_generated",
            knowledge_points=kps_to_attach,
            difficulty_layer_default=lvl,
            extra_metadata=extra_meta,
        )
        if prob.id is None:
            prob.id = uuid.uuid4()
        created.append(prob)
        remaining[lvl] -= 1

    return created, warnings
