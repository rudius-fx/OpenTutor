"""Layer 3：零格式假设建议正则解析器（Chunk-Local Rules + Per-Item Override Regex Parser）。

核心设计：
- 无格式猜测分片：仅做非空行 1-based 编号与字符/行数双上限滑动重叠分片（不依赖题号或标题正则）；
- 分片内规则复用 + 单题按需覆写：LLM 在单分片内将同排版题目的 Python 正则抽成局部 `rules` 字典（`r1`/`r2`…），
  每道题仅输出行区间 `lines: [start, end]`、引用 `r`（支持单字段局部覆写或 `null` 清空，特例题也可不引用 `r` 独立书写）
  及显式 `code` 布尔标记；既通吃任意混排/表格/列表/多行公式，又显著削减重复输出 Token 与转义笔误；
- 零魔数确定性字段自愈：仅当 Python `re` 出现明确编译/安全/匹配/捕获失败或选择题领头选项拓扑异常时，对单题展开后的
  具体正则做最多 1 次定向轻量修复，并附严格防 `None`/`""` 抹空与非退化守卫；
- 纯拓扑中间空洞复核：仅当单题切片首末已消费行之间存在连续 >= 2 行未消费实质正文块时触发 1 次中性复核；
- 纯数学跨分片行区间去重：严格仅跨分片去重（不互杀同片共材料兄弟题），区分单命中与多命中防止后片误合并吞并真题，
  并采用 `log1p` 无饱和完整性打分与降级/直通条目保序锚点。
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
import json
import logging
import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Awaitable, Callable

from services.practice.annotation import strip_visual_mark_tags

logger = logging.getLogger(__name__)

_DEFAULT_OVERLAP_LINES = 20
_DEFAULT_MAX_LINES_PER_CHUNK = 100
_MAX_REGEX_LEN = 600
_MAX_SLICE_CHARS = 12000
_MAX_OPTION_MATCHES = 32
_HARD_DROP_RATIO_LIMIT = 0.35
_HEAL_STORM_MIN_ITEMS = 4
_HEAL_STORM_RATIO_LIMIT = 0.50
_EMPTY_CHUNK_CONFIRM_MIN_CHARS = 400

_PURE_PUNCT_RE = re.compile(r"^[\s\-_=*~`|#:.]+$")
_QNO_DETECT_RE = re.compile(r"(?m)^\s*\d{1,4}\s*[.、．]\s*\S")
_OPT_A_DETECT_RE = re.compile(r"(?:^|\s)(?:<mark>)?A[.、．]\s*\S")
_OPT_B_DETECT_RE = re.compile(r"(?:^|\s)(?:<mark>)?B[.、．]\s*\S")

_RULE_REGEX_FIELDS: tuple[str, ...] = ("q_re", "o_re", "a_re", "e_re")

_INTERNAL_ITEM_KEYS: tuple[str, ...] = (
    "_span_start",
    "_span_end",
    "_regex_debug",
    "_field_healed",
    "_interior_gap_revised",
    "_chunk_seq",
    "_local_seq",
    "_anchor_start",
    "_anchor_end",
)

_SYSTEM_PROMPT_ITEM_REGEX = """You are a precise, format-agnostic exam question extractor.
The input chunk contains 1-based numbered lines in the format `LINE_NO|TEXT`.
Instead of copying long question text or repeating identical regexes for every question, locate EVERY complete real question in this chunk by its inclusive line span and extract clean fields using Python regular expressions executed on each question's raw slice (WITHOUT the `LINE_NO|` prefix).

Return ONLY a compact JSON object: `{"rules": {...}, "items": [...]}` (return `{"rules": {}, "items": []}` if no complete real question exists).

1. `"rules"` (chunk-local reusable regex templates):
- Map short rule IDs (e.g. `"r1"`, `"r2"`) to objects containing ONLY reusable regex fields (`q_re`, optional `o_re`, `a_re`, `e_re`) shared by multiple questions in THIS chunk that have the exact same layout and present fields.
- Inside any shared rule in `"rules"`, NEVER hardcode a specific question's literal number (e.g. use `^\\d+\\.\\s*`, NOT `^1\\.\\s*`).
- Define separate rules when layout or optional fields differ (e.g. `r1` with `e_re` vs `r2` without `e_re`, or table layout vs list layout) so items do not inherit a regex for an absent field.

2. `"items"` (array of every complete real question in this chunk). Each item object supports:
- "no": optional original question number string
- "t": one of "mc", "select_all", "tf", "fill_blank", "short_answer", "coding"
- "lines": `[start_line, end_line]` — inclusive 1-based line span covering ONLY this single question in the chunk
- "r": optional rule ID referencing `"rules"` (e.g. `"r1"`). The item inherits `q_re`/`o_re`/`a_re`/`e_re` from that rule. Any regex field explicitly specified on the item overrides the rule; set an inherited optional field to `null` (e.g. `"e_re": null`) if that specific item omits it. For one-off layouts, omit `"r"` and write the item's regexes directly.
- "q_re": REQUIRED (via `"r"` or directly on item) Python regex whose capture group 1 `(...)` matches the COMPLETE clean question stem (excluding leading numbering, bullets, field labels, or table delimiters). If the stem spans multiple lines (e.g. continuation lines, sub-conditions, embedded media/tables/code), `q_re` MUST capture ALL stem lines using `[\\s\\S]+?` up to the next section boundary or `\\Z` — NEVER truncate a multi-line stem with single-line `(.+)` or `([^\\n]+)`!
- "o_re": optional Python regex (executed with `re.finditer`) whose capture group 1 matches the option key letter (A-Z) and capture group 2 matches ONLY the clean option text. Omit if the question has no options.
- "a_re": optional Python regex whose capture group 1 matches the COMPLETE clean reference answer. For `short_answer` or `coding` (open/calculation/derivation/written problems), `a_re` MUST capture the ENTIRE multi-line solution block (including any leading formula/definition lines, intermediate derivation steps, and final result line) using `[\\s\\S]+?` — NEVER leave out leading formula lines or capture only a short final number! Omit if no explicit answer text exists in the slice.
- "a_val": optional concise canonical answer string (e.g. "B", "A,C", "True", "False"). ONLY set `a_val` when an explicit answer or visual highlight (`<mark>...</mark>`) ACTUALLY exists in the slice (for example, an option highlighted with `<mark>`, or an explicit objective answer that contains extra parenthetical/trailing commentary beyond the option letter or boolean value). NEVER solve the question yourself or infer/guess an answer for question-only documents — omit BOTH `a_re` and `a_val` if no answer is present in the text!
- "e_re": optional Python regex whose capture group 1 matches the COMPLETE clean explanation (including any trailing tip/note/commentary lines using `[\\s\\S]+?`). IMPORTANT: Stop `e_re` BEFORE any standalone trailing metadata/attribute fields (such as score, difficulty, tags, requirements, or grading rubric lines) — NEVER use an unbounded `([\\s\\S]+)\\Z` when trailing metadata lines follow the explanation! For `short_answer`/`coding`, omit `e_re` if the full formula/steps/result are already captured by `a_re`, unless there is a separate conceptual commentary block.
- "code": optional boolean — set `true` ONLY when an explicit answer is present in the slice AND that answer is raw executable source code; set `false` when an explicit coding-question answer is natural-language prose/summary/blank-fill instructions rather than executable code. Omit if no answer is present.
- "kp": optional array of 1-3 concise canonical knowledge point tags
- "d": optional difficulty integer `1` (easy) | `2` (medium) | `3` (hard)

