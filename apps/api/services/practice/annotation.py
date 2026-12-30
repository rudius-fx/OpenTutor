"""Shared practice problem annotation pipeline.

This module centralizes normalization of question metadata so every source of
`PracticeProblem` records follows the same contract:
- extracted questions from content
- diagnostic/derived questions
- future chat-generated practice questions
"""

from dataclasses import dataclass
import hashlib
import json
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError as PydanticValidationError

from models.practice import PracticeProblem
from services.practice.answers import parse_numeric_answer

VALID_QUESTION_TYPES = {
    "mc",
    "tf",
    "short_answer",
    "fill_blank",
    "select_all",
    "coding",
}

# v0.38.0：原 free_response 已归并至 short_answer（「解答题」），无参考答案时进入 manual 自评，
# 不再存在完全无法提交的死题型。
UNGRADABLE_QUESTION_TYPES: frozenset[str] = frozenset()

VALID_BLOOM_LEVELS = {
    "remember",
    "understand",
    "apply",
    "analyze",
    "evaluate",
    "create",
}

_PLACEHOLDER_METADATA_VALUES = {
    "",
    "n/a",
    "na",
    "none",
    "null",
    "unknown",
    "general concept",
    "main concept",
    "main idea",
    "concept",
    "topic",
}

_DEFAULT_BLOOM_BY_TYPE = {
    "mc": "understand",
    "tf": "understand",
    "short_answer": "analyze",
    "fill_blank": "remember",
    "matching": "understand",
    "select_all": "analyze",
    "free_response": "apply",
    "calculation": "apply",
    "coding": "apply",
}

_DEFAULT_SKILL_BY_TYPE = {
    "mc": "concept check",
    "tf": "verification",
    "short_answer": "explanation",
    "fill_blank": "recall",
    "matching": "association",
    "select_all": "discrimination",
    "free_response": "application",
    "calculation": "calculation",
    "coding": "implementation",
}

_VALID_BLOOM_BY_DIFFICULTY = {
    1: {"remember", "understand", "apply"},
    2: {"understand", "apply", "analyze"},
    3: {"apply", "analyze", "evaluate", "create"},
}


_DEFAULT_BLOOM_BY_DIFFICULTY = {
    1: "understand",
    2: "apply",
    3: "analyze",
}


def _default_bloom_level(question_type: str, difficulty_layer: int | None = None) -> str:
    candidate = _DEFAULT_BLOOM_BY_TYPE.get(question_type, "understand")
    if difficulty_layer in _VALID_BLOOM_BY_DIFFICULTY:
        if candidate not in _VALID_BLOOM_BY_DIFFICULTY[difficulty_layer]:
            return _DEFAULT_BLOOM_BY_DIFFICULTY[difficulty_layer]
    return candidate


def _default_skill_focus(question_type: str) -> str:
    return _DEFAULT_SKILL_BY_TYPE.get(question_type, "understanding")


_VISUAL_MARK_TAG_RE = re.compile(r"</?mark>", re.IGNORECASE)


def strip_visual_mark_tags(text: str) -> str:
    """剥离文档视觉强调标记 <mark>...</mark>，防止泄漏到题干/选项/答案展示层。"""
    if "<mark" not in text.lower() and "</mark" not in text.lower():
        return text
    return _VISUAL_MARK_TAG_RE.sub("", text)


