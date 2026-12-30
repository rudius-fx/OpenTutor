"""通用原生 GFM Markdown Pipe Table 题库结构化提取器（v0.50.1）。

核心职责：
- 无损解析标准 GFM Pipe Table（表头行 + 分隔行 `| --- |` + 数据行），跳过代码块，
  支持反引号代码保护、转义 `\\|`、`<br>` 换行与列数感知两段式切分（100% 保留合法中间空列 `||`）；
- 按标准化表头分组，支持同构多表合并 1 次 Layer 1 Spec 调用与异构多表独立映射后按原文顺序归并；
- 内置题库表强识别门槛与试题内嵌附表排除，严防把普通试卷里的关系表/路由表/答案表误当题库表；
- 统一 `has_substantive_residual_text` 与 `is_pure_question_bank_table_doc` 单一口径，
  供 `import_center/pipeline.py` 与 `importer.py` 共用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
_BR_TAG_RE = re.compile(r"<\s*br\s*/?\s*>", flags=re.IGNORECASE)

# 仅在发生列溢出（len(cells) > len(headers)）时，用于识别反引号外的 ASCII 代码逻辑或 `a || b`
_ASCII_LOGICAL_OR_RE = re.compile(
    r"(?<=[A-Za-z0-9_)'\"\]])\s*\|\|\s*(?=[A-Za-z0-9_('\"\[!])"
)
_OR_SENTINEL = "\x00OR_OP\x00"

# 题干类列与答案/题型/选项类列语义关键字（用于题库表强识别门槛，防止误劫持答案表/大纲表/关系表）
_STEM_HEADER_TOKENS = (
    "题干",
    "题目",
    "试题",
    "问题",
    "题面",
    "question",
    "stem",
    "prompt",
    "content",
)
_AUX_HEADER_TOKENS = (
    "答案",
    "参考答案",
    "标准答案",
    "参考代码",
    "评分要点",
    "评分标准",
    "解析",
    "答案解析",
    "题型",
    "类型",
    "选项",
    "answer",
    "explanation",
    "analysis",
    "solution",
    "type",
    "qtype",
    "option",
    "choice",
    "rubric",
)

# 试题内嵌附表判定辅助正则
_EMBEDDED_QNO_RE = re.compile(
    r"^\s*(?:\d{1,4}\s*[.、．)\]]|[（(]\d{1,3}[)）]|第\s*\d{1,4}\s*题)"
)
_EMBEDDED_FOLLOW_OPT_OR_ANS_RE = re.compile(
    r"^\s*(?:(?:<mark>)?[A-H][.、．:：)\]]\s*\S|(?:\*\*)?(?:参考)?答案[：:]|(?:\*\*)?解析[：:])"
)

# 残余文本是否含实质题目/答案结构特征
_RESIDUAL_QUESTION_SIGNAL_RE = re.compile(
    r"(?m)^\s*(?:\d{1,4}\s*[.、．)\]]\s*\S|[A-H][.、．:：)\]]\s*\S|(?:\*\*)?(?:参考)?答案[：:])"
)


@dataclass
class MarkdownTableBlock:
    """单个被解析出来的 GFM Markdown 表格块。"""

    start_line: int  # 0-based inclusive
    end_line: int  # 0-based exclusive
    headers: tuple[str, ...]
    records: list[dict[str, Any]]
    raw_lines: list[str]
    overflow_rows: int = 0


@dataclass
class MarkdownTableGroup:
    """按标准化表头聚合的表格分组（同构多表合并，异构多表独立）。"""

    headers: tuple[str, ...]
    records: list[dict[str, Any]] = field(default_factory=list)
    raw_blocks: list[list[str]] = field(default_factory=list)
    has_question_bank_headers: bool = False
    group_line_coverage: float = 0.0
    overflow_rows: int = 0


@dataclass
class MarkdownTableSplitResult:
    """整篇文档的 Markdown 表格提取与分流结果。"""

    groups: list[MarkdownTableGroup] = field(default_factory=list)
    total_table_rows: int = 0
    residual_text: str = ""
    has_substantive_residual_text: bool = False
    is_pure_question_bank_table_doc: bool = False
    warnings: list[str] = field(default_factory=list)


def _split_gfm_pipe_row(line: str) -> list[str] | None:
    """按标准 GFM 规则切分表格行：仅保护行内反引号 `` `...` `` 与转义 `\\|`。"""
    s = line.strip()
    if "|" not in s:
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith(r"\|"):
        s = s[:-1]

    cells: list[str] = []
    buf: list[str] = []
    in_code = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_code:
            cells.append(_clean_cell("".join(buf)))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append(_clean_cell("".join(buf)))
    return cells


def _clean_cell(raw: str) -> str:
    text = _BR_TAG_RE.sub("\n", raw)
    return text.strip()


def _split_row_with_header_width(
    line: str,
    header_len: int,
) -> tuple[list[str], bool]:
    """列数感知两段式切分：

    1. 先严格按标准 GFM 规则切分；若列数等于表头宽度，直接采纳（100% 保留合法中间空列 `||`）；
    2. 仅当发生列溢出（`len(cells) > header_len`）时，尝试将反引号外且两侧均为 ASCII 代码操作数的
       `||` 视为逻辑或重切；若重切后列数更接近或等于 `header_len` 则采纳；
    3. 仍溢出时将多余尾部合并回末列，并标记 `overflowed=True`（无论溢出元素是否为空串，一律告警）。
    """
    cells = _split_gfm_pipe_row(line)
    if cells is None:
        return [""] * header_len, False
    if len(cells) == header_len:
        return cells, False
    if len(cells) < header_len:
        return cells + [""] * (header_len - len(cells)), False

    # 第二段：仅在溢出时尝试保护反引号外的 ASCII 代码逻辑或 `a || b`
    protected = _protect_ascii_logical_or_outside_backticks(line)
    if protected != line:
        retry_cells = _split_gfm_pipe_row(protected)
        if retry_cells is not None and len(retry_cells) < len(cells):
            restored = [c.replace(_OR_SENTINEL, "||") for c in retry_cells]
            if len(restored) == header_len:
                return restored, False
            if len(restored) < header_len:
                return restored + [""] * (header_len - len(restored)), False
            cells = restored

    # 仍溢出：合并多余段回末列并强制标记 overflowed=True
    head = cells[: header_len - 1]
    tail_parts = [c for c in cells[header_len - 1 :] if c != ""]
    merged_tail = " | ".join(tail_parts) if tail_parts else ""
    return head + [merged_tail], True


def _protect_ascii_logical_or_outside_backticks(line: str) -> str:
    """仅对反引号外部的子串替换 ASCII 代码逻辑或 `||`。"""
    parts = line.split("`")
    for idx in range(0, len(parts), 2):
        parts[idx] = _ASCII_LOGICAL_OR_RE.sub(
            lambda m: m.group(0).replace("||", _OR_SENTINEL),
            parts[idx],
        )
    return "`".join(parts)


def _is_separator_row(line: str, expected_cols: int) -> bool:
    cells = _split_gfm_pipe_row(line)
    if not cells or len(cells) != expected_cols:
        return False
    return all(bool(_SEP_CELL_RE.match(c)) for c in cells)


def _headers_match_question_bank(headers: tuple[str, ...]) -> bool:
    """判断表头是否强命中题库表语义（至少 1 个题干类列 + 至少 1 个答案/题型/选项类列）。"""
    low_headers = [h.strip().lower() for h in headers if h.strip()]
    if len(low_headers) < 2:
        return False
    has_stem = any(
        any(tok in h for tok in _STEM_HEADER_TOKENS)
        for h in low_headers
    )
    has_aux = any(
        any(tok in h for tok in _AUX_HEADER_TOKENS)
        for h in low_headers
    )
    return has_stem and has_aux


def _is_heading_question_type_group(heading: str) -> bool:
    from services.import_center.chapter_alignment import is_question_type_group_heading

    return is_question_type_group_heading(heading)


def _is_embedded_stem_table(
    lines: list[str],
    start_line: int,
    end_line: int,
    headers: tuple[str, ...],
) -> bool:
    """判定表格是否属于普通试题正文的内嵌附表（如题干与选项之间的关系表/路由表）。"""
    if _headers_match_question_bank(headers):
        return False

    prev_nonempty = ""
    for idx in range(start_line - 1, max(-1, start_line - 6), -1):
        s = lines[idx].strip()
        if s:
            prev_nonempty = s
            break

    next_nonempty = ""
    for idx in range(end_line, min(len(lines), end_line + 6)):
        s = lines[idx].strip()
        if s:
            next_nonempty = s
            break

    return bool(
        prev_nonempty
        and next_nonempty
        and _EMBEDDED_QNO_RE.match(prev_nonempty)
        and _EMBEDDED_FOLLOW_OPT_OR_ANS_RE.match(next_nonempty)
    )


def _evaluate_substantive_residual(
    residual_lines: list[str],
    skipped_table_line_indices: set[int],
) -> tuple[str, bool]:
    """构建残余文本并按统一口径判定是否存在需要送入 Layer 3 的实质非表格题目内容。"""
    raw_residual = "\n".join(residual_lines).strip()
    if not raw_residual:
        return "", False

    meaningful_lines: list[str] = []
    for idx, line in enumerate(residual_lines):
        if idx in skipped_table_line_indices:
            continue
        s = line.strip()
        if not s:
            continue
        if _HEADING_RE.match(s) or _HR_RE.match(s):
            continue
        meaningful_lines.append(s)

    meaningful_text = "\n".join(meaningful_lines).strip()
    if not meaningful_text:
        return raw_residual, False

    has_signal = bool(_RESIDUAL_QUESTION_SIGNAL_RE.search(meaningful_text))
    is_substantive = (len(meaningful_text) >= 80 and has_signal) or len(meaningful_text) >= 200
    return raw_residual, is_substantive


def extract_markdown_table_records(raw_text: str) -> MarkdownTableSplitResult:
    """扫描文本中的原生 GFM Markdown Pipe Table，按标准化表头分组并返回统一分流结果。"""
    if not raw_text or "|" not in raw_text:
        return MarkdownTableSplitResult(
            residual_text=raw_text or "",
            has_substantive_residual_text=bool((raw_text or "").strip()),
        )

    lines = raw_text.splitlines()
    n = len(lines)

    # 统计全文非空非标题行总数（用于单组覆盖率计算）
    non_heading_nonempty_total = 0
    in_code_scan = False
    for line in lines:
        s = line.strip()
        if _FENCE_RE.match(s):
            in_code_scan = not in_code_scan
            non_heading_nonempty_total += 1
            continue
        if not s:
            continue
        if not in_code_scan and (_HEADING_RE.match(s) or _HR_RE.match(s)):
            continue
        non_heading_nonempty_total += 1
    non_heading_nonempty_total = max(1, non_heading_nonempty_total)

    blocks: list[MarkdownTableBlock] = []
    current_chapter_heading: str | None = None
    row_order = 0
    in_code = False
    i = 0

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if _FENCE_RE.match(stripped):
            in_code = not in_code
            i += 1
            continue
        if in_code:
            i += 1
            continue

        hm = _HEADING_RE.match(stripped)
        if hm:
            heading_text = hm.group(2).strip()
            # 确定性过滤纯题型标题（如 "## 一、判断题"），保留上层真正章标题
            if heading_text and not _is_heading_question_type_group(heading_text):
                current_chapter_heading = heading_text
            i += 1
            continue

        # 检测标准 GFM 表格：表头行 (>=2 列) + 分隔行
        if "|" in stripped and i + 1 < n:
            header_cells = _split_gfm_pipe_row(line)
            if (
                header_cells
                and len(header_cells) >= 2
                and any(h for h in header_cells)
                and _is_separator_row(lines[i + 1], len(header_cells))
            ):
                # 规范化空表头名防止列键冲突
                dedup_headers: list[str] = []
                seen_h: dict[str, int] = {}
                for h_idx, h_val in enumerate(header_cells):
                    base_h = h_val or f"col_{h_idx + 1}"
                    cnt = seen_h.get(base_h, 0)
                    seen_h[base_h] = cnt + 1
                    dedup_headers.append(base_h if cnt == 0 else f"{base_h}_{cnt + 1}")
                headers_tuple = tuple(dedup_headers)

                j = i + 2
                block_records: list[dict[str, Any]] = []
                overflow_cnt = 0
                while j < n:
                    row_line = lines[j]
                    row_s = row_line.strip()
                    if not row_s or "|" not in row_s or _FENCE_RE.match(row_s) or _HEADING_RE.match(row_s):
                        break
                    if _is_separator_row(row_line, len(headers_tuple)):
                        break
                    cells, overflowed = _split_row_with_header_width(row_line, len(headers_tuple))
                    if overflowed:
                        overflow_cnt += 1
                    if any(cells):
                        rec: dict[str, Any] = {
                            headers_tuple[k]: cells[k]
                            for k in range(len(headers_tuple))
                        }
                        if current_chapter_heading:
                            rec["_section_heading"] = current_chapter_heading
                        rec["_row_order"] = row_order
                        row_order += 1
                        block_records.append(rec)
                    j += 1

                if block_records and not _is_embedded_stem_table(lines, i, j, headers_tuple):
                    blocks.append(
                        MarkdownTableBlock(
                            start_line=i,
                            end_line=j,
                            headers=headers_tuple,
                            records=block_records,
                            raw_lines=lines[i:j],
                            overflow_rows=overflow_cnt,
                        )
                    )
                    i = j
                    continue

        i += 1

    if not blocks:
        return MarkdownTableSplitResult(
            residual_text=raw_text,
            has_substantive_residual_text=bool(raw_text.strip()),
        )

    # 按标准化表头元组分组（同构多表合并，异构多表独立）
    grouped_blocks: dict[tuple[str, ...], list[MarkdownTableBlock]] = {}
    group_order: list[tuple[str, ...]] = []
    for blk in blocks:
        norm_key = tuple(h.strip().lower() for h in blk.headers)
        if norm_key not in grouped_blocks:
            grouped_blocks[norm_key] = []
            group_order.append(norm_key)
        grouped_blocks[norm_key].append(blk)

    accepted_groups: list[MarkdownTableGroup] = []
    accepted_line_indices: set[int] = set()
    skipped_small_table_line_indices: set[int] = set()
    warnings: list[str] = []

    for key in group_order:
        blks = grouped_blocks[key]
        canonical_headers = blks[0].headers
        all_recs: list[dict[str, Any]] = []
        raw_blk_list: list[list[str]] = []
        group_lines = 0
        group_overflow = 0
        for b in blks:
            all_recs.extend(b.records)
            raw_blk_list.append(b.raw_lines)
            group_lines += (b.end_line - b.start_line)
            group_overflow += b.overflow_rows

        has_qb_headers = _headers_match_question_bank(canonical_headers)
        coverage = group_lines / non_heading_nonempty_total

        # 单组独立门槛：>= 2 行 且 (强命中题库语义表头 OR (列数 >= 3 且 单组覆盖率 >= 70%))
        if len(all_recs) >= 2 and (
            has_qb_headers or (len(canonical_headers) >= 3 and coverage >= 0.70)
        ):
            accepted_groups.append(
                MarkdownTableGroup(
                    headers=canonical_headers,
                    records=all_recs,
                    raw_blocks=raw_blk_list,
                    has_question_bank_headers=has_qb_headers,
                    group_line_coverage=coverage,
                    overflow_rows=group_overflow,
                )
            )
            for b in blks:
                accepted_line_indices.update(range(b.start_line, b.end_line))
            if group_overflow > 0:
                warnings.append(f"table_row_overflow_aligned:{group_overflow}")
        else:
            # 未达门槛的小表（如文档顶部的题型分值汇总表）：留在 residual，并记录其行号避免误触发 Layer 3
            for b in blks:
                if len(b.records) <= 8:
                    skipped_small_table_line_indices.update(range(b.start_line, b.end_line))

    if not accepted_groups:
        return MarkdownTableSplitResult(
            residual_text=raw_text,
            has_substantive_residual_text=bool(raw_text.strip()),
        )

    # 重建残余文本行（同步映射被跳过的统计小表在 residual_lines 中的新索引）
    residual_lines: list[str] = []
    residual_skipped_indices: set[int] = set()
    for orig_idx, line in enumerate(lines):
        if orig_idx in accepted_line_indices:
            continue
        if orig_idx in skipped_small_table_line_indices:
            residual_skipped_indices.add(len(residual_lines))
        residual_lines.append(line)

    residual_text, has_substantive_residual = _evaluate_substantive_residual(
        residual_lines,
        residual_skipped_indices,
    )
    total_rows = sum(len(g.records) for g in accepted_groups)
    is_pure_qb_doc = (
        any(g.has_question_bank_headers for g in accepted_groups)
        and not has_substantive_residual
    )

    return MarkdownTableSplitResult(
        groups=accepted_groups,
        total_table_rows=total_rows,
        residual_text=residual_text,
        has_substantive_residual_text=has_substantive_residual,
        is_pure_question_bank_table_doc=is_pure_qb_doc,
        warnings=warnings,
    )