REGEX EXECUTION RULES:
1. All regexes are compiled with `re.MULTILINE` ONLY (`.` does NOT match newlines by default; ALWAYS use `[\\s\\S]+?` or `(?s)` for any multi-line field).
2. Each regex runs ONLY on the joined raw lines `start_line..end_line` of that single question (with `LINE_NO|` stripped).
3. Keep regexes simple, non-backtracking (NO nested quantifiers like `(.+)+`), and exact to that question's local layout (pay special attention to optional whitespace `\\s*` around delimiters and proper JSON string escaping such as `\\s`, `\\(`, `\\|`).
4. Skip incomplete/truncated fragments at the very start or very end of the chunk (e.g., trailing field lines whose question stem was cut off before this chunk, or a stem cut off before its options/content ends) — adjacent overlapping chunks contain the complete question.
5. Exclude non-question content such as titles, prefaces, summaries, tables of contents, column headers, or standalone answer-key appendices without stems. If no complete real question exists, return `{"rules": {}, "items": []}`.
6. Output ONLY a valid compact JSON object (no markdown fences, no commentary)."""

_FIELD_HEAL_PROMPT = """You are fixing broken Python regular expression(s) for ONE single extracted question slice.
Below is the raw slice of ONE question (lines `R0|`, `R1|`, ... — note that regexes execute on the joined text WITHOUT the `R0|` prefix, with `re.MULTILINE` ONLY), the previous JSON spec, and the exact deterministic regex error(s) encountered.

Rules:
1. Fix ONLY the failing field(s) so every present field extracts cleanly and accurately from this exact slice (remember: `q_re`/`a_re`/`e_re` MUST include capture group 1 `(...)`; `o_re` MUST include 2 capture groups for letter and option text; avoid nested quantifiers).
2. If a failing field genuinely does not exist in this slice, set that failing field to null (do NOT clear unrelated working fields; NEVER solve or fabricate an answer if no explicit answer or `<mark>` highlight exists in this slice).
3. Return ONLY a single valid JSON object containing the corrected fields (`q_re`, optional `o_re`, `a_re`, `a_val`, `e_re`, `code`, `t`, `no`, `kp`, `d`). No markdown fences, no commentary."""

_INTERIOR_GAP_REVIEW_PROMPT = """You are reviewing a single extracted question slice where a multi-line contiguous interior block (between already-matched lines) was not matched by any regex.
Below is the raw slice of ONE question (lines `R0|`, `R1|`, ... — regexes run WITHOUT the `R0|` prefix, with `re.MULTILINE` ONLY), the previous JSON spec, and the uncovered interior lines.