def _clean_string(value: Any) -> str:
    cleaned = strip_visual_mark_tags(str(value or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _clean_multiline(value: Any) -> str:
    """保留 Markdown/代码块多行换行的安全清洗（统一换行符、去行尾空白、折叠多余空行）。"""
    text = strip_visual_mark_tags(str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    joined = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", joined)


def _normalize_multiline_text(value: Any) -> str | None:
    candidate = _clean_multiline(value)
    return candidate or None


def _option_dedupe_fingerprint(text: str) -> str:
    """生成选项查重指纹：剥离首尾对称反引号并折叠空白，严格保留大小写与标点差异。"""
    cleaned = str(text or "").strip()
    if len(cleaned) >= 2 and cleaned.startswith("`") and cleaned.endswith("`"):
        inner = cleaned[1:-1].strip()
        if "`" not in inner:
            cleaned = inner
    return re.sub(r"\s+", " ", cleaned)


def _normalize_bloom_level(
    value: Any,
    question_type: str,
    difficulty_layer: int | None = None,
) -> str:
    candidate = _clean_string(value).lower()
    if candidate in VALID_BLOOM_LEVELS:
        return candidate
    return _default_bloom_level(question_type, difficulty_layer)


def _extract_named_concept(question_text: str) -> str:
    question_text = _clean_string(question_text)
    if not question_text:
        return ""
    match = re.search(
        r"(?:what is|what does|why does|how does|when does|which|explain|describe|compare|define)\s+(.+?)(?:\?|$)",
        question_text,
        re.IGNORECASE,
    )
    if not match:
        return ""
    candidate = re.sub(
        r"^(the|a|an)\s+",
        "",
        match.group(1),
        flags=re.IGNORECASE,
    )
    candidate = re.sub(
        r"^(why|how|whether|if|that)\s+",
        "",
        candidate,
        flags=re.IGNORECASE,
    )
    candidate = re.split(r"\b(?:for|in|when|while|using|during|before|after)\b", candidate, maxsplit=1)[0]
    return _clean_string(candidate).rstrip(":?.!")


def _normalize_core_concept(value: Any, *, title: str, question_text: str) -> str:
    candidate = _clean_string(value)
    lowered = candidate.lower()
    if lowered in _PLACEHOLDER_METADATA_VALUES or len(candidate) < 2:
        candidate = _extract_named_concept(question_text) or _clean_string(title)
    return candidate or _clean_string(title) or "Core concept"


def _normalize_source_section(value: Any, title: str) -> str:
    candidate = _clean_string(value)
    return candidate or _clean_string(title) or "Untitled section"


def _normalize_skill_focus(value: Any, question_type: str) -> str:
    candidate = _clean_string(value)
    return candidate or _default_skill_focus(question_type)


def _normalize_layer_justification(value: Any, difficulty_layer: int) -> str:
    candidate = _clean_string(value)
    if candidate:
        return candidate
    return f"Generated as layer {difficulty_layer} based on the cognitive demand of the question."


def _normalize_text_answer(value: Any) -> str | None:
    candidate = _clean_string(value)
    return candidate or None


def normalize_mc_answer(value: Any, options: dict[str, str] | None) -> str | None:
    if options is None:
        return _normalize_text_answer(value)

    candidate = _clean_string(value)
    if not candidate:
        return None

    labels = {key.upper(): key for key in options}
    normalized_candidate = candidate.upper()
    if normalized_candidate in labels:
        return labels[normalized_candidate]

    label_match = re.match(r"^([A-Z])\b", normalized_candidate)
    if label_match and label_match.group(1) in labels:
        return labels[label_match.group(1)]

    for key, option_text in options.items():
        if candidate.casefold() == option_text.casefold():
            return key
    return candidate


def normalize_select_all_answer(
    value: Any,
    options: dict[str, str] | None,
    *,
    min_labels: int = 1,
) -> str | None:
    """规范化多选题答案（支持逗号/顿号/斜杠/空格、连写如 'AC' 及列表），任一未知键均返回 None。"""
    if not options or value is None:
        return None

    key_lookup = {key.lower(): key for key in options}
    parts: list[str] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            cleaned = _clean_string(item)
            if cleaned:
                parts.append(cleaned)
    else:
        raw = _clean_string(value)
        if not raw:
            return None
        parts = [p.strip() for p in re.split(r"[,，/;；|、\s]+", raw) if p.strip()]
        if len(parts) == 1 and len(parts[0]) > 1 and all(ch.lower() in key_lookup for ch in parts[0]):
            parts = list(parts[0])

    resolved: list[str] = []
    for part in parts:
        matched = key_lookup.get(part.lower())
        if not matched:
            return None
        if matched not in resolved:
            resolved.append(matched)

    if len(resolved) < min_labels:
        return None
    return ",".join(resolved)


def _normalize_knowledge_points(raw: Any) -> list[str]:
    """清洗并去重考点标签列表，上限 8 项。"""
    if raw is None:
        return []
    if isinstance(raw, list):
        items = [_clean_string(x) for x in raw]
    elif isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[,，;；、|]+", raw) if part.strip()]
    else:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if not item:
            continue
        low = item.lower()
        if low not in seen:
            seen.add(low)
            result.append(item[:120])
    return result[:8]


def normalize_tf_answer(value: Any) -> str | None:
    candidate = _clean_string(value).lower()
    if candidate in {"true", "t", "yes", "正确", "对", "是", "真", "√", "✓"}:
        return "True"
    if candidate in {"false", "f", "no", "错误", "错", "否", "假", "×", "✗"}:
        return "False"
    return _normalize_text_answer(value)


# 向后兼容别名，避免破坏直接引用旧私有名的历史测试
_normalize_mc_answer = normalize_mc_answer
_normalize_tf_answer = normalize_tf_answer


_DEDUPE_FULLWIDTH_TRANS = str.maketrans(
    {
        "（": "(",
        "）": ")",
        "，": ",",
        "。": ".",
        "：": ":",
        "；": ";",
        "？": "?",
        "！": "!",
        "＋": "+",
        "－": "-",
        "＝": "=",
        "　": " ",
    }
)
_CJK_ADJACENT_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+|\s+(?=[\u4e00-\u9fff])")
_EMPTY_PAREN_SLOT_RE = re.compile(r"\(\s*\)")
_BLANK_UNDERSCORES_RE = re.compile(r"_{2,}")


def _normalize_text_for_dedupe(value: str | None) -> str:
    """统一中英文混排空格、全半角标点、空答题括号与下划线占位，供查重键与指纹共享。"""
    s = _clean_string(value).translate(_DEDUPE_FULLWIDTH_TRANS).lower()
    s = _EMPTY_PAREN_SLOT_RE.sub("", s)
    s = _BLANK_UNDERSCORES_RE.sub("_", s)
    s = _CJK_ADJACENT_SPACE_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def build_question_dedupe_key(question: str) -> str:
    """Build a stable Unicode/CJK-safe question key for duplicate detection."""
    norm = _normalize_text_for_dedupe(question)
    key = re.sub(r"[^\w]+|_", " ", norm, flags=re.UNICODE).strip()
    key = _CJK_ADJACENT_SPACE_RE.sub("", key)
    return re.sub(r"\s+", " ", key).strip()


class ProblemMetadataContract(BaseModel):
    answer_type: Literal["text", "number"] = "text"
    core_concept: str = Field(min_length=2)
    bloom_level: str
    potential_traps: list[str] = Field(default_factory=list)
    layer_justification: str = Field(min_length=3)
    skill_focus: str = Field(min_length=2)
    source_section: str = Field(min_length=1)
    question_type: str


class QuizQuestionContract(BaseModel):
    question_type: str
    question: str = Field(min_length=8)
    options: dict[str, str] | None = None
    correct_answer: str | None = None
    explanation: str | None = None
    difficulty_layer: int
    problem_metadata: ProblemMetadataContract


@dataclass
class QuizQuestionValidation:
    question: dict[str, Any] | None
    errors: list[str]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0 and self.question is not None


def normalize_question_options(value: Any) -> dict[str, str] | None:
    """Normalize legacy/mixed option payloads into a clean string map."""
    if value is None:
        return None

    if isinstance(value, dict):
        normalized_dict: dict[str, str] = {}
        for key, item in value.items():
            label = strip_visual_mark_tags(str(key or "")).strip()
            if not label or item is None:
                continue
            text = strip_visual_mark_tags(str(item)).strip()
            if not text:
                continue
            normalized_dict[label] = text
        return normalized_dict or None

    if isinstance(value, list):
        normalized_list: dict[str, str] = {}
        for index, item in enumerate(value):
            if item is None:
                continue
            text = strip_visual_mark_tags(str(item)).strip()
            if not text:
                continue
            key = chr(ord("A") + index) if index < 26 else str(index + 1)
            match = re.match(r"^([A-Z])\s*[:.)-]\s*(.+)$", text)
            if match:
                key = match.group(1)
                text = match.group(2).strip()
            if text:
                normalized_list[key] = text
        return normalized_list or None

    return None


def parse_question_array(text: str) -> list[dict[str, Any]]:
    """Extract a JSON array of question objects from raw LLM output."""
    def _normalize_question_payload(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            return [payload]
        return []

    from libs.text_utils import parse_llm_json

    parsed = parse_llm_json(text, default=[])
    return _normalize_question_payload(parsed)


def normalize_problem_annotation(
    question: dict[str, Any],
    *,
    title: str,
    source: str | None = None,
    difficulty_layer_default: int | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize question payload and metadata into a single contract."""
    from services.practice.question_types.registry import normalize_question_type

    raw_qtype = _clean_string(question.get("question_type") or "mc").lower() or "mc"
    question_type = normalize_question_type(raw_qtype)
    if question_type not in VALID_QUESTION_TYPES:
        question_type = "mc"

    raw_layer = question.get("difficulty_layer")
    try:
        difficulty_layer = int(raw_layer)
    except (TypeError, ValueError):
        difficulty_layer = difficulty_layer_default
    if difficulty_layer not in (1, 2, 3):
        difficulty_layer = 1 if question_type in {"tf", "fill_blank"} else 2

    metadata = question.get("problem_metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    traps = metadata.get("potential_traps")
    if not isinstance(traps, list):
        traps = []

    normalized_question = _clean_multiline(question.get("question"))
    normalized_options = normalize_question_options(question.get("options"))
    if question_type == "tf":
        normalized_answer = _normalize_tf_answer(question.get("correct_answer"))
    elif question_type == "mc":
        normalized_answer = _normalize_mc_answer(question.get("correct_answer"), normalized_options)
    elif question_type == "select_all":
        resolved_select = normalize_select_all_answer(
            question.get("correct_answer"),
            normalized_options,
            min_labels=1,
        )
        # 仅含单个正确选项的多选题自动归类为单选题（mc），避免后续校验报错
        if (
            resolved_select
            and "," not in resolved_select
            and normalized_options
            and resolved_select in normalized_options
        ):
            question_type = "mc"
            normalized_answer = resolved_select
        else:
            normalized_answer = resolved_select or _normalize_text_answer(question.get("correct_answer"))
    else:
        normalized_answer = _normalize_multiline_text(question.get("correct_answer"))

    # Numeric zero must survive normalization; never infer semantics from digits.
    if metadata.get("answer_type") == "number" and question.get("correct_answer") is not None:
        normalized_answer = _normalize_text_answer(str(question["correct_answer"]))

    normalized_metadata = {
        "core_concept": _normalize_core_concept(
            metadata.get("core_concept") or metadata.get("core_concept_preserved"),
            title=title,
            question_text=normalized_question,
        ),
        "bloom_level": _normalize_bloom_level(
            metadata.get("bloom_level"),
            question_type,
            difficulty_layer,
        ),
        "potential_traps": [str(item).strip() for item in traps if str(item).strip()],
        "layer_justification": _normalize_layer_justification(
            metadata.get("layer_justification"),
            difficulty_layer,
        ),
        "skill_focus": _normalize_skill_focus(metadata.get("skill_focus"), question_type),
        "source_section": _normalize_source_section(metadata.get("source_section"), title),
        "question_type": question_type,
    }
    if "answer_type" in metadata:
        normalized_metadata["answer_type"] = metadata["answer_type"]
    if metadata.get("answer_source") in {"provided", "ai_generated"}:
        normalized_metadata["answer_source"] = metadata["answer_source"]
    if metadata.get("explanation_source") in {"provided", "ai_cached"}:
        normalized_metadata["explanation_source"] = metadata["explanation_source"]
    if source:
        normalized_metadata["source_kind"] = source
    if extra_metadata:
        normalized_metadata.update(extra_metadata)

    normalized_kps = _normalize_knowledge_points(question.get("knowledge_points"))
    return {
        "question_type": question_type,
        "question": normalized_question,
        "options": normalized_options,
        "correct_answer": normalized_answer,
        "explanation": _normalize_multiline_text(question.get("explanation")),
        "difficulty_layer": difficulty_layer,
        "problem_metadata": normalized_metadata,
        "knowledge_points": normalized_kps or None,
    }


def validate_question_payload(
    question: dict[str, Any],
    *,
    title: str,
    source: str | None = None,
    difficulty_layer_default: int | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> QuizQuestionValidation:
    """Validate a quiz payload after normalization.

    Returns the normalized payload plus machine-actionable errors.
    """
    normalized = normalize_problem_annotation(
        question,
        title=title,
        source=source,
        difficulty_layer_default=difficulty_layer_default,
        extra_metadata=extra_metadata,
    )

    errors: list[str] = []
    try:
        QuizQuestionContract.model_validate(normalized)
    except PydanticValidationError as exc:
        for issue in exc.errors():
            loc = ".".join(str(part) for part in issue.get("loc", []))
            errors.append(f"{loc or 'question'}: {issue.get('msg', 'invalid value')}")

    question_type = normalized["question_type"]
    if question_type in UNGRADABLE_QUESTION_TYPES:
        errors.append(
            f"question_type: {question_type} needs rubric-based grading and is not supported yet"
        )
    options = normalized["options"]
    correct_answer = normalized["correct_answer"]
    explanation = normalized["explanation"]
    metadata = normalized["problem_metadata"]

    if metadata.get("answer_type") == "number":
        if question_type not in {"short_answer", "fill_blank"}:
            errors.append("problem_metadata.answer_type: number requires a short-answer or fill-blank question")
        if correct_answer is None or parse_numeric_answer(correct_answer) is None:
            errors.append("correct_answer: numeric grading requires a finite decimal or scientific scalar (up to 200 characters)")

    if normalized["difficulty_layer"] not in (1, 2, 3):
        errors.append("difficulty_layer: must be 1, 2, or 3")
    if metadata.get("bloom_level") not in VALID_BLOOM_LEVELS:
        errors.append("problem_metadata.bloom_level: must be a supported Bloom level")
    elif metadata.get("bloom_level") not in _VALID_BLOOM_BY_DIFFICULTY.get(normalized["difficulty_layer"], VALID_BLOOM_LEVELS):
        errors.append("problem_metadata.bloom_level: does not fit the selected difficulty_layer")

    if not explanation or len(explanation) < 6:
        errors.append("explanation: must be present and informative")

    if question_type == "mc":
        if not options or len(options) < 4:
            errors.append("options: multiple-choice questions require at least 4 options")
        else:
            if len({_option_dedupe_fingerprint(v) for v in options.values()}) < len(options):
                errors.append("options: all options must be distinct (duplicate option text detected)")
            if correct_answer not in options:
                errors.append("correct_answer: must match one of the multiple-choice option labels")
    elif question_type == "select_all":
        if not options or len(options) < 4:
            errors.append("options: select-all questions require at least 4 options")
        elif len({_option_dedupe_fingerprint(v) for v in options.values()}) < len(options):
            errors.append("options: all options must be distinct (duplicate option text detected)")
        labels = []
        if isinstance(correct_answer, str):
            labels = [item.strip().upper() for item in re.split(r"[,/;|]", correct_answer) if item.strip()]
        if len(labels) < 2:
            errors.append("correct_answer: select-all questions require at least 2 correct labels")
        elif options and any(label not in {key.upper() for key in options} for label in labels):
            errors.append("correct_answer: select-all labels must match the provided options")
    elif question_type == "tf":
        if correct_answer not in {"True", "False"}:
            errors.append("correct_answer: true/false questions must answer True or False")
    elif question_type == "matching":
        if not options or len(options) < 2:
            errors.append("options: matching questions require at least 2 pairs or prompts")
        if not correct_answer:
            errors.append("correct_answer: matching questions require an answer key")
    else:
        if not correct_answer:
            errors.append("correct_answer: must be present")

    return QuizQuestionValidation(
        question=normalized if not errors else normalized,
        errors=errors,
    )


def build_problem_content_fingerprint(
    question: str | None,
    options: Any = None,
) -> str:
    """生成题目内容（规范化题干 + 规范化选项）的稳定 32 位 SHA-256 指纹。

    跨模块公开函数，供跨集复制防重、多卷导入跨卷复用引用与跨册刷题去重共享。
    统一剥离中英文混排空格、全半角标点与空括号/下划线差异，避免排版差异绕过查重。
    """
    q_norm = _normalize_text_for_dedupe(question)
    norm_opts: dict[str, str] | None = None
    if isinstance(options, dict) and options:
        cleaned: dict[str, str] = {}
        for k, v in options.items():
            key = str(k).strip().upper()
            val = _normalize_text_for_dedupe(str(v or ""))
            if key:
                cleaned[key] = val
        if cleaned:
            norm_opts = dict(sorted(cleaned.items()))
    elif isinstance(options, list) and options:
        cleaned_list: dict[str, str] = {}
        for idx, item in enumerate(options):
            raw = _clean_string(item)
            if not raw:
                continue
            m = re.match(r"^([A-Za-z])[\.\、\)\:]\s*(.*)$", raw)
            if m:
                cleaned_list[m.group(1).upper()] = _normalize_text_for_dedupe(m.group(2))
            else:
                label = chr(ord("A") + idx) if idx < 26 else str(idx)
                cleaned_list[label] = _normalize_text_for_dedupe(raw)
        if cleaned_list:
            norm_opts = dict(sorted(cleaned_list.items()))
    payload = json.dumps(
        {"q": q_norm, "o": norm_opts},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def build_practice_problem(
    *,
    course_id: uuid.UUID | None = None,
    content_node_id: uuid.UUID | None = None,
    title: str,
    question: dict[str, Any],
    order_index: int = 0,
    source: str | None = None,
    knowledge_points: list[str] | None = None,
    parent_problem_id: uuid.UUID | None = None,
    is_diagnostic: bool = False,
    source_batch_id: uuid.UUID | None = None,
    source_version: int = 1,
    is_archived: bool = False,
    difficulty_layer_default: int | None = None,
    extra_metadata: dict[str, Any] | None = None,
    problem_set_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
) -> PracticeProblem:
    """Build a PracticeProblem using the shared annotation contract."""
    normalized = normalize_problem_annotation(
        question,
        title=title,
        source=source,
        difficulty_layer_default=difficulty_layer_default,
        extra_metadata=extra_metadata,
    )

    resolved_kps = knowledge_points if knowledge_points is not None else normalized.get("knowledge_points")

    # D15 统一建题收口：外部导入题默认 in_bank / exercise，其余 AI 题默认 staging / ai_generated
    from services.practice.source_policy import (
        is_imported_problem,
        normalize_source_priority,
    )

    merged_meta = dict(normalized["problem_metadata"] or {})
    if "source_priority" not in merged_meta or merged_meta.get("source_priority") is None:
        merged_meta["source_priority"] = normalize_source_priority(None, source=source)
    else:
        merged_meta["source_priority"] = normalize_source_priority(
            merged_meta.get("source_priority"), source=source,
        )
    if "bank_status" not in merged_meta or merged_meta.get("bank_status") not in ("in_bank", "staging"):
        merged_meta["bank_status"] = "in_bank" if is_imported_problem(source) else "staging"

    return PracticeProblem(
        course_id=course_id,
        problem_set_id=problem_set_id,
        section_id=section_id,
        content_node_id=content_node_id,
        question_type=normalized["question_type"],
        question=normalized["question"],
        options=normalized["options"],
        correct_answer=normalized["correct_answer"],
        explanation=normalized["explanation"],
        order_index=order_index,
        knowledge_points=resolved_kps or None,
        source=source,
        difficulty_layer=normalized["difficulty_layer"],
        problem_metadata=merged_meta,
        parent_problem_id=parent_problem_id,
        is_diagnostic=is_diagnostic,
        source_batch_id=source_batch_id,
        source_version=source_version,
        is_archived=is_archived,
    )
