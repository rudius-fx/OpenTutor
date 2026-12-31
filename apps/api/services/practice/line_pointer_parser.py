"""[Deprecated - 已由 item_regex_parser.py 替代，仅保留导出符号供历史单测兼容]

原 Layer 3：非结构化文本无损原子换行 + 滑动重叠窗口 + 行号指针拆题器。

核心理念：
- 本地将同行紧凑排版的多选项无损拆成独立行并赋予全局 1-based 行号；
- 相邻分片保留滑动重叠区（受 `overlap_lines=18` 与 `overlap_chars <= max_chars // 3` 双上限约束），彻底消除跨分片腰斩断题；
- LLM 仅输出极简行号指针 JSON（严禁复述长题干、公式与多步解答），Python 本地原样拼接并做防泄题清洗；
- 合法空数组 `[]` 信任 LLM（绝不误杀纯目录/说明分片）；真正失败时重试 + 半切，且在 `raise_on_llm_unavailable=True` 下严禁静默降级。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Awaitable, Callable

from services.practice.annotation import strip_visual_mark_tags

logger = logging.getLogger(__name__)

_DEFAULT_OVERLAP_LINES = 18
_DEFAULT_MAX_LINES_PER_CHUNK = 100
_INVALID_REF_RATIO_LIMIT = 0.30
_EMPTY_CHUNK_CONFIRM_MIN_CHARS = 400
_GAP_MIN_LINES = 4
_MAX_GAPS_PER_CHUNK = 3

# 仅在纯空白（含全角空格 \u3000）分隔的多选项同行排版中无损拆行（跳过代码块内部）
_INLINE_OPT_SPLIT_RE = re.compile(r"(?<=\S)[ \t\u3000]+(?=(?:<mark>)?[B-G][.、．]\s*\S)")
_INLINE_A_SPLIT_RE = re.compile(r"(?<=\S)[ \t\u3000]+(?=(?:<mark>)?A[.、．]\s*\S)")
_BOUNDARY_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s+|第[一二三四五六七八九十百千0-9]+[章节部分篇单元]\s*|\d{1,4}\s*[.、．]\s*\S|[（(]\d{1,3}[)）]\s*\S)"
)
_QNO_DETECT_RE = re.compile(r"(?m)^\s*\d{1,4}\s*[.、．]\s*\S")
_OPT_A_DETECT_RE = re.compile(r"(?:^|\s)(?:<mark>)?A[.、．]\s*\S")
_OPT_B_DETECT_RE = re.compile(r"(?:^|\s)(?:<mark>)?B[.、．]\s*\S")

_STEM_PREFIX_RE = re.compile(r"^(?:\*\*(?:题干|题目)(?:[（(]\d+[)）])?[：:]\*\*\s*|(?:题干|题目)(?:[（(]\d+[)）])?[：:]\s*)")
# 剥离题干行首纯题号前缀（如 "13. 下面..."、"89、以下..."、"2.6 假设..."），避免小数/年份误伤
_STEM_LEADING_QNO_RE = re.compile(r"^(?:\d{1,4}(?:\.\d{1,2})?\s*[.、．]\s+|\d{1,4}[、．]\s*|第\s*\d{1,4}\s*题[：:.\s]*)")
_SUBQ_FULLWIDTH_RE = re.compile(r"(?<=[^\n])[ \t\u3000]*(?=（\d{1,2}）)")
_SUBQ_HALFWIDTH_RE = re.compile(r"(?<=[^\n])[ \t\u3000]*(?=\(\d{1,2}\))")
_ANS_PREFIX_RE = re.compile(r"^(?:\*\*(?:参考)?答案[：:]\*\*\s*|(?:参考)?答案[：:]\s*)")
_EXP_PREFIX_RE = re.compile(r"^(?:\*\*解析[：:]\*\*\s*|解析[：:]\s*)")
_MD_LIST_BULLET_RE = re.compile(r"^[-*+]\s+")
_OPT_LETTER_PREFIX_RE = re.compile(r"^[A-Ga-g]\s*[.、．:：)\]]\s*")
_OUTER_BOLD_RE = re.compile(r"^\*\*(.+)\*\*$")
_EMBEDDED_ANS_RE = re.compile(r"([（(])\s*[A-Ga-g√×对错]+\s*([)）])")

_LLM_LINE_POINTER_PROMPT = """You are an expert exam question extractor.
The source text has been pre-split into 1-based numbered lines in format `LINE_NO|TEXT`.
Extract EVERY real question in this chunk as a compact JSON array of LINE-SPAN POINTERS.
NEVER copy/echo long question stems, formulas, or multi-step explanations — point to their line numbers instead!