Decide objectively:
- If those uncovered interior lines belong to the stem, options, reference solution, or explanation (e.g. embedded table/media/sub-conditions/derivation steps), return `{"keep_original": false, ...}` with the corrected fields (`q_re`, optional `o_re`, `a_re`, `a_val`, `e_re`, `code`, `t`, `no`, `kp`, `d`). Do NOT clear unrelated working fields.
- If they are purely non-content wrappers or metadata, return `{"keep_original": true}`.
Output ONLY valid compact JSON (no markdown fences, no commentary)."""


@dataclass
class NumberedChunk:
    start_line: int
    end_line: int
    numbered_text: str
    plain_text: str


def number_nonempty_lines(text: str) -> tuple[list[str], dict[int, str]]:
    """纯非空行 1-based 编号（不做任何同行选项拆分或排版猜测）。"""
    lines: list[str] = []
    for raw_line in (text or "").splitlines():
        s = raw_line.rstrip()
        if not s.strip():
            continue
        lines.append(s)
    lines_by_no = {idx: line for idx, line in enumerate(lines, start=1)}
    return lines, lines_by_no


def chunk_numbered_lines(
    lines: list[str],
    *,
    max_chars: int = 5200,
    max_lines: int = _DEFAULT_MAX_LINES_PER_CHUNK,
    overlap_lines: int = _DEFAULT_OVERLAP_LINES,
) -> list[NumberedChunk]:
    """零格式猜测的字符/行数双上限滑动重叠分片（下限 80 兼容小分片嵌套并发测试）。"""
    if not lines:
        return []
    eff_max_chars = max(80, int(max_chars or 5200))
    eff_max_lines = max(10, int(max_lines or _DEFAULT_MAX_LINES_PER_CHUNK))
    max_overlap_chars = max(0, eff_max_chars // 3)
    n = len(lines)
    chunks: list[NumberedChunk] = []

    start_idx = 0
    while start_idx < n:
        cur_len = 0
        end_idx = start_idx
        while end_idx < n:
            entry_len = len(f"{end_idx + 1}|{lines[end_idx]}") + 1
            if end_idx > start_idx and (
                cur_len + entry_len > eff_max_chars
                or (end_idx - start_idx) >= eff_max_lines
            ):
                break
            cur_len += entry_len
            end_idx += 1

        seg_lines = lines[start_idx:end_idx]
        numbered = "\n".join(f"{start_idx + i + 1}|{line}" for i, line in enumerate(seg_lines))
        plain = "\n".join(seg_lines)
        chunks.append(
            NumberedChunk(
                start_line=start_idx + 1,
                end_line=end_idx,
                numbered_text=numbered,
                plain_text=plain,
            )
        )

        if end_idx >= n:
            break

        ov_lines = 0
        ov_chars = 0
        back_idx = end_idx - 1
        while back_idx > start_idx and ov_lines < overlap_lines:
            line_cost = len(f"{back_idx + 1}|{lines[back_idx]}") + 1
            if ov_chars + line_cost > max_overlap_chars:
                break
            ov_chars += line_cost
            ov_lines += 1
            back_idx -= 1

        next_start = end_idx - ov_lines
        if next_start <= start_idx:
            next_start = end_idx
        start_idx = next_start

    return chunks


def _split_numbered_chunk_in_half(
    chunk: NumberedChunk,
    *,
    overlap_lines: int = _DEFAULT_OVERLAP_LINES,
) -> tuple[NumberedChunk, NumberedChunk] | None:
    """带中点重叠的单层对半切分，保护跨中点题目不被两端跳过（n >= 6 时恒保证两半严格短于原片）。"""
    num_lines = chunk.numbered_text.splitlines()
    plain_lines = chunk.plain_text.splitlines()
    n = len(num_lines)
    if n < 6 or n != len(plain_lines):
        return None

    mid = n // 2
    half_ov = min(max(1, overlap_lines // 2), n // 4)
    left_end = min(n - 1, mid + half_ov)
    right_start = max(1, mid - half_ov)
    if left_end < 2 or (n - right_start) < 2 or left_end >= n or right_start <= 0:
        return None

    left = NumberedChunk(
        start_line=chunk.start_line,
        end_line=chunk.start_line + left_end - 1,
        numbered_text="\n".join(num_lines[:left_end]),
        plain_text="\n".join(plain_lines[:left_end]),
    )
    right = NumberedChunk(
        start_line=chunk.start_line + right_start,
        end_line=chunk.end_line,
        numbered_text="\n".join(num_lines[right_start:]),
        plain_text="\n".join(plain_lines[right_start:]),
    )
    return left, right


def _is_repeating_quantifier_at(pattern: str, idx: int) -> tuple[bool, int]:
    """检测位置 `idx` 是否为可重复量词（`+`、`*`、`{m,}`、`{m,n}` 且 n>1 或无上限），返回 `(is_repeat, next_idx)`。"""
    n = len(pattern)
    if idx >= n:
        return False, idx
    ch = pattern[idx]
    if ch in ("+", "*"):
        nxt = idx + 1
        if nxt < n and pattern[nxt] in ("?", "+"):
            nxt += 1
        return True, nxt
    if ch == "{":
        close = pattern.find("}", idx + 1)
        if close != -1:
            body = pattern[idx + 1 : close]
            m = re.fullmatch(r"(\d+)(?:,(\d*))?", body)
            if m:
                lo = int(m.group(1))
                hi_s = m.group(2)
                is_rep = (hi_s is not None and (hi_s == "" or int(hi_s) > 1)) or (hi_s is None and lo > 1)
                nxt = close + 1
                if nxt < n and pattern[nxt] in ("?", "+"):
                    nxt += 1
                return is_rep, nxt
    return False, idx


def _has_nested_quantifier(pattern: str) -> bool:
    """词法级 ReDoS 嵌套量词静态检测（跳过转义符 \\x 与字符类 [...]，并支持多层分组向上传播）。"""
    n = len(pattern)
    i = 0
    in_char_class = False
    char_class_first = False
    # 分组栈：每层记录该分组内部是否出现过可重复量词（如 + / * / {m,}）
    group_has_quant: list[bool] = [False]

    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if in_char_class:
                char_class_first = False
            i += 2
            continue

        if in_char_class:
            if ch == "]" and not char_class_first:
                in_char_class = False
            else:
                # 字符类内紧跟 `[` 或 `[^` 的首个 `]` 属于字面量而非闭合
                if char_class_first and ch == "^":
                    # `[^]` 中紧跟 `^` 的 `]` 仍为字面量，保持 char_class_first=True 一次
                    i += 1
                    continue
                char_class_first = False
            i += 1
            continue

        if ch == "[":
            in_char_class = True
            char_class_first = True
            i += 1
            continue

        if ch == "(":
            group_has_quant.append(False)
            # 跳过 (?...) 扩展前缀中的 `?` 防止误识别为量词
            if i + 1 < n and pattern[i + 1] == "?":
                i += 2
                continue
            i += 1
            continue

        if ch == ")":
            inner_quant = group_has_quant.pop() if len(group_has_quant) > 1 else False
            is_rep, nxt = _is_repeating_quantifier_at(pattern, i + 1)
            if is_rep and inner_quant:
                return True
            # 向上传播：若子分组内部含重复量词或子分组自身带重复量词，外层分组也标记为含重复量词
            if inner_quant or is_rep:
                group_has_quant[-1] = True
            i = nxt if is_rep else (i + 1)
            continue

        is_rep, nxt = _is_repeating_quantifier_at(pattern, i)
        if is_rep:
            group_has_quant[-1] = True
            i = nxt
            continue

        i += 1

    return False


@lru_cache(maxsize=512)
def _safe_compile_str(pattern: str) -> tuple[re.Pattern[str] | None, str | None]:
    if len(pattern) > _MAX_REGEX_LEN:
        return None, "too_long"
    if _has_nested_quantifier(pattern):
        return None, "unsafe_regex"
    try:
        return re.compile(pattern, flags=re.MULTILINE), None
    except re.error as exc:
        return None, f"compile_error({exc})"


def _safe_compile(pattern: Any) -> tuple[re.Pattern[str] | None, str | None]:
    if not isinstance(pattern, str) or not pattern.strip():
        return None, None
    return _safe_compile_str(pattern)


def _char_span_to_line_indices(slice_text: str, start: int, end: int) -> set[int]:
    if end <= start:
        return set()
    lines = slice_text.split("\n")
    hit: set[int] = set()
    pos = 0
    for idx, line in enumerate(lines):
        line_start = pos
        line_end = pos + len(line)
        if max(start, line_start) < min(end, line_end):
            hit.add(idx)
        pos = line_end + 1
    return hit


def _clean_internal_marks(text: str) -> str:
    return strip_visual_mark_tags(text).strip()


def _extract_single_field(
    pattern: Any,
    slice_text: str,
) -> tuple[str | None, str | None, set[int]]:
    """执行单字段正则提取（必须含捕获组 1；缺捕获组直接返回确定性错误触发自愈）。"""
    if pattern is None or (isinstance(pattern, str) and not pattern.strip()):
        return None, None, set()
    compiled, comp_err = _safe_compile(pattern)
    if compiled is None:
        return None, comp_err or "compile_error", set()
    m = compiled.search(slice_text)
    if m is None:
        return None, "no_match", set()
    if not m.lastindex or m.lastindex < 1:
        return None, "missing_group1", set()
    cleaned = _clean_internal_marks(m.group(1) or "")
    if not cleaned:
        return None, "empty_capture", set()
    consumed = _char_span_to_line_indices(slice_text, m.start(), m.end())
    return cleaned, None, consumed


def _extract_options_field(
    pattern: Any,
    slice_text: str,
) -> tuple[dict[str, str] | None, str | None, set[int]]:
    if pattern is None or (isinstance(pattern, str) and not pattern.strip()):
        return None, None, set()
    compiled, comp_err = _safe_compile(pattern)
    if compiled is None:
        return None, comp_err or "compile_error", set()

    opts: dict[str, str] = {}
    consumed: set[int] = set()
    matched_any = False
    missing_2_groups = False
    for match_count, m in enumerate(compiled.finditer(slice_text), start=1):
        if match_count > _MAX_OPTION_MATCHES:
            break
        matched_any = True
        if not m.lastindex or m.lastindex < 2:
            missing_2_groups = True
            continue
        k = _clean_internal_marks(m.group(1) or "").upper()
        v = _clean_internal_marks(m.group(2) or "")
        if k and v:
            opts[k] = v
            consumed.update(_char_span_to_line_indices(slice_text, m.start(), m.end()))

    if not matched_any:
        return None, "no_match", set()
    if not opts:
        return None, ("missing_2_groups" if missing_2_groups else "empty_opts"), set()
    return opts, None, consumed


def _normalize_qtype(raw_type: Any, *, has_options: bool) -> str:
    t = str(raw_type or "").strip().lower()
    if t in {"mc", "single_choice", "multiple_choice"}:
        return "mc"
    if t in {"select_all", "multi_choice"}:
        return "select_all"
    if t in {"tf", "true_false", "boolean"}:
        return "tf"
    if t in {"fill_blank", "blank", "cloze"}:
        return "fill_blank"
    if t in {"coding", "code", "programming"}:
        return "coding"
    if t in {"short_answer", "essay", "calculation", "open"}:
        return "short_answer"
    return "mc" if has_options else "short_answer"


def _is_substantive_line(line: str) -> bool:
    s = line.strip()
    return bool(s and not _PURE_PUNCT_RE.match(s))


def _detect_contiguous_interior_gap(
    slice_lines: list[str],
    consumed: set[int],
) -> list[int]:
    """零魔数纯拓扑检测：仅检首末已消费行间是否存在连续 >= 2 行未消费实质正文块。"""
    n = len(slice_lines)
    if n < 4 or len(consumed) < 2:
        return []
    first_c = min(consumed)
    last_c = max(consumed)
    if last_c - first_c < 3:
        return []

    gap_lines: list[int] = []
    run: list[int] = []
    for i in range(first_c + 1, last_c):
        if i not in consumed and _is_substantive_line(slice_lines[i]):
            run.append(i)
        else:
            if len(run) >= 2:
                gap_lines.extend(run)
            run = []
    if len(run) >= 2:
        gap_lines.extend(run)
    return gap_lines


def _evaluate_item_regexes(
    raw: dict[str, Any],
    slice_text: str,
    s_ln: int,
    e_ln: int,
) -> tuple[dict[str, Any] | None, set[int], dict[str, str]]:
    """执行单题正则求值，返回 `(item_or_None, consumed_lines, field_errors)`。"""
    field_errors: dict[str, str] = {}
    consumed: set[int] = set()

    q_text, q_err, q_cons = _extract_single_field(raw.get("q_re"), slice_text)
    if q_err or not q_text:
        field_errors["q_re"] = q_err or "missing_q_re"
    consumed.update(q_cons)

    opts, o_err, o_cons = _extract_options_field(raw.get("o_re"), slice_text)
    if o_err:
        field_errors["o_re"] = o_err
    consumed.update(o_cons)

    qtype = _normalize_qtype(raw.get("t"), has_options=bool(opts))

    # 选择题键集拓扑确定性校验（零魔数）
    if qtype in {"mc", "select_all"} and "o_re" not in field_errors:
        if not opts or len(opts) < 2:
            field_errors["o_re"] = "insufficient_options"
        elif "A" not in opts and "B" in opts and "C" in opts:
            field_errors["o_re"] = "missing_leading_option_A"

    a_val_clean: str | None = None
    if raw.get("a_val") is not None:
        cand_val = _clean_internal_marks(str(raw.get("a_val")))
        if cand_val:
            a_val_clean = cand_val

    a_re_text: str | None = None
    if raw.get("a_re"):
        a_re_text, a_err, a_cons = _extract_single_field(raw.get("a_re"), slice_text)
        if a_err:
            # 仅当无有效客观规范 a_val 兜底时将 a_re 失败记入确定性自愈错误
            if not (qtype in {"mc", "select_all", "tf"} and a_val_clean):
                field_errors["a_re"] = a_err
        consumed.update(a_cons)

    if qtype in {"mc", "select_all", "tf"} and a_val_clean:
        a_text = a_val_clean
    elif a_re_text:
        a_text = a_re_text
    elif a_val_clean:
        a_text = a_val_clean
    else:
        a_text = None

    e_text, e_err, e_cons = _extract_single_field(raw.get("e_re"), slice_text)
    if e_err:
        field_errors["e_re"] = e_err
    consumed.update(e_cons)

    if "q_re" in field_errors or not q_text:
        return None, consumed, field_errors

    # 严格三态：仅在存在明确答案且 LLM 给出布尔 `code` 时设置 True/False，否则置 None
    # 不提前包代码围栏，交由 importer._normalize_single_item 统一做语言探测围栏
    raw_code = raw.get("code")
    is_code_answer: bool | None = raw_code if (a_text and isinstance(raw_code, bool)) else None

    raw_kp = raw.get("kp")
    kps = (
        [str(x).strip() for x in raw_kp if str(x or "").strip()]
        if isinstance(raw_kp, list)
        else []
    )

    out_item: dict[str, Any] = {
        "question_no": str(raw["no"]).strip() if raw.get("no") is not None and str(raw["no"]).strip() else None,
        "question_type": qtype,
        "question": q_text,
        "options": opts,
        "correct_answer": a_text,
        "explanation": e_text,
        "knowledge_points": kps,
        "is_code_answer": is_code_answer,
        "_span_start": s_ln,
        "_span_end": e_ln,
    }
    raw_d = raw.get("d")
    if isinstance(raw_d, int) and not isinstance(raw_d, bool) and raw_d in (1, 2, 3):
        out_item["difficulty_layer"] = raw_d

    return out_item, consumed, field_errors


def _is_blank_value(val: Any) -> bool:
    return val is None or (isinstance(val, str) and not val.strip())


def _preserves_existing_working_fields(
    old_item: dict[str, Any] | None,
    new_item: dict[str, Any],
    *,
    allowed_failed_fields: set[str],
) -> bool:
    """非退化守卫：自愈/空洞复核不得将原本有效且无错的非空字段抹空。"""
    if old_item is None:
        return True
    old_opts = old_item.get("options")
    new_opts = new_item.get("options")
    if (
        isinstance(old_opts, dict)
        and len(old_opts) >= 2
        and "o_re" not in allowed_failed_fields
        and (not isinstance(new_opts, dict) or len(new_opts) < 2)
    ):
        return False
    if (
        old_item.get("correct_answer")
        and "a_re" not in allowed_failed_fields
        and not new_item.get("correct_answer")
    ):
        return False
    if (
        old_item.get("explanation")
        and "e_re" not in allowed_failed_fields
        and not new_item.get("explanation")
    ):
        return False
    return True


def _completeness_score(item: dict[str, Any]) -> float:
    """单调无触顶完整性打分（使用 log1p 消除超长解答题饱和盲区）。"""
    q = str(item.get("question") or "")
    opts = item.get("options")
    ans = item.get("correct_answer")
    expl = item.get("explanation")
    s_ln = item.get("_span_start")
    e_ln = item.get("_span_end")
    span_lines = (
        (e_ln - s_ln)
        if (isinstance(s_ln, int) and isinstance(e_ln, int) and e_ln >= s_ln)
        else 0
    )
    return (
        (2.0 if isinstance(opts, dict) and len(opts) >= 2 else 0.0)
        + (2.0 if ans else 0.0)
        + 0.35 * math.log1p(len(str(ans or "")))
        + (1.2 if expl else 0.0)
        + 0.20 * math.log1p(len(str(expl or "")))
        + 0.35 * math.log1p(len(q))
        + 0.25 * math.log1p(max(0, span_lines))
    )


def _norm_text(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "").lower())


def _is_substantive_item(item: dict[str, Any]) -> bool:
    opts = item.get("options")
    return bool(item.get("correct_answer")) or (isinstance(opts, dict) and len(opts) >= 2)


def merge_chunks_by_line_intervals(
    chunk_results: list[tuple[NumberedChunk, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """纯数学跨分片行区间去重（零格式假设）：

    1. 严格限定仅跨分片去重（`existing["_chunk_seq"] < cur_chunk_seq`），绝不互杀同分片共用材料兄弟题；
    2. 同行双题（`s1 == e1 == s2 == e2`）叠加题干归一化相似度 >= 0.65 防误合并；
    3. 区分单命中与多命中：多命中时仅当 `substantive_hits <= 1 and distinct_qnos <= 1` 且新得分更高时才清理残片，
       彻底防止后片偶发误合并两题吞掉前片多道完整真题；
    4. 无行区间条目（降级回退或测试直通条目）以所属分片起止行做稳定保序锚点，绝不甩尾。
    """
    merged: list[dict[str, Any]] = []
    prev_max_end = 0

    for chunk_seq, (chunk, items) in enumerate(chunk_results):
        has_overlap_with_prev = chunk.start_line <= prev_max_end

        for local_seq, raw_item in enumerate(items):
            item = dict(raw_item)
            item["_chunk_seq"] = chunk_seq
            item["_local_seq"] = local_seq
            item["_anchor_start"] = chunk.start_line
            item["_anchor_end"] = chunk.end_line

            s2 = item.get("_span_start")
            e2 = item.get("_span_end")

            if (
                has_overlap_with_prev
                and isinstance(s2, int)
                and isinstance(e2, int)
                and s2 <= prev_max_end
            ):
                if s2 > e2:
                    s2, e2 = e2, s2
                len2 = e2 - s2 + 1
                q2_norm = _norm_text(item.get("question", ""))

                hits: list[int] = []
                for idx, ex in enumerate(merged):
                    # 严格仅与更早分片条目比对，不互杀同分片兄弟题
                    if ex.get("_chunk_seq", -1) >= chunk_seq:
                        continue
                    s1 = ex.get("_span_start")
                    e1 = ex.get("_span_end")
                    if not (isinstance(s1, int) and isinstance(e1, int)):
                        continue
                    if s1 > e1:
                        s1, e1 = e1, s1
                    if e1 < chunk.start_line:
                        continue

                    ov = min(e1, e2) - max(s1, s2) + 1
                    if ov <= 0:
                        continue
                    len1 = e1 - s1 + 1
                    is_contained = (s2 >= s1 and e2 <= e1) or (s1 >= s2 and e1 <= e2)
                    overlap_ratio = ov / max(1, min(len1, len2))

                    if is_contained or overlap_ratio >= 0.5:
                        if s1 == e1 == s2 == e2:
                            q1_norm = _norm_text(ex.get("question", ""))
                            if not (
                                q1_norm
                                and q2_norm
                                and SequenceMatcher(None, q1_norm[:60], q2_norm[:60]).ratio() >= 0.65
                            ):
                                continue
                        hits.append(idx)

                if not hits:
                    merged.append(item)
                elif len(hits) == 1:
                    h_idx = hits[0]
                    if _completeness_score(item) > _completeness_score(merged[h_idx]):
                        merged[h_idx] = item
                else:
                    # 多命中防吞并守卫：只有旧命中实质属于单题被腰斩的碎片时才允许合并替换
                    hit_items = [merged[i] for i in hits]
                    substantive_hits = sum(1 for x in hit_items if _is_substantive_item(x))
                    distinct_qnos = len(
                        {
                            str(x.get("question_no")).strip()
                            for x in hit_items
                            if x.get("question_no") is not None and str(x.get("question_no")).strip()
                        }
                    )
                    max_old_score = max(_completeness_score(x) for x in hit_items)
                    if (
                        substantive_hits <= 1
                        and distinct_qnos <= 1
                        and _completeness_score(item) > max_old_score
                    ):
                        first_pos = hits[0]
                        hit_set = set(hits)
                        merged[first_pos] = item
                        merged = [x for i, x in enumerate(merged) if i == first_pos or i not in hit_set]
            else:
                merged.append(item)

        prev_max_end = max(prev_max_end, chunk.end_line)

    def _sort_key(it: dict[str, Any]) -> tuple[int, int, int, int]:
        s_ln = it.get("_span_start")
        e_ln = it.get("_span_end")
        if isinstance(s_ln, int) and isinstance(e_ln, int):
            return (s_ln, e_ln, int(it.get("_chunk_seq", 0)), int(it.get("_local_seq", 0)))
        return (
            int(it.get("_anchor_start", 10**9)),
            int(it.get("_anchor_end", 10**9)),
            int(it.get("_chunk_seq", 0)),
            int(it.get("_local_seq", 0)),
        )

    merged.sort(key=_sort_key)

    for it in merged:
        for k in _INTERNAL_ITEM_KEYS:
            it.pop(k, None)
    return merged


def _chunk_looks_like_questions(plain_text: str) -> bool:
    """判断返回空数组的分片是否明显含题目结构（仅用于触发最多 1 次确认重试，绝不误杀目录）。"""
    if len(plain_text) < _EMPTY_CHUNK_CONFIRM_MIN_CHARS:
        return False
    if _OPT_A_DETECT_RE.search(plain_text) and _OPT_B_DETECT_RE.search(plain_text):
        return True
    qnos = _QNO_DETECT_RE.findall(plain_text)
    return len(qnos) >= 3


def _sanitize_chunk_rules(raw_rules: Any) -> dict[str, dict[str, Any]]:
    """清洗分片局部 rules 字典：仅保留合法的正则字段（q_re/o_re/a_re/e_re），杜绝元字段污染。"""
    if not isinstance(raw_rules, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    for rule_id, rule_body in raw_rules.items():
        if not isinstance(rule_body, dict):
            continue
        rid = str(rule_id).strip()
        if not rid:
            continue
        entry: dict[str, Any] = {}
        for fk in _RULE_REGEX_FIELDS:
            val = rule_body.get(fk)
            if isinstance(val, str) and val.strip():
                entry[fk] = val
        if entry:
            cleaned[rid] = entry
    return cleaned


def _resolve_item_with_rules(
    raw: dict[str, Any],
    rules: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """将引用 `r` 的单题展开为具体正则字典；单题显式字段优先，显式 `null`/空串清空继承字段。"""
    resolved = dict(raw)
    rule_ref = resolved.pop("r", None)
    if not isinstance(rule_ref, str):
        return resolved
    base = rules.get(rule_ref.strip())
    if not base:
        return resolved
    for fk in _RULE_REGEX_FIELDS:
        if fk in raw:
            val = raw[fk]
            if val is None or (isinstance(val, str) and not val.strip()):
                resolved.pop(fk, None)
        elif fk in base:
            resolved[fk] = base[fk]
    return resolved


def _extract_chunk_payload(text: str) -> tuple[dict[str, dict[str, Any]], list[Any]] | None:
    """解析分片返回载荷：同时兼容新版 `{"rules": {...}, "items": [...]}` 与旧版扁平 JSON 数组 `[...]`。"""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    def _coerce(parsed: Any) -> tuple[dict[str, dict[str, Any]], list[Any]] | None:
        if isinstance(parsed, list):
            return {}, parsed
        if isinstance(parsed, dict):
            rules = _sanitize_chunk_rules(parsed.get("rules"))
            for k in ("items", "questions", "problems"):
                if isinstance(parsed.get(k), list):
                    return rules, parsed[k]
        return None

    try:
        res = _coerce(json.loads(cleaned))
        if res is not None:
            return res
    except json.JSONDecodeError:
        pass

    obj_start, obj_end = cleaned.find("{"), cleaned.rfind("}")
    arr_start, arr_end = cleaned.find("["), cleaned.rfind("]")
    candidates: list[tuple[int, int]] = []
    if obj_start != -1 and obj_end > obj_start and (arr_start == -1 or obj_start < arr_start):
        candidates.append((obj_start, obj_end))
        if arr_start != -1 and arr_end > arr_start:
            candidates.append((arr_start, arr_end))
    else:
        if arr_start != -1 and arr_end > arr_start:
            candidates.append((arr_start, arr_end))
        if obj_start != -1 and obj_end > obj_start:
            candidates.append((obj_start, obj_end))

    for s_pos, e_pos in candidates:
        try:
            res = _coerce(json.loads(cleaned[s_pos : e_pos + 1]))
            if res is not None:
                return res
        except json.JSONDecodeError:
            continue
    return None


def _extract_json_array(text: str) -> list[Any] | None:
    payload = _extract_chunk_payload(text)
    return payload[1] if payload is not None else None


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def _passthrough_legacy_item(raw: dict[str, Any]) -> dict[str, Any]:
    """兼容历史测试桩直接返回的完整题目 dict，同时清洗三字段中的 <mark> 标签。"""
    out = dict(raw)
    for field_name in ("question", "correct_answer", "explanation"):
        val = out.get(field_name)
        if isinstance(val, str):
            out[field_name] = strip_visual_mark_tags(val).strip()
    return out


async def parse_text_with_item_regex(
    raw_text: str,
    *,
    warnings: list[str] | None = None,
    on_progress: Callable[[int, int, int, int], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    chunk_fallback_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
) -> list[dict[str, Any]]:
    """Layer 3 统一入口：零格式假设每题建议正则解析器。"""
    import services.practice.importer as importer_mod
    from libs.exceptions import ValidationError
    from services.llm.errors import is_fatal_llm_error
    from services.practice.importer import ImportJobCancelledError, LLMUnavailableError
    from services.practice.json_spec_parser import is_mock_llm_client

    if client is None:
        try:
            client = importer_mod.get_llm_client()
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc)
            raise LLMUnavailableError(fatal_msg if fatal else f"LLM client unavailable: {exc}") from exc

    if is_mock_llm_client(client):
        exc = LLMUnavailableError("Mock LLM client cannot parse text with item regex parser")
        exc.is_mock_client = True  # type: ignore[attr-defined]
        raise exc

    max_chars = int(getattr(importer_mod, "LLM_CHUNK_MAX_CHARS", 5200) or 5200)
    max_attempts = max(1, int(getattr(importer_mod, "LLM_CHUNK_MAX_ATTEMPTS", 3) or 3))
    raw_retry_base = getattr(importer_mod, "LLM_CHUNK_RETRY_BASE_SECONDS", 1.5)
    retry_base = 1.5 if raw_retry_base is None else max(0.0, float(raw_retry_base))
    timeout_sec = float(getattr(importer_mod, "LLM_CHUNK_TIMEOUT_SECONDS", 120.0) or 120.0)
    eff_conc = importer_mod.resolve_import_llm_concurrency(max_concurrency)
    fallback_fn = chunk_fallback_fn or importer_mod._parse_plain_text_items

    lines, lines_by_no = number_nonempty_lines(raw_text)
    chunks = chunk_numbered_lines(lines, max_chars=max_chars)
    total_chunks = len(chunks)
    if total_chunks == 0:
        return []

    if on_progress is not None:
        await on_progress(0, total_chunks, 0, 0)

    sem = semaphore if semaphore is not None else asyncio.Semaphore(max(1, eff_conc))
    completed_chunks = 0
    extracted_so_far = 0
    failed_so_far = 0
    progress_lock = asyncio.Lock()
    fatal_abort_exc: LLMUnavailableError | None = None

    def _check_cancel(stage_msg: str) -> None:
        if fatal_abort_exc is not None:
            raise fatal_abort_exc
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError(stage_msg)

    def _record_fatal_and_raise(exc: Exception) -> None:
        nonlocal fatal_abort_exc
        fatal, fatal_msg = is_fatal_llm_error(exc, client)
        if fatal:
            err = LLMUnavailableError(fatal_msg)
            fatal_abort_exc = err
            raise err from exc

    async def _chat_once(system_prompt: str, user_msg: str, stage_msg: str) -> str:
        """单点加锁契约：sem 仅包裹单次 LLM 请求，严禁跨编排/重试持有。"""
        _check_cancel(stage_msg)
        async with sem:
            _check_cancel(stage_msg)
            try:
                response_text, _ = await asyncio.wait_for(
                    client.chat(system_prompt, user_msg, temperature=0.0),
                    timeout=timeout_sec,
                )
            except (ImportJobCancelledError, LLMUnavailableError):
                raise
            except Exception as exc:
                _record_fatal_and_raise(exc)
                raise
        return response_text or ""

    async def _heal_failed_regex_item(
        raw: dict[str, Any],
        old_item: dict[str, Any] | None,
        slice_lines: list[str],
        slice_text: str,
        s_ln: int,
        e_ln: int,
        field_errors: dict[str, str],
    ) -> dict[str, Any] | None:
        """确定性字段正则自愈：仅修复明确报错字段，严禁覆写无关完好字段。"""
        _check_cancel("Import job cancelled during single-item regex heal")
        rel_numbered = "\n".join(f"R{i}|{line}" for i, line in enumerate(slice_lines))
        prev_spec = {
            k: raw.get(k)
            for k in ("no", "t", "q_re", "o_re", "a_re", "a_val", "e_re", "code", "kp", "d")
            if raw.get(k) is not None
        }
        user_msg = (
            f"Question slice (R0..R{len(slice_lines) - 1}):\n{rel_numbered}\n\n"
            f"Previous spec:\n{json.dumps(prev_spec, ensure_ascii=False)}\n\n"
            f"Deterministic regex failures:\n{json.dumps(field_errors, ensure_ascii=False)}\n\n"
            "Fix the broken regex field(s) so they match this exact slice cleanly."
        )
        try:
            resp = await _chat_once(
                _FIELD_HEAL_PROMPT,
                user_msg,
                "Import job cancelled during single-item regex heal",
            )
        except (ImportJobCancelledError, LLMUnavailableError):
            raise
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                raise LLMUnavailableError(fatal_msg) from exc
            logger.debug("Single-item regex heal failed (%s)", type(exc).__name__)
            return None

        parsed = _extract_json_object(resp)
        if parsed is None:
            return None

        clearable = set(field_errors.keys())
        if "a_re" in field_errors:
            clearable.add("a_val")
        if "o_re" in field_errors:
            clearable.add("t")

        merged_raw = dict(raw)
        for k in ("no", "t", "q_re", "o_re", "a_re", "a_val", "e_re", "code", "kp", "d"):
            if k not in parsed:
                continue
            new_val = parsed[k]
            if k not in clearable and _is_blank_value(new_val):
                continue
            merged_raw[k] = new_val

        healed_item, _, remaining_errs = _evaluate_item_regexes(merged_raw, slice_text, s_ln, e_ln)
        if healed_item is None:
            return None

        # 仅当原题干失败（old_item is None）或错误数严格减少，且未抹空原完好字段时才采纳
        if old_item is not None and len(remaining_errs) >= len(field_errors):
            return None
        if not _preserves_existing_working_fields(
            old_item,
            healed_item,
            allowed_failed_fields=set(field_errors.keys()),
        ):
            return None

        healed_item["_field_healed"] = True
        return healed_item

    async def _review_interior_gap_item(
        raw: dict[str, Any],
        old_item: dict[str, Any],
        slice_lines: list[str],
        slice_text: str,
        s_ln: int,
        e_ln: int,
        gap_indices: list[int],
    ) -> dict[str, Any] | None:
        """纯拓扑连续 >= 2 行中间夹心空洞中性复核（防退化、防抹空）。"""
        _check_cancel("Import job cancelled during interior-gap review")
        rel_numbered = "\n".join(f"R{i}|{line}" for i, line in enumerate(slice_lines))
        uncov_desc = ", ".join(f"R{i}" for i in gap_indices)
        prev_spec = {
            k: raw.get(k)
            for k in ("no", "t", "q_re", "o_re", "a_re", "a_val", "e_re", "code", "kp", "d")
            if raw.get(k) is not None
        }
        user_msg = (
            f"Question slice (R0..R{len(slice_lines) - 1}):\n{rel_numbered}\n\n"
            f"Previous spec:\n{json.dumps(prev_spec, ensure_ascii=False)}\n\n"
            f"Uncovered contiguous interior lines: {uncov_desc}\n"
            "Decide whether these lines belong to any question field and fix the regex if so."
        )
        try:
            resp = await _chat_once(
                _INTERIOR_GAP_REVIEW_PROMPT,
                user_msg,
                "Import job cancelled during interior-gap review",
            )
        except (ImportJobCancelledError, LLMUnavailableError):
            raise
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                raise LLMUnavailableError(fatal_msg) from exc
            logger.debug("Interior-gap review failed (%s)", type(exc).__name__)
            return None

        parsed = _extract_json_object(resp)
        if parsed is None or parsed.get("keep_original") is True:
            return None

        merged_raw = dict(raw)
        for k in ("no", "t", "q_re", "o_re", "a_re", "a_val", "e_re", "code", "kp", "d"):
            if k not in parsed:
                continue
            new_val = parsed[k]
            if _is_blank_value(new_val):
                continue
            merged_raw[k] = new_val

        revised_item, _, new_errs = _evaluate_item_regexes(merged_raw, slice_text, s_ln, e_ln)
        if revised_item is None or new_errs:
            return None
        if not _preserves_existing_working_fields(
            old_item,
            revised_item,
            allowed_failed_fields=set(),
        ):
            return None

        revised_item["_interior_gap_revised"] = True
        return revised_item

    async def _assemble_chunk(
        raw_arr: list[Any],
        c: NumberedChunk,
        rules: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]] | None, str]:
        slots: list[dict[str, Any] | None] = []
        heal_jobs: list[tuple[int, dict[str, Any], dict[str, Any] | None, list[str], str, int, int, dict[str, str]]] = []
        gap_jobs: list[tuple[int, dict[str, Any], dict[str, Any], list[str], str, int, int, list[int]]] = []
        hard_q_drops = 0
        total_items = 0
        chunk_rules = rules or {}

        for raw_entry in raw_arr:
            if not isinstance(raw_entry, dict):
                hard_q_drops += 1
                total_items += 1
                continue

            # 直通兼容：历史测试桩直接返回旧版全量题目 dict（不含 lines/q_re/r，含非空 question）
            if (
                "lines" not in raw_entry
                and "q_re" not in raw_entry
                and "r" not in raw_entry
                and isinstance(raw_entry.get("question"), str)
                and raw_entry.get("question", "").strip()
            ):
                total_items += 1
                slots.append(_passthrough_legacy_item(raw_entry))
                continue

            raw = _resolve_item_with_rules(raw_entry, chunk_rules)
            total_items += 1
            span = raw.get("lines")
            if isinstance(span, int) and not isinstance(span, bool):
                s_ln = e_ln = span
            elif (
                isinstance(span, list)
                and len(span) == 2
                and all(isinstance(x, int) and not isinstance(x, bool) for x in span)
            ):
                s_ln, e_ln = span[0], span[1]
                if s_ln > e_ln:
                    s_ln, e_ln = e_ln, s_ln
            elif (
                isinstance(span, list)
                and len(span) == 1
                and isinstance(span[0], int)
                and not isinstance(span[0], bool)
            ):
                s_ln = e_ln = span[0]
            else:
                hard_q_drops += 1
                continue

            if s_ln < c.start_line or e_ln > c.end_line:
                hard_q_drops += 1
                continue

            slice_lines = [lines_by_no[i] for i in range(s_ln, e_ln + 1) if i in lines_by_no]
            if not slice_lines:
                hard_q_drops += 1
                continue
            slice_text = "\n".join(slice_lines)
            if len(slice_text) > _MAX_SLICE_CHARS:
                # 超长切片不送入自愈（自愈不修改 lines），直接计入 hard_q_drops
                hard_q_drops += 1
                continue

            item, consumed, field_errors = _evaluate_item_regexes(raw, slice_text, s_ln, e_ln)
            if item is None:
                hard_q_drops += 1

            slot_idx = len(slots)
            slots.append(item)

            if field_errors:
                heal_jobs.append((slot_idx, raw, item, slice_lines, slice_text, s_ln, e_ln, field_errors))
            elif item is not None:
                gap_lines = _detect_contiguous_interior_gap(slice_lines, consumed)
                if gap_lines:
                    gap_jobs.append((slot_idx, raw, item, slice_lines, slice_text, s_ln, e_ln, gap_lines))

        # 整片拒片双阈值：高丢题率或批量单题自愈风暴直接拒片走整片重试/对半切
        if total_items > 0 and (hard_q_drops / total_items) > _HARD_DROP_RATIO_LIMIT:
            return None, f"high dropped item ratio ({hard_q_drops}/{total_items})"
        if total_items >= _HEAL_STORM_MIN_ITEMS and (len(heal_jobs) / total_items) > _HEAL_STORM_RATIO_LIMIT:
            return None, f"high field-heal ratio ({len(heal_jobs)}/{total_items})"

        if heal_jobs:
            async def _run_heal(
                job: tuple[int, dict[str, Any], dict[str, Any] | None, list[str], str, int, int, dict[str, str]]
            ) -> tuple[int, dict[str, Any] | None]:
                pos, raw_d, old_it, sl, st, s_l, e_l, errs = job
                healed = await _heal_failed_regex_item(raw_d, old_it, sl, st, s_l, e_l, errs)
                return pos, healed

            heal_tasks = [asyncio.create_task(_run_heal(j)) for j in heal_jobs]
            try:
                heal_outcomes = await asyncio.gather(*heal_tasks)
            except BaseException:
                for t in heal_tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*heal_tasks, return_exceptions=True)
                raise
            for pos, healed in heal_outcomes:
                if healed is not None:
                    slots[pos] = healed

        if gap_jobs:
            async def _run_gap(
                job: tuple[int, dict[str, Any], dict[str, Any], list[str], str, int, int, list[int]]
            ) -> tuple[int, dict[str, Any] | None]:
                pos, raw_d, old_it, sl, st, s_l, e_l, g_idx = job
                revised = await _review_interior_gap_item(raw_d, old_it, sl, st, s_l, e_l, g_idx)
                return pos, revised

            gap_tasks = [asyncio.create_task(_run_gap(j)) for j in gap_jobs]
            try:
                gap_outcomes = await asyncio.gather(*gap_tasks)
            except BaseException:
                for t in gap_tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*gap_tasks, return_exceptions=True)
                raise
            for pos, revised in gap_outcomes:
                if revised is not None:
                    slots[pos] = revised

        return [it for it in slots if it is not None], ""

    async def _call_llm_for_chunk(c: NumberedChunk, extra_hint: str = "") -> tuple[list[dict[str, Any]] | None, str]:
        # user_msg 必须以 c.numbered_text 开头（对齐历史测试桩 msg[:24] 契约）
        msg = (
            f"{c.numbered_text}\n\n"
            f"Extract all complete real questions within lines {c.start_line}..{c.end_line} "
            'as compact JSON `{"rules": {...}, "items": [...]}` (reuse shared chunk-local regex rules via `"r"`).'
        )
        if extra_hint:
            msg += f"\n\n{extra_hint}"
        response_text = await _chat_once(
            _SYSTEM_PROMPT_ITEM_REGEX,
            msg,
            "Import job cancelled during item-regex parsing",
        )
        payload = _extract_chunk_payload(response_text)
        if payload is None:
            return None, "invalid JSON payload"
        chunk_rules, raw_arr = payload
        return await _assemble_chunk(raw_arr, c, chunk_rules)

    async def _process_one_chunk(
        idx: int,
        chunk: NumberedChunk,
    ) -> tuple[int, list[tuple[NumberedChunk, list[dict[str, Any]]]], bool]:
        nonlocal completed_chunks, extracted_so_far, failed_so_far
        chunk_pairs: list[tuple[NumberedChunk, list[dict[str, Any]]]] | None = None
        last_err = ""

        for attempt in range(max_attempts):
            _check_cancel("Import job cancelled during item-regex parsing")
            try:
                cand, err = await _call_llm_for_chunk(chunk)
                if cand is not None:
                    # 合法空数组保护：仅当明显含题目结构时最多做 1 次确认重试，绝不误杀目录/前言
                    if len(cand) == 0 and _chunk_looks_like_questions(chunk.plain_text):
                        _check_cancel("Import job cancelled during empty-chunk confirm")
                        try:
                            retry_cand, _ = await _call_llm_for_chunk(
                                chunk,
                                extra_hint=(
                                    "Double-check: this chunk appears to contain numbered questions or options. "
                                    "If complete real questions exist, extract them; otherwise return []."
                                ),
                            )
                            if retry_cand is not None:
                                cand = retry_cand
                        except (ImportJobCancelledError, LLMUnavailableError):
                            raise
                        except Exception as exc:
                            fatal, fatal_msg = is_fatal_llm_error(exc, client)
                            if fatal:
                                raise LLMUnavailableError(fatal_msg) from exc
                        if len(cand) == 0 and warnings is not None:
                            warnings.append(f"item_regex_empty_chunk_trusted:{idx + 1}")
                    chunk_pairs = [(chunk, cand)]
                    break
                last_err = err
            except (ImportJobCancelledError, LLMUnavailableError):
                raise
            except Exception as exc:
                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    raise LLMUnavailableError(fatal_msg) from exc
                last_err = str(exc)

            if attempt + 1 < max_attempts:
                _check_cancel("Import job cancelled during retry sleep")
                delay = retry_base * (2**attempt)
                if delay > 0:
                    await asyncio.sleep(delay)

        # 单片重试仍失败 -> 带中点重叠的对半切分继续走 LLM（严禁直接静默降级规则）
        if chunk_pairs is None:
            halves = _split_numbered_chunk_in_half(chunk)
            if halves is not None:
                half_pairs: list[tuple[NumberedChunk, list[dict[str, Any]]]] = []
                halves_ok = True
                for h_chunk in halves:
                    h_items: list[dict[str, Any]] | None = None
                    for h_attempt in range(2):
                        _check_cancel("Import job cancelled during half-split retry")
                        try:
                            cand, err = await _call_llm_for_chunk(h_chunk)
                            if cand is not None:
                                h_items = cand
                                break
                            last_err = err
                        except (ImportJobCancelledError, LLMUnavailableError):
                            raise
                        except Exception as exc:
                            fatal, fatal_msg = is_fatal_llm_error(exc, client)
                            if fatal:
                                raise LLMUnavailableError(fatal_msg) from exc
                            last_err = str(exc)
                        if h_attempt == 0 and retry_base > 0:
                            _check_cancel("Import job cancelled during half-split retry sleep")
                            await asyncio.sleep(retry_base)
                    if h_items is None:
                        halves_ok = False
                        break
                    half_pairs.append((h_chunk, h_items))
                if halves_ok:
                    chunk_pairs = half_pairs

        succeeded = chunk_pairs is not None
        out_pairs = chunk_pairs if chunk_pairs is not None else []
        out_count = sum(len(its) for _, its in out_pairs)
        async with progress_lock:
            completed_chunks += 1
            if succeeded:
                extracted_so_far += out_count
            else:
                failed_so_far += 1
            if on_progress is not None:
                await on_progress(completed_chunks, total_chunks, extracted_so_far, failed_so_far)

        if not succeeded:
            logger.warning(
                "Layer 3 item-regex chunk %d/%d failed after retries+half-split: %s",
                idx + 1,
                total_chunks,
                last_err,
            )
        return idx, out_pairs, succeeded

    tasks = [asyncio.create_task(_process_one_chunk(i, c)) for i, c in enumerate(chunks)]
    try:
        raw_results = await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    raw_results.sort(key=lambda x: x[0])

    llm_succeeded = sum(1 for _, _, ok in raw_results if ok)
    failed_indices = [idx for idx, _, ok in raw_results if not ok]

    if llm_succeeded == 0:
        raise LLMUnavailableError("All Layer 3 item-regex chunks failed")

    if failed_indices:
        if raise_on_llm_unavailable:
            raise LLMUnavailableError(
                f"Layer 3 item-regex parsing failed on {len(failed_indices)}/{total_chunks} chunk(s): "
                f"{[i + 1 for i in failed_indices]}"
            )
        # 仅在显式允许降级时对失败分片回退规则解析，并容错截断 JSON 等异常
        final_pairs: list[tuple[NumberedChunk, list[dict[str, Any]]]] = []
        for idx, sub_pairs, ok in raw_results:
            if ok:
                final_pairs.extend(sub_pairs)
            else:
                if warnings is not None:
                    warnings.append(f"llm_chunk_fallback:{idx + 1}")
                try:
                    fb_items = fallback_fn(chunks[idx].plain_text)
                except (ValidationError, ValueError, json.JSONDecodeError) as fb_exc:
                    logger.warning("Chunk %d fallback parser raised %s", idx + 1, type(fb_exc).__name__)
                    if warnings is not None:
                        warnings.append(f"llm_chunk_fallback_failed:{idx + 1}")
                    fb_items = []
                final_pairs.append((chunks[idx], fb_items))
        return merge_chunks_by_line_intervals(final_pairs)

    all_pairs: list[tuple[NumberedChunk, list[dict[str, Any]]]] = []
    for _, sub_pairs, _ in raw_results:
        all_pairs.extend(sub_pairs)
    return merge_chunks_by_line_intervals(all_pairs)
