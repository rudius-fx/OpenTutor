"""Similarity-based duplicate detection for imported questions.

The original importer dedupes by ``build_question_dedupe_key`` — an exact match
on the normalised question text. That breaks when the *same* file is parsed a
second time: the LLM's re-transcription drifts a little ("2分", full-width vs
half-width spaces, "在这里给出相应的输出。例如：" boilerplate lines, an added
question number, …), the exact key differs and the item is appended as a new
question.

2026-12-21 Java 期末题库 re-import: 21 of 225 questions came back with such
drift and were appended as duplicates, plus 1 question (Comparable) that had
been removed and genuinely came back.

Threshold measurement (all 2,440 active questions in production, 6 courses;
the 21 drifted duplicates from the Java re-import as positives):

* before normalising boilerplate, the lowest drifted duplicate scored 0.8996 —
  a distinct pair (46 vs 52, different code) scored 0.8912: no threshold works.
* after normalising markdown fences / boilerplate / score markers and
  punctuation, the drifted duplicates score 0.979–1.0, while the highest
  *distinct* pair that also has equal options and equal answers scores 0.958
  ("一台计算机…" vs "两台计算机…").
* ``SIMILARITY_THRESHOLD = 0.97`` is the midpoint of that gap: it catches all 21
  drifted duplicates and does not merge any of the distinct pairs we know of.

A pair is only considered a duplicate when **all** of these hold:

1. same ``question_type``
2. same normalised options (both empty counts as equal)
3. both have an answer, and the normalised answers are ≥ 0.9 similar
4. the normalised question text is ≥ ``SIMILARITY_THRESHOLD`` similar

Conditions 2–3 are what keeps questions that differ only by a number in the
text or by their choices ("10BASE-2" vs "10BASE-5", "intArr[0]" vs "intArr[10]")
apart — those still score ≥ 0.89 on the question text alone.
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

# Empirically chosen, see module docstring. 0.97 = midpoint of the measured
# gap [0.9583 highest distinct, 0.979 lowest drifted duplicate].
SIMILARITY_THRESHOLD = 0.97
ANSWER_SIMILARITY_THRESHOLD = 0.90
LENGTH_RATIO_FLOOR = 0.60

# When similarity falls below the threshold the pair is still *unmatched* — but
# an import-center re-parse can paraphrase a question so much that the ratio
# drops far below 0.97 (observed 0.84 / 0.82 / 0.57 for three duplicates).
# Those near-misses are handed to the LLM to decide (target + top candidates).
LLM_ADJUDICATION_FLOOR = 0.50
LLM_ADJUDICATION_TOP_K = 3

_BOILERPLATE_PATTERNS = (
    re.compile(r"在这里给出一组输入.{0,3}?例如[:：]?"),
    re.compile(r"在这里给出相应的输出.{0,3}?例如[:：]?"),
)
_CODE_FENCE_LANGUAGE = re.compile(r"```[a-zA-Z]*")
_NON_WORD = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_SCORE_MARKER = "2分"


def normalize_similarity_text(value: str | None) -> str:
    """Fold noise that the LLM is known to add or drop between two parses.

    NFKC + lower, drop markdown code-fence language tags, drop the two
    "在这里给出…例如：" boilerplate lines and the "2分" score marker, then keep
    only CJK + ASCII alphanumerics.
    """
    text = unicodedata.normalize("NFKC", value or "").lower()
    text = _CODE_FENCE_LANGUAGE.sub("", text)
    for pattern in _BOILERPLATE_PATTERNS:
        text = pattern.sub("", text)
    text = text.replace(_SCORE_MARKER, "")
    return _NON_WORD.sub("", text)


def options_signature(options: Any) -> str:
    """Normalised, order-independent option text.

    Accepts the dict shape used by ``PracticeProblem.options`` or a JSON string.
    """
    if not options:
        return ""
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except (ValueError, TypeError):
            return normalize_similarity_text(options)
    if not isinstance(options, dict) or not options:
        return ""
    return "|".join(
        f"{str(key).strip().upper()}:{normalize_similarity_text(str(value))}"
        for key, value in sorted(options.items(), key=lambda kv: str(kv[0]))
    )


@dataclass(frozen=True)
class DedupeCandidate:
    """The fields that similarity-based dedupe needs from one question."""

    question_type: str
    question: str
    options: str
    answer: str

    @classmethod
    def build(
        cls,
        *,
        question_type: str | None,
        question: str | None,
        options: Any,
        correct_answer: str | None,
    ) -> "DedupeCandidate":
        return cls(
            question_type=(question_type or "").strip().lower(),
            question=normalize_similarity_text(question),
            options=options_signature(options),
            answer=normalize_similarity_text(correct_answer),
        )


def is_probable_duplicate(
    item: DedupeCandidate,
    other: DedupeCandidate,
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    answer_threshold: float = ANSWER_SIMILARITY_THRESHOLD,
) -> bool:
    """True when ``item`` looks like a drifted copy of ``other``.

    See the module docstring for the four conditions and the measured
    threshold. Returns False whenever a condition cannot be checked (missing
    answer / empty question), i.e. it fails closed towards NOT merging.
    """
    if item.question_type != other.question_type:
        return False
    if item.options != other.options:
        return False
    if not item.answer or not other.answer:
        return False
    if not item.question or not other.question:
        return False

    shorter, longer = sorted((len(item.question), len(other.question)))
    if longer and shorter / longer < LENGTH_RATIO_FLOOR:
        return False

    question_matcher = difflib.SequenceMatcher(None, item.question, other.question)
    # quick_ratio() is a cheap upper bound on ratio(); reject early.
    if question_matcher.quick_ratio() < threshold:
        return False
    if question_matcher.ratio() < threshold:
        return False

    answer_matcher = difflib.SequenceMatcher(None, item.answer, other.answer)
    if answer_matcher.quick_ratio() < answer_threshold:
        return False
    return answer_matcher.ratio() >= answer_threshold


def find_similar_index(
    item: DedupeCandidate,
    pool: list[DedupeCandidate],
    *,
    threshold: float = SIMILARITY_THRESHOLD,
) -> int | None:
    """Return the index of the first probable duplicate in ``pool``."""
    for index, other in enumerate(pool):
        if is_probable_duplicate(item, other, threshold=threshold):
            return index
    return None


def top_similar_candidates(
    item: DedupeCandidate,
    pool: list[DedupeCandidate],
    *,
    limit: int = LLM_ADJUDICATION_TOP_K,
    floor: float = LLM_ADJUDICATION_FLOOR,
) -> list[tuple[int, float]]:
    """Best ``(index, ratio)`` pairs that similarity could NOT confirm as duplicate.

    Used to build the comparison set for the LLM tie-breaker: only same-type
    entries whose normalised question similarity is at least ``floor``, best
    first, at most ``limit`` of them.
    """
    scored: list[tuple[int, float]] = []
    for index, other in enumerate(pool):
        if other.question_type != item.question_type:
            continue
        if not item.question or not other.question:
            continue
        matcher = difflib.SequenceMatcher(None, item.question, other.question)
        if matcher.quick_ratio() < floor:
            continue
        ratio = matcher.ratio()
        if ratio >= floor:
            scored.append((index, ratio))
    scored.sort(key=lambda pair: (-pair[1], pair[0]))
    return scored[:limit]