Each JSON object in the array uses compact keys:
- "no": question number string (e.g. "1", "2.6"), or omit if none
- "t": "mc" | "select_all" | "tf" | "fill_blank" | "short_answer" | "coding"
- "q": stem pointer — single int `5`, inclusive range `[5, 8]`, or inline slice `{"line": 5, "after": "prefix", "before": "suffix"}`
- "o": options dict mapping letter to pointer, e.g. `{"A": 6, "B": 7, "C": 8, "D": 9}` (omit if no options)
- "a": correct answer — for mc/select_all/tf use short string directly (e.g. "B", "AC", "true"); for short_answer/coding/calculation, point "a" to the COMPLETE reference solution span `[start, end]` covering ALL formula, step-by-step derivation, and final answer lines (do NOT point only to the last short numeric line!). NOTE: if an option contains `<mark>...</mark>` highlight tags, that highlighted option is the correct answer!
- "e": explanation pointer (int, `[start, end]`, or `{"line": N, "after": "解析："}`) — for mc/select_all/tf/fill_blank point to explanation lines; for short_answer/coding/calculation omit "e" if the formula/steps/answer are already covered by "a", unless there is a separate conceptual commentary block.
- "kp": optional array of 1-3 short knowledge point tags
- "d": optional difficulty integer `1` (easy) | `2` (medium) | `3` (hard)
- "strip_ans_in_q": set `true` ONLY if the stem line itself embeds the answer letter inside parentheses like `(B)`

