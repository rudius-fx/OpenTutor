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
from collections import Counter
from dataclasses import dataclass, field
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
_VISUAL_MARK_RE = re.compile(r"</?mark>", re.IGNORECASE)
_SINGLE_ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-/()]+$")
_ASCII_NUMBERS_RE = re.compile(r"\d+")
_MC_LEADING_LABEL_RE = re.compile(r"^([A-Z])(?=$|[\s.、)）:：])")
_SELECT_ALL_SPLIT_RE = re.compile(r"[,，/;；|、\s]+")
_SCORE_MARKER = "2分"

_TF_TRUE_VALUES = frozenset({"true", "t", "yes", "正确", "对", "是", "真", "√", "✓"})
_TF_FALSE_VALUES = frozenset({"false", "f", "no", "错误", "错", "否", "假", "×", "✗"})
_OBJECTIVE_ANSWER_TYPES = frozenset({"tf", "mc", "select_all", "fill_blank"})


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


def _clean_option_text(value: Any) -> str:
    cleaned = _VISUAL_MARK_RE.sub("", str(value or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _parse_options_dict(options: Any) -> dict[str, str]:
    """将 dict 或 JSON 字符串解析为大写键选项映射（忽略空项）。"""
    if not options:
        return {}
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except (ValueError, TypeError):
            return {}
    if not isinstance(options, dict) or not options:
        return {}
    parsed: dict[str, str] = {}
    for key, value in options.items():
        k = str(key).strip().upper()
        v = _clean_option_text(value)
        if k and v:
            parsed[k] = v
    return parsed


def _resolve_tf_answer(correct_answer: str | None) -> tuple[str, str] | None:
    cleaned = _clean_option_text(correct_answer).lower()
    if cleaned in _TF_TRUE_VALUES:
        return ("true", "True")
    if cleaned in _TF_FALSE_VALUES:
        return ("false", "False")
    return None


def _resolve_mc_answer(
    correct_answer: str | None,
    parsed_opts: dict[str, str],
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    raw = _clean_option_text(correct_answer)
    if not raw:
        return (), (), False
    if parsed_opts:
        upper = raw.upper()
        matched_key: str | None = None
        if upper in parsed_opts:
            matched_key = upper
        else:
            lead = _MC_LEADING_LABEL_RE.match(upper)
            if lead and lead.group(1) in parsed_opts:
                matched_key = lead.group(1)
        if matched_key is None:
            raw_cf = raw.casefold()
            raw_norm = normalize_similarity_text(raw)
            for k, v in parsed_opts.items():
                if raw_cf == v.casefold() or (raw_norm and raw_norm == normalize_similarity_text(v)):
                    matched_key = k
                    break
        if matched_key is not None:
            opt_raw = parsed_opts[matched_key]
            opt_norm = normalize_similarity_text(opt_raw)
            if opt_norm:
                return (opt_norm,), (opt_raw,), True
        return (), (), False
    norm = normalize_similarity_text(raw)
    return ((norm,), (raw,), False) if norm else ((), (), False)


def _resolve_select_all_answer(
    correct_answer: str | None,
    parsed_opts: dict[str, str],
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    raw = _clean_option_text(correct_answer)
    if not raw:
        return (), (), False
    parts = [p.strip().upper() for p in _SELECT_ALL_SPLIT_RE.split(raw) if p.strip()]
    if not parts:
        return (), (), False
    if parsed_opts:
        if len(parts) == 1 and len(parts[0]) > 1 and all(ch in parsed_opts for ch in parts[0]):
            parts = list(parts[0])
        resolved_keys: list[str] = []
        for p in parts:
            if p not in parsed_opts:
                return (), (), False
            if p not in resolved_keys:
                resolved_keys.append(p)
        pairs: list[tuple[str, str]] = []
        for k in resolved_keys:
            opt_raw = parsed_opts[k]
            opt_norm = normalize_similarity_text(opt_raw)
            if opt_norm:
                pairs.append((opt_norm, opt_raw))
        pairs.sort(key=lambda pair: pair[0])
        if not pairs:
            return (), (), False
        return tuple(p[0] for p in pairs), tuple(p[1] for p in pairs), True
    # 无选项字典时，规整字母列表（如 "BA" / "B, A" -> ("a", "b")）
    if len(parts) == 1 and len(parts[0]) > 1 and parts[0].isalpha():
        parts = list(parts[0])
    uniq = sorted({normalize_similarity_text(p) for p in parts if normalize_similarity_text(p)})
    if not uniq:
        return (), (), False
    return tuple(uniq), tuple(u.upper() for u in uniq), False


def resolve_objective_answer_display(
    question_type: str | None,
    options: Any,
    correct_answer: str | None,
) -> str | None:
    """为选择题返回解析后的正确选项文本描述，用于去重 Prompt 显式展示真实答案内容。"""
    qtype = (question_type or "").strip().lower()
    if qtype not in {"mc", "select_all"}:
        return None
    parsed_opts = _parse_options_dict(options)
    if not parsed_opts or not correct_answer:
        return None
    if qtype == "mc":
        _norms, raws, from_opts = _resolve_mc_answer(correct_answer, parsed_opts)
        if from_opts and raws:
            return raws[0]
        return None
    raw = _clean_option_text(correct_answer)
    parts = [p.strip().upper() for p in _SELECT_ALL_SPLIT_RE.split(raw) if p.strip()]
    if len(parts) == 1 and len(parts[0]) > 1 and all(ch in parsed_opts for ch in parts[0]):
        parts = list(parts[0])
    resolved_keys: list[str] = []
    for p in parts:
        if p not in parsed_opts:
            return None
        if p not in resolved_keys:
            resolved_keys.append(p)
    if not resolved_keys:
        return None
    return " | ".join(f"{k}:{parsed_opts[k][:80]}" for k in resolved_keys)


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
    resolved_answer: tuple[str, ...] = ()
    resolved_answer_raw: tuple[str, ...] = ()
    answer_resolved_from_options: bool = False
    option_values: frozenset[str] = frozenset()
    option_items: tuple[tuple[str, str], ...] = ()
    char_counts: Counter[str] = field(default_factory=Counter, compare=False, hash=False, repr=False)

    @classmethod
    def build(
        cls,
        *,
        question_type: str | None,
        question: str | None,
        options: Any,
        correct_answer: str | None,
    ) -> "DedupeCandidate":
        qtype = (question_type or "").strip().lower()
        parsed_opts = _parse_options_dict(options)
        opt_map: dict[str, str] = {}
        for opt_raw in parsed_opts.values():
            opt_norm = normalize_similarity_text(opt_raw)
            if opt_norm and opt_norm not in opt_map:
                opt_map[opt_norm] = opt_raw
        option_items = tuple(sorted(opt_map.items(), key=lambda kv: kv[0]))
        option_values = frozenset(opt_map.keys())

        resolved_answer: tuple[str, ...] = ()
        resolved_answer_raw: tuple[str, ...] = ()
        answer_resolved_from_options = False

        if qtype == "tf":
            tf_pair = _resolve_tf_answer(correct_answer)
            if tf_pair is not None:
                resolved_answer = (tf_pair[0],)
                resolved_answer_raw = (tf_pair[1],)
        elif qtype == "mc":
            resolved_answer, resolved_answer_raw, answer_resolved_from_options = _resolve_mc_answer(
                correct_answer, parsed_opts
            )
        elif qtype == "select_all":
            resolved_answer, resolved_answer_raw, answer_resolved_from_options = _resolve_select_all_answer(
                correct_answer, parsed_opts
            )
        elif qtype == "fill_blank":
            raw = _clean_option_text(correct_answer)
            norm = normalize_similarity_text(raw)
            if norm:
                resolved_answer = (norm,)
                resolved_answer_raw = (raw,)

        norm_q = normalize_similarity_text(question)
        return cls(
            question_type=qtype,
            question=norm_q,
            options=options_signature(options),
            answer=normalize_similarity_text(correct_answer),
            resolved_answer=resolved_answer,
            resolved_answer_raw=resolved_answer_raw,
            answer_resolved_from_options=answer_resolved_from_options,
            option_values=option_values,
            option_items=option_items,
            char_counts=Counter(norm_q) if norm_q else Counter(),
        )


def _char_counts_of(candidate: DedupeCandidate) -> Counter[str]:
    if candidate.char_counts:
        return candidate.char_counts
    return Counter(candidate.question) if candidate.question else Counter()


def _counter_overlap(ca: Counter[str], cb: Counter[str]) -> int:
    """计算两字符串字符频次交集和（100% 等价于 SequenceMatcher.quick_ratio 分子上界）。"""
    if len(ca) > len(cb):
        ca, cb = cb, ca
    total = 0
    cb_get = cb.get
    for ch, cnt_a in ca.items():
        cnt_b = cb_get(ch)
        if cnt_b:
            total += cnt_a if cnt_a < cnt_b else cnt_b
    return total


def _single_ascii_token_conflict(raw_a: str, norm_a: str, raw_b: str, norm_b: str) -> bool:
    """两个答案均为纯 ASCII 单标识符/数值（如 HttpServletRequest vs HttpServletResponse）且归一化后不同。"""
    if norm_a == norm_b:
        return False
    a = raw_a.strip()
    b = raw_b.strip()
    return bool(a and b and _SINGLE_ASCII_TOKEN_RE.fullmatch(a) and _SINGLE_ASCII_TOKEN_RE.fullmatch(b))


def _has_digit_conflict(norm_a: str, norm_b: str) -> bool:
    """两侧均含阿拉伯数字且数字序列不同（如 10BASE-2 vs 10BASE-5）；单侧中文数字如「三次」vs「3次」不误判。"""
    nums_a = _ASCII_NUMBERS_RE.findall(norm_a)
    nums_b = _ASCII_NUMBERS_RE.findall(norm_b)
    return bool(nums_a and nums_b and nums_a != nums_b)


def _answer_text_compatible(
    raw_a: str,
    norm_a: str,
    raw_b: str,
    norm_b: str,
    *,
    min_ratio: float = 0.75,
    allow_substring: bool = False,
) -> bool:
    if not norm_a or not norm_b:
        return True
    if norm_a == norm_b:
        return True
    if _single_ascii_token_conflict(raw_a, norm_a, raw_b, norm_b):
        return False
    if _has_digit_conflict(norm_a, norm_b):
        return False
    if allow_substring and (norm_a in norm_b or norm_b in norm_a):
        shorter, longer = sorted((len(norm_a), len(norm_b)))
        if shorter >= 2 and shorter / longer >= 0.45:
            return True
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= min_ratio


def _option_sets_compatible(
    items_a: tuple[tuple[str, str], ...],
    items_b: tuple[tuple[str, str], ...],
) -> bool:
    """检查两道选择题（两侧均 >= 3 个选项）的选项池是否存在足够重合，防止完全不同选项池或「以上都是」撞车。"""
    if len(items_a) < 3 or len(items_b) < 3:
        return True
    required = max(2, min(len(items_a), len(items_b)) // 2)
    used_b: set[int] = set()
    matched = 0
    # 优先精确匹配
    remaining_a: list[tuple[str, str]] = []
    b_by_norm = {norm_b: idx for idx, (norm_b, _raw_b) in enumerate(items_b)}
    for norm_a, raw_a in items_a:
        hit = b_by_norm.get(norm_a)
        if hit is not None and hit not in used_b:
            used_b.add(hit)
            matched += 1
        else:
            remaining_a.append((norm_a, raw_a))
    if matched >= required:
        return True
    # 其余选项允许轻度措辞漂移匹配（仍受单 ASCII 标识/数字冲突约束）
    for norm_a, raw_a in remaining_a:
        best_idx: int | None = None
        best_ratio = 0.0
        for idx, (norm_b, raw_b) in enumerate(items_b):
            if idx in used_b:
                continue
            if _single_ascii_token_conflict(raw_a, norm_a, raw_b, norm_b):
                continue
            if _has_digit_conflict(norm_a, norm_b):
                continue
            ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
            if ratio >= 0.70 and ratio > best_ratio:
                best_ratio = ratio
                best_idx = idx
        if best_idx is not None:
            used_b.add(best_idx)
            matched += 1
            if matched >= required:
                return True
    return matched >= required


def _bipartite_answers_compatible(
    norms_a: tuple[str, ...],
    raws_a: tuple[str, ...],
    norms_b: tuple[str, ...],
    raws_b: tuple[str, ...],
    *,
    min_ratio: float = 0.75,
) -> bool:
    """检查多选题两端解析后的答案集合是否存在 1 对 1 兼容配对（兼容选项重排与轻度措辞漂移）。"""
    n = len(norms_a)
    if n != len(norms_b):
        return False
    adj: list[list[int]] = []
    for i in range(n):
        edges = [
            j
            for j in range(n)
            if _answer_text_compatible(
                raws_a[i], norms_a[i], raws_b[j], norms_b[j], min_ratio=min_ratio
            )
        ]
        if not edges:
            return False
        adj.append(edges)

    match_r = [-1] * n

    def _dfs(u: int, visited: set[int]) -> bool:
        for v in adj[u]:
            if v in visited:
                continue
            visited.add(v)
            if match_r[v] == -1 or _dfs(match_r[v], visited):
                match_r[v] = u
                return True
        return False

    for u in range(n):
        if not _dfs(u, set()):
            return False
    return True


def are_objective_answers_compatible(
    item: DedupeCandidate,
    other: DedupeCandidate,
) -> bool:
    """客观题（tf/mc/select_all/fill_blank）答案与选项语义兼容性硬护栏。

    核心原则：
    - 主观题/编程题不基于参考答案字面拦截（允许同题不同解法）；
    - 任一方缺失参考答案不构成答案冲突（保留互补合并能力），但选择题若双方均有完整选项池且几乎无重合仍拦截；
    - 双方均有答案时：判断题正反互斥、选择题正确选项内容冲突/互为干扰项、多选题答案个数或内容冲突、
      填空题不同标识符/数值或语义悬殊均直接返回 False，禁止合并。
    """
    if item.question_type != other.question_type:
        return False
    qtype = item.question_type
    if qtype not in _OBJECTIVE_ANSWER_TYPES:
        return True

    if qtype == "tf":
        if item.resolved_answer and other.resolved_answer:
            return item.resolved_answer == other.resolved_answer
        return True

    if qtype in {"mc", "select_all"}:
        if item.option_items and other.option_items:
            if not _option_sets_compatible(item.option_items, other.option_items):
                return False

        if not item.resolved_answer or not other.resolved_answer:
            return True

        both_from_opts = item.answer_resolved_from_options and other.answer_resolved_from_options
        neither_has_opts = (not item.option_values) and (not other.option_values)
        if not (both_from_opts or neither_has_opts):
            # 一方缺选项仅剩字母、另一方解析为选项文本时不做跨表示层硬对比，交给 LLM/后续合并
            return True

        if qtype == "mc":
            ans_a, raw_a = item.resolved_answer[0], item.resolved_answer_raw[0]
            ans_b, raw_b = other.resolved_answer[0], other.resolved_answer_raw[0]
            if ans_a == ans_b:
                return True
            if both_from_opts:
                # 互为对方的错误干扰项（如 HttpServletRequest vs HttpServletResponse、throw vs throws）
                wrong_b = other.option_values - {ans_b}
                wrong_a = item.option_values - {ans_a}
                if ans_a in wrong_b or ans_b in wrong_a:
                    return False
            return _answer_text_compatible(raw_a, ans_a, raw_b, ans_b, min_ratio=0.75)

        # select_all
        if len(item.resolved_answer) != len(other.resolved_answer):
            return False
        if both_from_opts:
            set_a = set(item.resolved_answer)
            set_b = set(other.resolved_answer)
            wrong_b = other.option_values - set_b
            wrong_a = item.option_values - set_a
            if any(a in wrong_b for a in set_a - set_b) or any(b in wrong_a for b in set_b - set_a):
                return False
        return _bipartite_answers_compatible(
            item.resolved_answer,
            item.resolved_answer_raw,
            other.resolved_answer,
            other.resolved_answer_raw,
            min_ratio=0.75,
        )

    # fill_blank
    if not item.resolved_answer or not other.resolved_answer:
        return True
    ans_a, raw_a = item.resolved_answer[0], item.resolved_answer_raw[0]
    ans_b, raw_b = other.resolved_answer[0], other.resolved_answer_raw[0]
    return _answer_text_compatible(
        raw_a,
        ans_a,
        raw_b,
        ans_b,
        min_ratio=0.50,
        allow_substring=True,
    )


def is_exact_stem_duplicate_compatible(
    item: DedupeCandidate,
    other: DedupeCandidate,
) -> bool:
    """精确题干键（Step 1）撞车保护：避免通用题干（如「以下说法正确的是（）」）误合并不同选项/答案的题目。

    - 同题型且选项签名完全一致时仍视为同题（兼容单题修正错答案键的重复导入）；
    - 不同题型，或选择题双方均有选项且选项不一致且答案/选项不兼容时，拒绝判重。
    """
    if item.question_type and other.question_type and item.question_type != other.question_type:
        return False
    if item.question_type in {"mc", "select_all"} and item.option_values and other.option_values:
        if item.options == other.options:
            return True
        return are_objective_answers_compatible(item, other)
    return True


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

    l1 = len(item.question)
    l2 = len(other.question)
    shorter = l1 if l1 < l2 else l2
    longer = l2 if l1 < l2 else l1
    if longer and shorter / longer < LENGTH_RATIO_FLOOR:
        return False
    total_len = l1 + l2
    # 100% 数学无损长度上界：2 * min(l1, l2) / (l1 + l2) >= ratio
    if 2 * shorter + 1e-12 < threshold * total_len:
        return False
    # 100% 数学无损字符频次交集上界（等价于 SequenceMatcher.quick_ratio）
    if 2 * _counter_overlap(_char_counts_of(item), _char_counts_of(other)) + 1e-12 < threshold * total_len:
        return False

    if not are_objective_answers_compatible(item, other):
        return False

    question_matcher = difflib.SequenceMatcher(None, item.question, other.question)
    if question_matcher.ratio() < threshold:
        return False

    answer_matcher = difflib.SequenceMatcher(None, item.answer, other.answer)
    if answer_matcher.quick_ratio() < answer_threshold:
        return False
    return answer_matcher.ratio() >= answer_threshold


class SimilarityIndex:
    """100% 数学无损分桶索引：按题型/选项哈希分桶，配合长度与频次交集上界避免 O(N²) 扫描与切片拷贝。"""

    def __init__(self, initial: list[DedupeCandidate] | None = None) -> None:
        self._size = 0
        self._by_type_opts: dict[tuple[str, str], list[tuple[int, DedupeCandidate]]] = {}
        self._by_type: dict[str, list[tuple[int, DedupeCandidate]]] = {}
        if initial:
            for cand in initial:
                self.add(cand)

    def __len__(self) -> int:
        return self._size

    def add(self, cand: DedupeCandidate) -> int:
        idx = self._size
        self._size += 1
        self._by_type_opts.setdefault((cand.question_type, cand.options), []).append((idx, cand))
        self._by_type.setdefault(cand.question_type, []).append((idx, cand))
        return idx

    def find_similar(
        self,
        item: DedupeCandidate,
        *,
        threshold: float = SIMILARITY_THRESHOLD,
        max_index: int | None = None,
    ) -> int | None:
        if not item.question or not item.answer:
            return None
        bucket = self._by_type_opts.get((item.question_type, item.options))
        if not bucket:
            return None
        for idx, other in bucket:
            if max_index is not None and idx >= max_index:
                break
            if is_probable_duplicate(item, other, threshold=threshold):
                return idx
        return None

    def top_candidates(
        self,
        item: DedupeCandidate,
        *,
        limit: int = LLM_ADJUDICATION_TOP_K,
        floor: float = LLM_ADJUDICATION_FLOOR,
        max_index: int | None = None,
    ) -> list[tuple[int, float]]:
        if not item.question:
            return []
        bucket = self._by_type.get(item.question_type)
        if not bucket:
            return []
        l1 = len(item.question)
        ca = _char_counts_of(item)
        scored: list[tuple[int, float]] = []
        for idx, other in bucket:
            if max_index is not None and idx >= max_index:
                break
            if not other.question:
                continue
            l2 = len(other.question)
            min_l = l1 if l1 < l2 else l2
            total_l = l1 + l2
            if 2 * min_l + 1e-12 < floor * total_l:
                continue
            if 2 * _counter_overlap(ca, _char_counts_of(other)) + 1e-12 < floor * total_l:
                continue
            if not are_objective_answers_compatible(item, other):
                continue
            ratio = difflib.SequenceMatcher(None, item.question, other.question).ratio()
            if ratio >= floor:
                scored.append((idx, ratio))
        scored.sort(key=lambda pair: (-pair[1], pair[0]))
        return scored[:limit]


def find_similar_index(
    item: DedupeCandidate,
    pool: list[DedupeCandidate],
    *,
    threshold: float = SIMILARITY_THRESHOLD,
) -> int | None:
    """Return the index of the first probable duplicate in ``pool``."""
    if not item.question or not item.answer or not pool:
        return None
    qtype = item.question_type
    opts = item.options
    for index, other in enumerate(pool):
        if other.question_type != qtype or other.options != opts:
            continue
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
    entries with compatible objective answers/options whose normalised question
    similarity is at least ``floor``, best first, at most ``limit`` of them.
    """
    if not item.question or not pool:
        return []
    qtype = item.question_type
    l1 = len(item.question)
    ca = _char_counts_of(item)
    scored: list[tuple[int, float]] = []
    for index, other in enumerate(pool):
        if other.question_type != qtype or not other.question:
            continue
        l2 = len(other.question)
        min_l = l1 if l1 < l2 else l2
        total_l = l1 + l2
        if 2 * min_l + 1e-12 < floor * total_l:
            continue
        if 2 * _counter_overlap(ca, _char_counts_of(other)) + 1e-12 < floor * total_l:
            continue
        if not are_objective_answers_compatible(item, other):
            continue
        ratio = difflib.SequenceMatcher(None, item.question, other.question).ratio()
        if ratio >= floor:
            scored.append((index, ratio))
    scored.sort(key=lambda pair: (-pair[1], pair[0]))
    return scored[:limit]