STRICT RULES:
1. Exclude chapter/section headings, prefaces, tables of contents, or notes that are NOT questions. If this chunk contains NO real questions, return `[]`.
2. Every line number you cite MUST exist in the provided chunk.
3. For inline slice `{"line": N, "after": "...", "before": "..."}`, the `after`/`before` substrings MUST appear verbatim on line `N`.
4. Output ONLY a valid compact JSON array (no markdown fences, no commentary)."""


@dataclass
class NumberedChunk:
    start_line: int
    end_line: int
    numbered_text: str
    plain_text: str


def atomic_presplit_and_number(text: str) -> tuple[list[str], dict[int, str]]:
    """无损原子切行并赋予全局 1-based 行号（跳过 Markdown 代码块）。"""
    lines: list[str] = []
    in_code = False
    for raw_line in (text or "").splitlines():
        s = raw_line.rstrip()
        if not s.strip():
            continue
        if s.lstrip().startswith("```"):
            in_code = not in_code
            lines.append(s)
            continue
        if in_code:
            lines.append(s)
            continue

        stripped = s.strip()
        # 若一行同时含 A. 与 B. 选项（纯空白分隔），无损拆成独立行
        if _OPT_A_DETECT_RE.search(stripped) and _OPT_B_DETECT_RE.search(stripped):
            # 若题干与 A. 在同一行且以空白分隔，先拆出 A. 之前的部分
            head_parts = _INLINE_A_SPLIT_RE.split(stripped, maxsplit=1)
            for hp in head_parts:
                hp_s = hp.strip()
                if not hp_s:
                    continue
                if _OPT_A_DETECT_RE.search(hp_s) and _OPT_B_DETECT_RE.search(hp_s):
                    for p in _INLINE_OPT_SPLIT_RE.split(hp_s):
                        if p.strip():
                            lines.append(p.strip())
                else:
                    lines.append(hp_s)
        else:
            lines.append(stripped)

    lines_by_no = {idx: line for idx, line in enumerate(lines, start=1)}
    return lines, lines_by_no


def chunk_numbered_lines(
    lines: list[str],
    *,
    max_chars: int = 5500,
    max_lines: int = _DEFAULT_MAX_LINES_PER_CHUNK,
    overlap_lines: int = _DEFAULT_OVERLAP_LINES,
) -> list[NumberedChunk]:
    """按字符上限与行数上限双约束切分编号行，保留滑动重叠区（杜绝单分片过密导致跳题及极小 max_chars 死循环）。"""
    if not lines:
        return []
    eff_max_chars = max(80, int(max_chars or 5500))
    eff_max_lines = max(10, int(max_lines or _DEFAULT_MAX_LINES_PER_CHUNK))
    max_overlap_chars = max(0, eff_max_chars // 3)
    n = len(lines)
    chunks: list[NumberedChunk] = []

    start_idx = 0  # 0-based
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

        # 若尚未到达全文末尾，在末尾 15% 窗口内优先寻找章节标题或题号起始行作为自然切界
        if end_idx < n and end_idx - start_idx >= 6:
            min_cut = start_idx + max(1, int((end_idx - start_idx) * 0.85))
            for cand in range(end_idx - 1, min_cut - 1, -1):
                if _BOUNDARY_HEADING_RE.match(lines[cand]):
                    end_idx = cand
                    break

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

        # 计算下一分片起点：同时受 overlap_lines 与 max_overlap_chars 双上限约束，且严格推进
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


def _unwrap_outer_bold(text: str) -> str:
    s = text.strip()
    m = _OUTER_BOLD_RE.match(s)
    if m:
        return m.group(1).strip()
    return s


def _format_inline_subquestions(text: str) -> str:
    """对挤在同一行的多小问题干（同时含（1）与（2）或 (1) 与 (2)）在各小问前补换行，跳过代码块。"""
    if not text or "```" in text:
        return text
    out_lines: list[str] = []
    for line in text.splitlines():
        if "（1）" in line and "（2）" in line:
            line = _SUBQ_FULLWIDTH_RE.sub("\n", line)
        elif "(1)" in line and "(2)" in line:
            line = _SUBQ_HALFWIDTH_RE.sub("\n", line)
        out_lines.append(line)
    return "\n".join(out_lines).strip()


def _clean_option_text(text: str) -> str:
    """防泄题清洗：剥离 <mark>、Markdown 列表符、整段外层加粗与选项字母前缀。"""
    s = strip_visual_mark_tags(text).strip()
    s = _MD_LIST_BULLET_RE.sub("", s).strip()
    s = _unwrap_outer_bold(s)
    s = _OPT_LETTER_PREFIX_RE.sub("", s).strip()
    s = _unwrap_outer_bold(s)
    return s


def _resolve_field(
    val: Any,
    lines_by_no: dict[int, str],
    *,
    field_kind: str = "generic",
) -> tuple[str | None, bool, int | None, int | None, bool]:
    """解析行号指针或短字符串。

    返回: `(text, is_invalid_ref, start_line, end_line, is_inline_slice)`。
    """
    if val is None:
        return None, False, None, None, False

    start_line: int | None = None
    end_line: int | None = None
    is_inline = False

    if isinstance(val, int) and not isinstance(val, bool):
        if val not in lines_by_no:
            return None, True, None, None, False
        raw_text = lines_by_no[val]
        start_line = end_line = val
    elif isinstance(val, list) and len(val) == 1 and isinstance(val[0], int) and not isinstance(val[0], bool):
        ln = val[0]
        if ln not in lines_by_no:
            return None, True, None, None, False
        raw_text = lines_by_no[ln]
        start_line = end_line = ln
    elif isinstance(val, list) and len(val) == 2 and all(isinstance(x, int) and not isinstance(x, bool) for x in val):
        s_no, e_no = val[0], val[1]
        if s_no > e_no:
            s_no, e_no = e_no, s_no
        matched = [lines_by_no[i] for i in range(s_no, e_no + 1) if i in lines_by_no]
        if not matched:
            return None, True, None, None, False
        raw_text = "\n".join(matched)
        start_line, end_line = s_no, e_no
    elif isinstance(val, dict) and "line" in val:
        try:
            ln = int(val["line"])
        except (TypeError, ValueError):
            return None, True, None, None, False
        if ln not in lines_by_no:
            return None, True, None, None, False
        line_txt = lines_by_no[ln]
        after = str(val.get("after") or "")
        before = str(val.get("before") or "")
        # 行内切片失配严格判无效，绝不静默返回整行
        if after:
            if after not in line_txt:
                return None, True, None, None, True
            line_txt = line_txt.split(after, 1)[1]
        if before:
            if before not in line_txt:
                return None, True, None, None, True
            line_txt = line_txt.split(before, 1)[0]
        raw_text = line_txt
        start_line = end_line = ln
        is_inline = True
    elif isinstance(val, str):
        raw_text = val
    else:
        return None, True, None, None, False

    if field_kind == "option":
        cleaned = _clean_option_text(raw_text)
    else:
        cleaned = strip_visual_mark_tags(raw_text).strip()
        if field_kind == "stem":
            cleaned = _STEM_PREFIX_RE.sub("", cleaned).strip()
            cleaned = _STEM_LEADING_QNO_RE.sub("", cleaned).strip()
            cleaned = _format_inline_subquestions(cleaned)
        elif field_kind == "answer":
            cleaned = _ANS_PREFIX_RE.sub("", cleaned).strip()
        elif field_kind == "explanation":
            cleaned = _EXP_PREFIX_RE.sub("", cleaned).strip()

    if not cleaned:
        return None, (start_line is not None), start_line, end_line, is_inline
    return cleaned, False, start_line, end_line, is_inline


def assemble_pointer_items(
    raw_items: list[Any],
    lines_by_no: dict[int, str],
) -> tuple[list[dict[str, Any]], int, int]:
    """将 LLM 输出的指针数组本地组装为标准题目列表。

    返回: `(assembled_items, invalid_ref_count, total_pointer_items)`。
    直通兼容：若某条 dict 不含 `"q"` 但含非空字符串 `"question"`（完整旧格式），直接规范化透传。
    """
    assembled: list[dict[str, Any]] = []
    invalid_refs = 0
    total_pointer_items = 0

    for item in raw_items:
        if not isinstance(item, dict):
            invalid_refs += 1
            total_pointer_items += 1
            continue

        # 直通兼容：LLM（或测试桩）直接返回旧版全量题目 dict
        if "q" not in item and isinstance(item.get("question"), str) and item.get("question", "").strip():
            passthrough = dict(item)
            passthrough["question"] = strip_visual_mark_tags(passthrough["question"]).strip()
            assembled.append(passthrough)
            continue

        total_pointer_items += 1
        q_text, q_inv, q_start, q_end, q_inline = _resolve_field(item.get("q"), lines_by_no, field_kind="stem")
        if q_inv or not q_text:
            invalid_refs += 1
            continue

        if item.get("strip_ans_in_q") and item.get("a"):
            q_text = _EMBEDDED_ANS_RE.sub(r"\1  \2", q_text)

        opts_raw = item.get("o")
        opts: dict[str, str] | None = None
        opt_had_invalid = False
        span_end = q_end or q_start
        if isinstance(opts_raw, dict) and opts_raw:
            opts = {}
            for k, v in opts_raw.items():
                ov, o_inv, _, o_end, _ = _resolve_field(v, lines_by_no, field_kind="option")
                if o_inv:
                    opt_had_invalid = True
                elif ov:
                    opts[str(k).strip().upper()] = ov
                    if o_end is not None and (span_end is None or o_end > span_end):
                        span_end = o_end
            if not opts:
                opts = None

        ans_text, a_inv, _, a_end, _ = _resolve_field(item.get("a"), lines_by_no, field_kind="answer")
        exp_text, e_inv, _, e_end, _ = _resolve_field(item.get("e"), lines_by_no, field_kind="explanation")
        for end_cand in (a_end, e_end):
            if end_cand is not None and (span_end is None or end_cand > span_end):
                span_end = end_cand
        if opt_had_invalid or a_inv or e_inv:
            invalid_refs += 1

        qtype = str(item.get("t") or ("mc" if opts else "short_answer")).strip().lower()
        if qtype == "true_false":
            qtype = "tf"

        raw_kp = item.get("kp")
        kps = (
            [str(x).strip() for x in raw_kp if str(x or "").strip()]
            if isinstance(raw_kp, list)
            else []
        )

        out_item: dict[str, Any] = {
            "question_no": str(item["no"]).strip() if item.get("no") is not None and str(item.get("no")).strip() else None,
            "question_type": qtype,
            "question": q_text,
            "options": opts,
            "correct_answer": ans_text,
            "explanation": exp_text,
            "knowledge_points": kps,
            "_q_start_line": q_start,
            "_q_end_line": q_end,
            "_span_end_line": span_end,
            "_is_inline_slice": q_inline,
        }
        raw_d = item.get("d")
        if isinstance(raw_d, int) and not isinstance(raw_d, bool) and raw_d in (1, 2, 3):
            out_item["difficulty_layer"] = raw_d
        assembled.append(out_item)

    return assembled, invalid_refs, total_pointer_items


def _completeness_score(item: dict[str, Any]) -> float:
    return (
        (2.0 if item.get("options") else 0.0)
        + (2.0 if item.get("correct_answer") else 0.0)
        + (1.5 if item.get("explanation") else 0.0)
        + min(1.0, len(str(item.get("question") or "")) / 1000.0)
    )


def _norm_prefix(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "").lower())[:24]


def merge_overlapping_chunk_items(
    chunk_results: list[tuple[NumberedChunk, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """合并多片结果：仅在相邻分片的重叠行区间内按起始行号与题干一致性精确去重，保留更完整条目。"""
    merged: list[dict[str, Any]] = []
    prev_end_line = 0

    for chunk, items in chunk_results:
        ov_start = chunk.start_line
        ov_end = prev_end_line

        for item in items:
            q_start = item.get("_q_start_line")
            is_inline = bool(item.get("_is_inline_slice"))
            replaced = False

            if isinstance(q_start, int) and ov_end >= ov_start and ov_start <= q_start <= ov_end:
                # 仅在重叠行区间内检查与已有条目的冲突
                cur_prefix = _norm_prefix(item.get("question", ""))
                for idx in range(len(merged) - 1, -1, -1):
                    existing = merged[idx]
                    ex_start = existing.get("_q_start_line")
                    if ex_start != q_start:
                        continue
                    ex_inline = bool(existing.get("_is_inline_slice"))
                    if not (is_inline or ex_inline):
                        same_q = True
                    else:
                        ex_prefix = _norm_prefix(existing.get("question", ""))
                        same_q = (
                            bool(cur_prefix and ex_prefix)
                            and SequenceMatcher(None, cur_prefix, ex_prefix).ratio() >= 0.75
                        )
                    if same_q:
                        if _completeness_score(item) > _completeness_score(existing):
                            merged[idx] = item
                        replaced = True
                        break

            if not replaced:
                merged.append(item)

        prev_end_line = max(prev_end_line, chunk.end_line)

    # 清除内部临时元数据键
    for item in merged:
        item.pop("_q_start_line", None)
        item.pop("_q_end_line", None)
        item.pop("_span_end_line", None)
        item.pop("_is_inline_slice", None)
    return merged


def find_uncovered_question_gaps(
    chunk: NumberedChunk,
    items: list[dict[str, Any]],
    lines_by_no: dict[int, str],
) -> list[tuple[int, int]]:
    """0 Token 本地行空洞检测：找出分片内未被任何已提取题目覆盖且含疑似题目结构的连续行区间。"""
    pointer_items = [it for it in items if isinstance(it.get("_q_start_line"), int)]
    if not pointer_items:
        return []

    covered: set[int] = set()
    for it in pointer_items:
        s = it["_q_start_line"]
        e = it.get("_span_end_line") or it.get("_q_end_line") or s
        if isinstance(s, int) and isinstance(e, int):
            if s > e:
                s, e = e, s
            for ln in range(max(chunk.start_line, s), min(chunk.end_line, e) + 1):
                covered.add(ln)

    gaps: list[tuple[int, int]] = []
    run_start: int | None = None
    for ln in range(chunk.start_line, chunk.end_line + 1):
        if ln not in covered:
            if run_start is None:
                run_start = ln
        else:
            if run_start is not None:
                run_end = ln - 1
                if run_end - run_start + 1 >= _GAP_MIN_LINES:
                    gap_text = "\n".join(lines_by_no.get(i, "") for i in range(run_start, run_end + 1))
                    if (_OPT_A_DETECT_RE.search(gap_text) and _OPT_B_DETECT_RE.search(gap_text)) or bool(
                        _QNO_DETECT_RE.search(gap_text)
                    ):
                        gaps.append((max(chunk.start_line, run_start - 1), min(chunk.end_line, run_end + 1)))
                run_start = None
    if run_start is not None:
        run_end = chunk.end_line
        if run_end - run_start + 1 >= _GAP_MIN_LINES:
            gap_text = "\n".join(lines_by_no.get(i, "") for i in range(run_start, run_end + 1))
            if _OPT_A_DETECT_RE.search(gap_text) and _OPT_B_DETECT_RE.search(gap_text):
                gaps.append((max(chunk.start_line, run_start - 1), run_end))

    return gaps[:_MAX_GAPS_PER_CHUNK]


def _chunk_looks_like_questions(plain_text: str) -> bool:
    """判断返回空数组的分片是否明显包含题目结构（仅用于触发最多 1 次确认重试，绝不误杀目录）。"""
    if len(plain_text) < _EMPTY_CHUNK_CONFIRM_MIN_CHARS:
        return False
    if _OPT_A_DETECT_RE.search(plain_text) and _OPT_B_DETECT_RE.search(plain_text):
        return True
    qnos = _QNO_DETECT_RE.findall(plain_text)
    return len(qnos) >= 3


def _split_numbered_chunk_in_half(chunk: NumberedChunk) -> tuple[NumberedChunk, NumberedChunk] | None:
    """将失败的编号分片按行对半切分（保留原始全局行号）。"""
    if len(chunk.numbered_text) <= 1200:
        return None
    num_lines = chunk.numbered_text.splitlines()
    plain_lines = chunk.plain_text.splitlines()
    if len(num_lines) < 4 or len(num_lines) != len(plain_lines):
        return None
    mid = len(num_lines) // 2
    left_end_no = chunk.start_line + mid - 1
    right_start_no = chunk.start_line + mid
    left = NumberedChunk(
        start_line=chunk.start_line,
        end_line=left_end_no,
        numbered_text="\n".join(num_lines[:mid]),
        plain_text="\n".join(plain_lines[:mid]),
    )
    right = NumberedChunk(
        start_line=right_start_no,
        end_line=chunk.end_line,
        numbered_text="\n".join(num_lines[mid:]),
        plain_text="\n".join(plain_lines[mid:]),
    )
    return left, right


def _extract_json_array(text: str) -> list[Any] | None:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            for k in ("items", "questions", "problems"):
                if isinstance(parsed.get(k), list):
                    return parsed[k]
    except json.JSONDecodeError:
        pass
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


async def parse_text_with_line_pointers(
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
    """Layer 3 独立入口：无损原子换行 + 滑动重叠行号指针拆题。"""
    import services.practice.importer as importer_mod
    from services.llm.errors import is_fatal_llm_error
    from services.practice.importer import ImportJobCancelledError, LLMUnavailableError
    from services.practice.json_spec_parser import is_mock_llm_client

    if client is None:
        try:
            client = importer_mod.get_llm_client()
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc)
            raise LLMUnavailableError(fatal_msg if fatal else f"LLM client unavailable: {exc}") from exc
    is_mock = is_mock_llm_client(client)
    if is_mock:
        exc = LLMUnavailableError("Mock LLM client cannot parse text with line pointers")
        exc.is_mock_client = True  # type: ignore[attr-defined]
        raise exc

    max_chars = int(getattr(importer_mod, "LLM_CHUNK_MAX_CHARS", 5500) or 5500)
    max_attempts = max(1, int(getattr(importer_mod, "LLM_CHUNK_MAX_ATTEMPTS", 3) or 3))
    retry_base = float(getattr(importer_mod, "LLM_CHUNK_RETRY_BASE_SECONDS", 1.5))
    timeout_sec = float(getattr(importer_mod, "LLM_CHUNK_TIMEOUT_SECONDS", 120.0) or 120.0)
    default_conc = int(getattr(importer_mod, "LLM_CHUNK_MAX_CONCURRENCY", 4) or 4)
    fallback_fn = chunk_fallback_fn or importer_mod._parse_plain_text_items

    lines, lines_by_no = atomic_presplit_and_number(raw_text)
    chunks = chunk_numbered_lines(lines, max_chars=max_chars)
    total_chunks = len(chunks)
    if total_chunks == 0:
        return []

    if on_progress is not None:
        await on_progress(0, total_chunks, 0, 0)

    sem = semaphore or asyncio.Semaphore(max(1, int(max_concurrency or default_conc)))
    completed_chunks = 0
    extracted_so_far = 0
    failed_so_far = 0
    progress_lock = asyncio.Lock()

    async def _call_llm_for_chunk(c: NumberedChunk, extra_hint: str = "") -> tuple[list[dict[str, Any]] | None, str]:
        msg = (
            f"{c.numbered_text}\n\n"
            f"Extract all real questions from lines {c.start_line}..{c.end_line} "
            "as a compact JSON array of line-span pointers."
        )
        if extra_hint:
            msg += f"\n\n{extra_hint}"
        async with sem:
            response_text, _ = await asyncio.wait_for(
                client.chat(_LLM_LINE_POINTER_PROMPT, msg, temperature=0.0),
                timeout=timeout_sec,
            )
        raw_arr = _extract_json_array(response_text)
        if raw_arr is None:
            return None, "invalid JSON array"
        assembled, invalid_refs, total_ptr = assemble_pointer_items(raw_arr, lines_by_no)
        if total_ptr > 0 and (invalid_refs / total_ptr) > _INVALID_REF_RATIO_LIMIT:
            return None, f"too many invalid line refs ({invalid_refs}/{total_ptr})"
        return assembled, ""

    async def _process_one_chunk(idx: int, chunk: NumberedChunk) -> tuple[int, list[dict[str, Any]], bool]:
        nonlocal completed_chunks, extracted_so_far, failed_so_far
        items: list[dict[str, Any]] | None = None
        last_err = ""

        for attempt in range(max_attempts):
            if is_cancelled is not None and is_cancelled():
                raise ImportJobCancelledError("Import job cancelled during line-pointer parsing")
            try:
                cand, err = await _call_llm_for_chunk(chunk)
                if cand is not None:
                    # 合法空数组保护：仅当明显含题目结构时最多做 1 次确认重试，绝不误杀目录/说明
                    if len(cand) == 0 and _chunk_looks_like_questions(chunk.plain_text):
                        if is_cancelled is not None and is_cancelled():
                            raise ImportJobCancelledError("Import job cancelled during empty-chunk confirm")
                        try:
                            retry_cand, _ = await _call_llm_for_chunk(
                                chunk,
                                extra_hint="Double-check: this chunk appears to contain numbered questions or options. If real questions exist, output their line pointers; otherwise return [].",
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
                            warnings.append(f"line_pointer_empty_chunk_trusted:{idx + 1}")
                    items = cand
                    # 0 Token 漏题空洞自检：仅把漏掉的局部几行发微型 LLM 补抽，绝不重跑整片
                    gaps = find_uncovered_question_gaps(chunk, items, lines_by_no)
                    if gaps:
                        existing_starts = {
                            it.get("_q_start_line")
                            for it in items
                            if isinstance(it.get("_q_start_line"), int)
                        }
                        for g_start, g_end in gaps:
                            if is_cancelled is not None and is_cancelled():
                                raise ImportJobCancelledError("Import job cancelled during gap recovery")
                            g_lines = [lines_by_no[i] for i in range(g_start, g_end + 1) if i in lines_by_no]
                            if not g_lines:
                                continue
                            gap_chunk = NumberedChunk(
                                start_line=g_start,
                                end_line=g_end,
                                numbered_text="\n".join(
                                    f"{i}|{lines_by_no[i]}" for i in range(g_start, g_end + 1) if i in lines_by_no
                                ),
                                plain_text="\n".join(g_lines),
                            )
                            try:
                                recovered, _ = await _call_llm_for_chunk(
                                    gap_chunk,
                                    extra_hint="These lines were skipped in the previous pass. Extract ONLY the missed complete question(s) in this slice.",
                                )
                                if recovered:
                                    for rec_it in recovered:
                                        rs = rec_it.get("_q_start_line")
                                        if not isinstance(rs, int) or rs not in existing_starts:
                                            items.append(rec_it)
                                            if isinstance(rs, int):
                                                existing_starts.add(rs)
                            except (ImportJobCancelledError, LLMUnavailableError):
                                raise
                            except Exception as exc:
                                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                                if fatal:
                                    raise LLMUnavailableError(fatal_msg) from exc
                        # 按起始行号重排保持原文顺序
                        items.sort(key=lambda x: x.get("_q_start_line") if isinstance(x.get("_q_start_line"), int) else 10**9)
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
                if is_cancelled is not None and is_cancelled():
                    raise ImportJobCancelledError("Import job cancelled during retry sleep")
                await asyncio.sleep(retry_base * (2**attempt))

        # 单块重试失败 → 对半重切再走 LLM（严禁直接静默降级规则）
        if items is None:
            halves = _split_numbered_chunk_in_half(chunk)
            if halves is not None:
                half_results: list[dict[str, Any]] = []
                halves_ok = True
                for h_idx, h_chunk in enumerate(halves):
                    h_items: list[dict[str, Any]] | None = None
                    for h_attempt in range(2):
                        if is_cancelled is not None and is_cancelled():
                            raise ImportJobCancelledError("Import job cancelled during half-split retry")
                        try:
                            cand, _ = await _call_llm_for_chunk(h_chunk)
                            if cand is not None:
                                h_items = cand
                                break
                        except (ImportJobCancelledError, LLMUnavailableError):
                            raise
                        except Exception as exc:
                            fatal, fatal_msg = is_fatal_llm_error(exc, client)
                            if fatal:
                                raise LLMUnavailableError(fatal_msg) from exc
                        if h_attempt == 0:
                            await asyncio.sleep(retry_base)
                    if h_items is None:
                        halves_ok = False
                        break
                    half_results.extend(h_items)
                if halves_ok:
                    items = half_results

        succeeded = items is not None
        out_items = items if items is not None else []
        async with progress_lock:
            completed_chunks += 1
            if succeeded:
                extracted_so_far += len(out_items)
            else:
                failed_so_far += 1
            if on_progress is not None:
                await on_progress(completed_chunks, total_chunks, extracted_so_far, failed_so_far)
        if not succeeded:
            logger.warning("Layer 3 chunk %d/%d failed after retries+half-split: %s", idx + 1, total_chunks, last_err)
        return idx, out_items, succeeded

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
        raise LLMUnavailableError("All Layer 3 line-pointer chunks failed")

    if failed_indices:
        if raise_on_llm_unavailable:
            raise LLMUnavailableError(
                f"Layer 3 line-pointer parsing failed on {len(failed_indices)}/{total_chunks} chunk(s): "
                f"{[i + 1 for i in failed_indices]}"
            )
        # 仅在显式允许降级时对无行号原文回退规则解析
        chunk_pairs: list[tuple[NumberedChunk, list[dict[str, Any]]]] = []
        for idx, items_list, ok in raw_results:
            if ok:
                chunk_pairs.append((chunks[idx], items_list))
            else:
                if warnings is not None:
                    warnings.append(f"llm_chunk_fallback:{idx + 1}")
                chunk_pairs.append((chunks[idx], fallback_fn(chunks[idx].plain_text)))
        return merge_overlapping_chunk_items(chunk_pairs)

    return merge_overlapping_chunk_items([(chunks[idx], items_list) for idx, items_list, _ in raw_results])
