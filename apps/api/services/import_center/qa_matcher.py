"""v0.30.0 跨文件题↔答确定性匹配与抽样 LLM 语义校验引擎。

设计要点：
1. 第一级按 ``(normalized_chapter_key, normalized_question_no)`` 精确匹配；
2. 第二级仅当 ``question_no`` 在未匹配题集与未匹配答案集中均唯一出现时，才按题号匹配，
   杜绝不同章节的“第 1 题”互相错配；
3. 合并时仅填充缺失的 ``correct_answer`` 与 ``explanation``，绝不覆盖题目自身已有答案；
4. 抽样 3–5 对（首、中、尾）单次批量调用 LLM 做语义一致性校验，捕获题号整体偏移风险。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import logging
import re
import time
from typing import Any

from libs.text_utils import parse_llm_json
from services.import_center.chapter_alignment import (
    HeadingClassification,
    SectionSpan,
    chapter_similarity,
    extract_section_spans,
    normalize_chapter_key,
)
from services.llm.router import get_llm_client
from services.practice.importer import ImportJobCancelledError

logger = logging.getLogger(__name__)

# 匹配题号：如 "1." / "## 1." / "1、" / "(1)" / "（1）" / "R2-9" / "Q12" / "第1题"
_QUESTION_NO_PREFIX_RE = re.compile(
    r"^\s*(?:#{1,6}\s+)?(?:"
    r"(?:第\s*(\d+)\s*题)"
    r"|(?:[（(]\s*(\d+)\s*[)）])"
    r"|([A-Za-z]\d+(?:-\d+)+)"
    r"|(?:[Qq]\s*(\d+))"
    r"|(\d{1,4})"
    r")\s*[.、:：\-)\s]\s*(.*)$"
)

_ANSWER_LABEL_PREFIX_RE = re.compile(
    r"^(?:[【\[]\s*(?:参考)?答案\s*[】\]]|(?:参考)?答案\s*[:：]|Answer\s*[:：])\s*",
    re.IGNORECASE,
)

_EXPLANATION_SPLIT_RE = re.compile(
    r"(?:[【\[]\s*(?:精析|解析|详解|解答|分析|点拨|思路|证明)\s*[】\]]"
    r"|(?:精析|解析|详解|解答|分析|点拨|思路|证明|Explanation)\s*[:：])",
    re.IGNORECASE,
)

_UPPER_CHOICE_ANSWER_RE = re.compile(r"^[A-F](?:\s*[,，、/]\s*[A-F])*$")
_LEADING_UPPER_CHOICE_RE = re.compile(r"^[A-F](?:\b|\s|[,，、/\.])")
_RANGE_QUICK_ANSWER_RE = re.compile(
    r"^\s*(?:#{1,6}\s+)?[（(]?\d{1,4}\s*[-–—~～]+\s*\d{1,4}[)）]?\s*[:：.、\s]\s*"
    r"(?:[A-F]{2,}|(?:[A-F][\s,，、/]+)+[A-F])(?=\s|$|\d|[,，、.])"
)

_VERIFY_PROMPT = """You are auditing whether each exam question was matched to the RIGHT answer from a separate answer-key file (detecting off-by-one shifts or cross-chapter mismatches).

For each sample pair (index, question, options, matched_answer), determine if `matched_answer` plausibly corresponds to `question`:
- Check question type compatibility (e.g. single-choice should have an option letter present in options; true/false should be true/false/T/F/对/错; short answer should match topic).
- Check semantic/domain relevance.

Return ONLY a JSON array of objects:
[{"index": 0, "consistent": true, "reason": "brief reason"}]"""


@dataclass(frozen=True)
class AnswerEntry:
    chapter_hint: str | None
    chapter_key: str
    question_no: str
    answer: str
    explanation: str | None = None
    section_type: str | None = None
    sub_group: str | None = None
    source_id: str | None = None
    paper_group_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "chapter_hint": self.chapter_hint,
            "chapter_key": self.chapter_key,
            "question_no": self.question_no,
            "answer": self.answer,
            "explanation": self.explanation,
            "section_type": self.section_type,
            "sub_group": self.sub_group,
            "source_id": self.source_id,
            "paper_group_id": self.paper_group_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AnswerEntry":
        return cls(
            chapter_hint=data.get("chapter_hint"),
            chapter_key=str(data.get("chapter_key") or ""),
            question_no=str(data.get("question_no") or ""),
            answer=str(data.get("answer") or ""),
            explanation=data.get("explanation"),
            section_type=data.get("section_type"),
            sub_group=data.get("sub_group"),
            source_id=data.get("source_id"),
            paper_group_id=data.get("paper_group_id"),
        )


def normalize_section_type(raw: str | None) -> str:
    """将题型归一为同构匹配键（free_response 与 calculation 在数学大题场景下互通）。"""
    val = (raw or "").strip().lower()
    if val in {"free_response", "calculation"}:
        return "calculation"
    if val in {"mc", "select_all", "tf", "fill_blank", "short_answer", "matching", "coding"}:
        return val
    return ""


def normalize_question_no(raw: str | None) -> str:
    """规范化题号，如 '01' -> '1'，'R2-9' -> 'r2-9'。"""
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if s.isdigit():
        return str(int(s))
    return re.sub(r"\s+", "", s)


def extract_question_no_from_text(text: str) -> str:
    """从题干开头提取题号（无题号返回空字符串）。"""
    first_line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    m = _QUESTION_NO_PREFIX_RE.match(first_line)
    if not m:
        return ""
    for g in m.groups()[:5]:
        if g:
            return normalize_question_no(g)
    return ""


def _split_answer_and_explanation(body: str) -> tuple[str, str | None]:
    cleaned = body.strip()
    cleaned = _ANSWER_LABEL_PREFIX_RE.sub("", cleaned, count=1).strip()
    parts = _EXPLANATION_SPLIT_RE.split(cleaned, maxsplit=1)
    ans = parts[0].strip()
    exp = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    return ans, exp


def _norm_ans_body(ans: str) -> str:
    """归一化答案主体用于速查表与逐题详答的等价去重判定。"""
    s = re.sub(r"\s+", "", (ans or "").strip())
    if re.fullmatch(r"[A-Fa-f](?:[,，、/][A-Fa-f])*", s):
        return re.sub(r"[,，、/]", ",", s.upper())
    return s.lower()


def _pick_better_entry(a: AnswerEntry, b: AnswerEntry) -> AnswerEntry:
    """两条等价答案合并时，优先保留带非空 section_type 与更长解析的条目。"""
    a_exp = len((a.explanation or "").strip())
    b_exp = len((b.explanation or "").strip())
    best = a if a_exp >= b_exp else b
    other = b if best is a else a
    sec_type = best.section_type or other.section_type
    exp = best.explanation if len((best.explanation or "").strip()) >= len((other.explanation or "").strip()) else other.explanation
    if sec_type == best.section_type and exp == best.explanation:
        return best
    return AnswerEntry(
        chapter_hint=best.chapter_hint or other.chapter_hint,
        chapter_key=best.chapter_key or other.chapter_key,
        question_no=best.question_no,
        answer=best.answer,
        explanation=exp,
        section_type=sec_type,
        sub_group=best.sub_group or other.sub_group,
    )


def _dedupe_quick_and_detailed_entries(entries: list[AnswerEntry]) -> list[AnswerEntry]:
    """两阶段去重合并同键速查表与逐题详答，避免重复候选引发歧义漏配；矛盾答案保留原状不盲合并。"""
    if len(entries) < 2:
        return entries

    # 第一阶段：按四元组 (chapter_key, sub_group, section_type, question_no) 合并同答案条目
    stage1: list[AnswerEntry] = []
    seen4: dict[tuple[str, str, str, str, str], int] = {}
    for entry in entries:
        qno = entry.question_no
        norm_ans = _norm_ans_body(entry.answer)
        if not (qno and norm_ans):
            stage1.append(entry)
            continue
        key4 = (entry.chapter_key, entry.sub_group or "", normalize_section_type(entry.section_type), qno, norm_ans)
        if key4 in seen4:
            idx = seen4[key4]
            stage1[idx] = _pick_better_entry(stage1[idx], entry)
        else:
            seen4[key4] = len(stage1)
            stage1.append(entry)

    # 第二阶段：按三元组 (chapter_key, sub_group, question_no) 合并“空 section_type 速查”与“唯一非空 section_type 详答”
    by_triple_ans: dict[tuple[str, str, str, str], list[int]] = {}
    for idx, entry in enumerate(stage1):
        norm_ans = _norm_ans_body(entry.answer)
        if entry.question_no and norm_ans:
            by_triple_ans.setdefault((entry.chapter_key, entry.sub_group or "", entry.question_no, norm_ans), []).append(idx)

    drop_indices: set[int] = set()
    for idxs in by_triple_ans.values():
        if len(idxs) < 2:
            continue
        empty_sec = [i for i in idxs if not normalize_section_type(stage1[i].section_type)]
        typed_sec = [i for i in idxs if normalize_section_type(stage1[i].section_type)]
        if empty_sec and len(typed_sec) == 1:
            target = typed_sec[0]
            for ei in empty_sec:
                stage1[target] = _pick_better_entry(stage1[target], stage1[ei])
                drop_indices.add(ei)

    if not drop_indices:
        return stage1
    return [e for idx, e in enumerate(stage1) if idx not in drop_indices]


ANSWER_LLM_CHUNK_MAX_CHARS = 4000
ANSWER_LLM_CHUNK_CONCURRENCY = 4
ANSWER_LLM_CHUNK_TIMEOUT_SECONDS = 90.0
ANSWER_LLM_CHUNK_MAX_ATTEMPTS = 2
ANSWER_LLM_RETRY_BASE_SECONDS = 1.5

_ANSWER_EXTRACT_LLM_PROMPT = """You are a precise, lossless answer-key parser that converts raw exam/workbook answer-key text into a structured JSON array.

Strict rules:
1. Extract EVERY top-level numbered answer entry present in the input WITHOUT inventing question numbers or merging distinct top-level questions into one item. HOWEVER, multiple sub-part solutions under the SAME top-level question number (such as "(1) ... (2) ..." or "（1）... （2）...") MUST be kept MERGED together as ONE single answer entry carrying the top-level question_no (e.g. "1"); NEVER split sub-parts (1)(2) into separate entries.
2. Handle ALL formatting styles seamlessly:
   - Explicit labels ("[答案] C", "【答案】D", "答案：B")
   - Direct explanation-only entries common in calculation/proof sections ("1.【精析】 原式 = ... = 2.", "2. 解：...", "3. 证明：...")
   - Multiple entries accidentally merged onto the same line by OCR ("3.【精析】... = 1/2. 4.【精析】... = 1/4. 5.【精析】... = -1.") -> split into separate items "3", "4", "5"!
3. SKIP non-entry content: quick-answer range lines ("1 - 5 DBDBD", "6-10 ACABC"), study tips/callouts ("技巧点拨", "易错提醒", "一题多解", "要点总结"), cover text, and standalone formulas that belong to an adjacent question's explanation.
4. For each entry, output an object with EXACTLY 3 keys:
   - "question_no": string question number from the input (e.g. "1", "10", "R2-9").
   - "answer": reference answer string:
     * Multiple-choice: ONLY option letter(s) like "A" or "A,C".
     * Fill-in-the-blank: exact blank answer (keep LaTeX $...$ if present).
     * Calculation / derivation / proof / written problem-solving: MUST contain the COMPLETE reference solution (formula + key calculation/derivation steps + final conclusion & unit, keeping LaTeX $...$ intact; NEVER strip down to just a bare number or "见解析").
   - "explanation": additional concept takeaways, alternative methods, or pitfall notes if shown (keep LaTeX $...$ intact; null if no extra commentary beyond the solution steps).
5. If the input contains NO numbered answer entries, return an empty JSON array [].
6. Output ONLY a valid JSON array. No markdown fences, no commentary."""


def _extract_answer_entries_from_span_text(
    span_text: str,
    *,
    chapter_hint: str | None,
    section_type: str | None,
    sub_group: str | None,
) -> list[AnswerEntry]:
    """对单个 SectionSpan 正文执行确定性规则答案提取（保留完整三元组元数据）。"""
    span_ch_key = normalize_chapter_key(chapter_hint or "")
    span_sec_type = normalize_section_type(section_type) or None
    entries: list[AnswerEntry] = []

    current_no: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        nonlocal current_no, current_lines
        if not current_no or not current_lines:
            current_no = None
            current_lines = []
            return
        body = "\n".join(current_lines).strip()
        ans, exp = _split_answer_and_explanation(body)
        if ans:
            entries.append(
                AnswerEntry(
                    chapter_hint=chapter_hint,
                    chapter_key=span_ch_key,
                    question_no=current_no,
                    answer=ans[:5000],
                    explanation=exp[:5000] if exp else None,
                    section_type=span_sec_type,
                    sub_group=sub_group,
                )
            )
        current_no = None
        current_lines = []

    for line in span_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        # 跳过区间速查字母串（如 "1 - 5 DBDBD" / "1-5 AAACD 6-8 ACA"），避免误抽为单题污染逐题详答
        if _RANGE_QUICK_ANSWER_RE.match(stripped):
            _flush()
            continue

        # 支持同行多题简短答案：如 "1. A  2. B  3. C  4. D"
        inline_pairs = re.findall(
            r"(?:^|\s)(\d{1,4})\s*[.、:：]\s*([A-Fa-f]{1,6}|对|错|√|×|True|False|T|F)(?=\s|$)",
            stripped,
        )
        if len(inline_pairs) >= 2:
            _flush()
            for num, ans_val in inline_pairs:
                entries.append(
                    AnswerEntry(
                        chapter_hint=chapter_hint,
                        chapter_key=span_ch_key,
                        question_no=normalize_question_no(num),
                        answer=ans_val.strip(),
                        explanation=None,
                        section_type=span_sec_type,
                        sub_group=sub_group,
                    )
                )
            continue

        m = _QUESTION_NO_PREFIX_RE.match(stripped)
        if m:
            qno = ""
            for g in m.groups()[:5]:
                if g:
                    qno = normalize_question_no(g)
                    break
            rest = (m.group(6) or "").strip()
            if qno:
                _flush()
                current_no = qno
                if rest:
                    current_lines.append(rest)
                continue

        if current_no is not None:
            current_lines.append(stripped)

    _flush()
    return entries


def extract_answer_entries(
    text: str,
    *,
    default_chapter: str | None = None,
    heading_map: HeadingClassification | None = None,
) -> list[AnswerEntry]:
    """从独立答案文件或混合文档的答案段提取结构化答案列表（离线确定性规则版）。"""
    if not text or not text.strip():
        return []

    spans = extract_section_spans(text, heading_map=heading_map)
    if not spans:
        return []

    entries: list[AnswerEntry] = []
    for span in spans:
        entries.extend(
            _extract_answer_entries_from_span_text(
                span.text,
                chapter_hint=span.chapter_title or default_chapter,
                section_type=span.section_type,
                sub_group=span.sub_group,
            )
        )
    return _dedupe_quick_and_detailed_entries(entries)


def _split_answer_span_chunks(text: str, max_chars: int = ANSWER_LLM_CHUNK_MAX_CHARS) -> list[str]:
    """将超长答案 span 按题号边界优先聚合切块，避免腰斩多段推导题。"""
    stripped = (text or "").strip()
    if not stripped:
        return []
    if len(stripped) <= max_chars:
        return [stripped]

    # 1. 优先按顶层题号行（排除 (1) / （1） 等小问行）聚合成完整题块，避免腰斩多小问大题
    sub_part_prefix_re = re.compile(r"^\s*(?:#{1,6}\s+)?[（(]\s*\d+\s*[)）]")
    q_blocks: list[str] = []
    cur_lines: list[str] = []
    q_hits = 0
    for ln in stripped.splitlines():
        s = ln.strip()
        if (
            s
            and not _RANGE_QUICK_ANSWER_RE.match(s)
            and not sub_part_prefix_re.match(s)
            and _QUESTION_NO_PREFIX_RE.match(s)
        ):
            if cur_lines:
                q_blocks.append("\n".join(cur_lines).strip())
            cur_lines = [ln]
            q_hits += 1
        else:
            cur_lines.append(ln)
    if cur_lines:
        q_blocks.append("\n".join(cur_lines).strip())

    if q_hits >= 2:
        primary_units = [b for b in q_blocks if b]
    else:
        primary_units = [p.strip() for p in re.split(r"\n\s*\n+", stripped) if p.strip()]

    # 对仍超长的单个原子块按单行二次切分
    atomic_units: list[str] = []
    for unit in primary_units:
        if len(unit) <= max_chars:
            atomic_units.append(unit)
            continue
        buf: list[str] = []
        buf_len = 0
        for ln in unit.splitlines():
            if len(ln) > max_chars:
                if buf:
                    atomic_units.append("\n".join(buf))
                    buf = []
                    buf_len = 0
                for st in range(0, len(ln), max_chars):
                    atomic_units.append(ln[st : st + max_chars])
                continue
            if buf and buf_len + len(ln) + 1 > max_chars:
                atomic_units.append("\n".join(buf))
                buf = [ln]
                buf_len = len(ln)
            else:
                buf.append(ln)
                buf_len += len(ln) + (1 if buf_len > 0 else 0)
        if buf:
            atomic_units.append("\n".join(buf))

    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for unit in atomic_units:
        if cur and cur_len + len(unit) + 2 > max_chars:
            chunks.append("\n\n".join(cur))
            cur = [unit]
            cur_len = len(unit)
        else:
            cur.append(unit)
            cur_len += len(unit) + (2 if cur_len > 0 else 0)
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks or [stripped[:max_chars]]


async def extract_answer_entries_with_llm(
    text: str,
    *,
    default_chapter: str | None = None,
    heading_map: HeadingClassification | None = None,
    on_progress: Callable[[int, int, int], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> tuple[list[AnswerEntry], list[str]]:
    """使用轻量 fast LLM 按白名单 SectionSpan 并发结构化提取答案本（与题本拆题对称）。

    - LLM 不可用 / mock / 全块失败时，整篇无缝降级到确定性规则 `extract_answer_entries`；
    - 仅部分块失败时，失败块局部降级 `_extract_answer_entries_from_span_text` 保留三元组元数据；
    - LLM 合法返回 `[]` 表示当前块无答案（如纯目录/速查块），不触发降级。
    """
    if not text or not text.strip():
        return [], []

    spans = extract_section_spans(text, heading_map=heading_map)
    if not spans:
        return [], []

    work_items: list[tuple[SectionSpan, str]] = []
    for sp in spans:
        for ch_text in _split_answer_span_chunks(sp.text, max_chars=ANSWER_LLM_CHUNK_MAX_CHARS):
            if ch_text.strip():
                work_items.append((sp, ch_text))
    if not work_items:
        return [], []

    try:
        client = get_llm_client("fast")
        if (
            getattr(client, "provider_name", None) == "mock"
            or client.__class__.__name__.startswith("Mock")
        ):
            return (
                extract_answer_entries(text, default_chapter=default_chapter, heading_map=heading_map),
                ["llm_answer_parser_unavailable_fallback_to_rules"],
            )
    except Exception as exc:
        if raise_on_llm_unavailable:
            from libs.exceptions import LLMUnavailableError

            raise LLMUnavailableError(f"LLM answer parser unavailable: {exc}") from exc
        return (
            extract_answer_entries(text, default_chapter=default_chapter, heading_map=heading_map),
            ["llm_answer_parser_unavailable_fallback_to_rules"],
        )

    from config import resolve_import_llm_concurrency

    total_chunks = len(work_items)
    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )
    state_lock = asyncio.Lock()
    progress_lock = asyncio.Lock()
    last_progress_ts = 0.0

    chunk_results: dict[int, list[AnswerEntry]] = {}
    failed_indices: list[int] = []
    llm_succeeded_chunks = 0
    completed_chunks = 0
    extracted_total = 0

    def _check_cancel() -> None:
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Answer extraction job was cancelled.")

    async def _emit_progress(done_c: int, total_c: int, count_c: int, *, force: bool = False) -> None:
        nonlocal last_progress_ts
        if on_progress is None:
            return
        async with progress_lock:
            now = time.monotonic()
            if force or done_c == 1 or done_c >= total_c or (now - last_progress_ts) >= 1.5:
                last_progress_ts = now
                await on_progress(done_c, total_c, count_c)

    async def _process_chunk(idx: int, span: SectionSpan, chunk_text: str) -> None:
        nonlocal llm_succeeded_chunks, completed_chunks, extracted_total
        _check_cancel()
        last_exc: Exception | None = None
        parsed_list: list[dict[str, Any]] | None = None

        for attempt in range(max(1, ANSWER_LLM_CHUNK_MAX_ATTEMPTS)):
            _check_cancel()
            try:
                # 单点加锁契约：仅在单次 LLM 请求期间占用并发槽位
                async with sem:
                    _check_cancel()
                    raw, _ = await asyncio.wait_for(
                        client.chat(_ANSWER_EXTRACT_LLM_PROMPT, chunk_text, temperature=0.0),
                        timeout=ANSWER_LLM_CHUNK_TIMEOUT_SECONDS,
                    )
                parsed = parse_llm_json(raw) if isinstance(raw, str) else None
                if isinstance(parsed, dict):
                    for key in ("answers", "items", "entries", "results"):
                        if isinstance(parsed.get(key), list):
                            parsed = parsed[key]
                            break
                if isinstance(parsed, list):
                    parsed_list = [it for it in parsed if isinstance(it, dict)]
                else:
                    raise ValueError("LLM answer response is not a JSON array")
                last_exc = None
                break
            except ImportJobCancelledError:
                raise
            except Exception as exc:
                from services.llm.errors import is_fatal_llm_error

                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    if raise_on_llm_unavailable:
                        from libs.exceptions import LLMUnavailableError

                        raise LLMUnavailableError(fatal_msg) from exc
                    last_exc = exc
                    break
                last_exc = exc
                logger.warning(
                    "LLM answer chunk %d/%d attempt %d failed (%s)",
                    idx + 1,
                    total_chunks,
                    attempt + 1,
                    type(exc).__name__,
                )
                if attempt + 1 < ANSWER_LLM_CHUNK_MAX_ATTEMPTS:
                    delay = ANSWER_LLM_RETRY_BASE_SECONDS * (2**attempt)
                    if delay > 0:
                        await asyncio.sleep(delay)

        _check_cancel()
        span_chapter = span.chapter_title or default_chapter
        span_ch_key = normalize_chapter_key(span_chapter or "")
        span_sec_type = normalize_section_type(span.section_type) or None
        span_sub_group = span.sub_group

        built_entries: list[AnswerEntry] = []
        if last_exc is None and parsed_list is not None:
            for item in parsed_list:
                qno = normalize_question_no(str(item.get("question_no") or ""))
                if not qno:
                    continue
                raw_ans = str(item.get("answer") or "").strip()
                raw_exp = str(item.get("explanation") or "").strip() if item.get("explanation") is not None else ""
                if not raw_ans and raw_exp:
                    raw_ans = raw_exp
                    raw_exp = ""
                if not raw_ans:
                    continue
                built_entries.append(
                    AnswerEntry(
                        chapter_hint=span_chapter,
                        chapter_key=span_ch_key,
                        question_no=qno,
                        answer=raw_ans[:5000],
                        explanation=raw_exp[:5000] if raw_exp else None,
                        section_type=span_sec_type,
                        sub_group=span_sub_group,
                    )
                )

        async with state_lock:
            if last_exc is None and parsed_list is not None:
                llm_succeeded_chunks += 1
                chunk_results[idx] = built_entries
                extracted_total += len(built_entries)
            else:
                failed_indices.append(idx)
            completed_chunks += 1
            snap_done = completed_chunks
            snap_total = extracted_total

        await _emit_progress(snap_done, total_chunks, snap_total)

    tasks = [
        asyncio.create_task(_process_chunk(i, sp, ch_txt))
        for i, (sp, ch_txt) in enumerate(work_items)
    ]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    warnings: list[str] = []
    if llm_succeeded_chunks == 0:
        if raise_on_llm_unavailable:
            from libs.exceptions import LLMUnavailableError

            raise LLMUnavailableError("LLM answer parser failed for all chunks.")
        # 全部块均失败时放弃切块结果，整篇回退规则提取避免跨块腰斩
        return (
            extract_answer_entries(text, default_chapter=default_chapter, heading_map=heading_map),
            ["llm_answer_parser_unavailable_fallback_to_rules"],
        )

    if failed_indices and raise_on_llm_unavailable:
        if not getattr(client, "is_healthy", True):
            last_cat = getattr(client, "last_error_category", None)
            if getattr(client, "_circuit_open", False) or last_cat in {"quota_exhausted", "auth", "model_not_found"}:
                from libs.exceptions import LLMUnavailableError

                raise LLMUnavailableError(
                    f"LLM answer extraction interrupted ({last_cat or 'circuit_open'})."
                )

    if failed_indices:
        for idx in sorted(failed_indices):
            sp, ch_txt = work_items[idx]
            chunk_results[idx] = _extract_answer_entries_from_span_text(
                ch_txt,
                chapter_hint=sp.chapter_title or default_chapter,
                section_type=sp.section_type,
                sub_group=sp.sub_group,
            )
        warnings.append(f"llm_answer_chunk_fallback_to_rules ({len(failed_indices)}/{total_chunks})")

    ordered_entries: list[AnswerEntry] = []
    for idx in range(total_chunks):
        ordered_entries.extend(chunk_results.get(idx, []))

    return _dedupe_quick_and_detailed_entries(ordered_entries), warnings


def _sub_group_compatible(prob_sg: str | None, ans_sg: str | None) -> bool:
    """两方同组或至少一方未标组时兼容；两方均标组且不同时严禁跨组匹配。"""
    return (not prob_sg) or (not ans_sg) or (prob_sg == ans_sg)


def _is_answer_type_compatible(prob: dict[str, Any], ans: AnswerEntry) -> bool:
    """校验候选答案与题目的题型兼容性，杜绝单选题字母错配计算题等张冠李戴。"""
    prob_stype = normalize_section_type(prob.get("section_type") or prob.get("question_type"))
    ans_stype = normalize_section_type(ans.section_type)
    raw_opts = prob.get("options")
    has_options = isinstance(raw_opts, dict) and len(raw_opts) > 0
    ans_text = (ans.answer or "").strip()

    # 1. 显式题型优先校验
    if ans_stype in {"mc", "select_all"}:
        if not has_options and prob_stype not in {"mc", "select_all", ""}:
            return False
    elif ans_stype in {"fill_blank", "calculation", "short_answer"}:
        if prob_stype in {"mc", "select_all"} and has_options:
            return False
        if prob_stype in {"fill_blank", "calculation", "short_answer"}:
            # 显式标注为填空/计算/简答答案时，不因单字母（如 e / C）误杀
            return True

    # 2. 缺失显式答案题型时的启发式守卫
    if not ans_stype and _UPPER_CHOICE_ANSWER_RE.match(ans_text):
        if not has_options and prob_stype in {"fill_blank", "calculation", "short_answer", "coding"}:
            return False

    if prob_stype in {"mc", "select_all"} and has_options:
        opt_keys = {str(k).strip().upper() for k in raw_opts.keys()}
        if _UPPER_CHOICE_ANSWER_RE.match(ans_text):
            letters = re.findall(r"[A-F]", ans_text)
            if letters and not all(ch in opt_keys for ch in letters):
                return False
        elif len(ans_text) > 40 and not _LEADING_UPPER_CHOICE_RE.match(ans_text):
            return False

    if prob_stype == "tf" and re.fullmatch(r"[C-F]", ans_text):
        return False

    return True


def match_questions_with_answers(
    problems: list[dict[str, Any]],
    answers: list[AnswerEntry],
    *,
    prefer_external_answers: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """将独立答案集按五级安全策略匹配回候选题目（支持同节子分组、防跨题型与跨章错配）。

    1. (chapter_key, sub_group, section_type, question_no) 精确匹配；
    2. (chapter_key, sub_group, question_no) 同章同子分组匹配；
    3. (chapter_key, section_type, question_no) 与 (模糊章节 >= 0.65, section_type, question_no) 匹配；
    4. (chapter_key, question_no) 同章唯一匹配；
    5. 无章节单卷唯一题号匹配（至少一方无 chapter_key，杜绝跨章盲配）。
    """
    updated = [dict(p) for p in problems]
    if not updated or not answers:
        return (
            updated,
            {
                "total_problems": len(updated),
                "total_answers": len(answers),
                "matched_count": 0,
                "matched_by_chapter_and_no": 0,
                "matched_by_subgroup": 0,
                "matched_by_chapter_type_no": 0,
                "matched_by_fuzzy_chapter_type_no": 0,
                "matched_by_unique_no": 0,
                "matched_by_llm_semantic": 0,
                "overwritten_llm_answers": 0,
                "unmatched_problems": len(updated),
                "unmatched_answers": len(answers),
                "already_had_answer": sum(1 for p in updated if str(p.get("correct_answer") or "").strip()),
            },
            [],
        )

    ans_by_ch_sg_type_no: dict[tuple[str, str, str, str], list[int]] = {}
    ans_by_ch_sg_no: dict[tuple[str, str, str], list[int]] = {}
    ans_by_ch_type_no: dict[tuple[str, str, str], list[int]] = {}
    ans_by_ch_no: dict[tuple[str, str], list[int]] = {}
    ans_by_type_no: dict[tuple[str, str], list[int]] = {}
    for idx, entry in enumerate(answers):
        stype = normalize_section_type(entry.section_type)
        sg = entry.sub_group or ""
        if entry.chapter_key and sg and stype and entry.question_no:
            ans_by_ch_sg_type_no.setdefault((entry.chapter_key, sg, stype, entry.question_no), []).append(idx)
        if entry.chapter_key and sg and entry.question_no:
            ans_by_ch_sg_no.setdefault((entry.chapter_key, sg, entry.question_no), []).append(idx)
        if entry.chapter_key and stype and entry.question_no:
            ans_by_ch_type_no.setdefault((entry.chapter_key, stype, entry.question_no), []).append(idx)
        if entry.chapter_key and entry.question_no:
            ans_by_ch_no.setdefault((entry.chapter_key, entry.question_no), []).append(idx)
        if stype and entry.question_no:
            ans_by_type_no.setdefault((stype, entry.question_no), []).append(idx)

    used_answer_indices: set[int] = set()
    matched_problem_indices: set[int] = set()
    matched_by_subgroup = 0
    matched_by_ch_type_no = 0
    matched_by_fuzzy_ch_type_no = 0
    matched_by_ch_no = 0
    matched_by_unique_no = 0
    overwritten_llm_answers = 0
    matched_pairs: list[dict[str, Any]] = []

    def _prob_keys(prob: dict[str, Any]) -> tuple[str, str, str, str, str]:
        qno = normalize_question_no(prob.get("question_no")) or extract_question_no_from_text(
            str(prob.get("question") or "")
        )
        ch_raw = str(prob.get("chapter_hint") or "")
        ch_key = normalize_chapter_key(ch_raw)
        stype = normalize_section_type(prob.get("section_type") or prob.get("question_type"))
        sg = str(prob.get("sub_group") or "").strip()
        return ch_raw, ch_key, sg, stype, qno

    def _apply_match(p_idx: int, a_idx: int, strategy: str) -> None:
        nonlocal overwritten_llm_answers
        prob = updated[p_idx]
        ans = answers[a_idx]
        had_ans = bool(str(prob.get("correct_answer") or "").strip())
        had_exp = bool(str(prob.get("explanation") or "").strip())
        can_overwrite = (
            prefer_external_answers
            and (str(prob.get("_source_role") or "") != "mixed" or not had_exp)
        )
        if not had_ans:
            prob["correct_answer"] = ans.answer
            prob.pop("is_code_answer", None)
            if not had_exp and ans.explanation:
                prob["explanation"] = ans.explanation
        elif can_overwrite:
            prob["correct_answer"] = ans.answer
            prob.pop("is_code_answer", None)
            overwritten_llm_answers += 1
            if ans.explanation:
                prob["explanation"] = ans.explanation
        else:
            if not had_exp and ans.explanation:
                prob["explanation"] = ans.explanation
        prob["_qa_match_strategy"] = strategy
        prob["_qa_matched_answer_idx"] = a_idx
        used_answer_indices.add(a_idx)
        matched_problem_indices.add(p_idx)
        matched_pairs.append(
            {
                "problem_index": p_idx,
                "question_no": ans.question_no,
                "chapter_hint": prob.get("chapter_hint") or ans.chapter_hint,
                "question": str(prob.get("question") or "")[:300],
                "options": prob.get("options"),
                "matched_answer": ans.answer[:200],
                "strategy": strategy,
            }
        )

    # 第一级：(chapter_key, sub_group, section_type, question_no) 精确四元组匹配
    for p_idx, prob in enumerate(updated):
        _, ch_key, sg, stype, qno = _prob_keys(prob)
        if not (ch_key and sg and stype and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_sg_type_no.get((ch_key, sg, stype, qno), [])
            if i not in used_answer_indices and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_subgroup_type_no")
            matched_by_subgroup += 1

    # 第一级兜底：calculation ↔ short_answer 跨桶唯一匹配（无碰撞时兼容解答题收敛后的类型差异）
    _WRITTEN_CROSS_TYPE = {"calculation": "short_answer", "short_answer": "calculation"}
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, stype, qno = _prob_keys(prob)
        alt_stype = _WRITTEN_CROSS_TYPE.get(stype)
        if not (ch_key and sg and alt_stype and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_sg_type_no.get((ch_key, sg, alt_stype, qno), [])
            if i not in used_answer_indices and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_subgroup_type_no")
            matched_by_subgroup += 1

    # 第二级：(chapter_key, sub_group, question_no) 同章同子分组匹配（适配组内跨单选+填空连续编号）
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, _, qno = _prob_keys(prob)
        if not (ch_key and sg and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_sg_no.get((ch_key, sg, qno), [])
            if i not in used_answer_indices and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_subgroup_no")
            matched_by_subgroup += 1

    # 第三级 A：(chapter_key, section_type, question_no) 匹配（校验 sub_group 与题型兼容）
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, stype, qno = _prob_keys(prob)
        if not (ch_key and stype and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_type_no.get((ch_key, stype, qno), [])
            if i not in used_answer_indices
            and _sub_group_compatible(sg, answers[i].sub_group)
            and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_type_no")
            matched_by_ch_type_no += 1

    # 第三级 A 兜底：calculation ↔ short_answer 跨桶唯一匹配
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, stype, qno = _prob_keys(prob)
        alt_stype = _WRITTEN_CROSS_TYPE.get(stype)
        if not (ch_key and alt_stype and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_type_no.get((ch_key, alt_stype, qno), [])
            if i not in used_answer_indices
            and _sub_group_compatible(sg, answers[i].sub_group)
            and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_type_no")
            matched_by_ch_type_no += 1

    # 第三级 B：(模糊章节 similarity >= 0.65, section_type, question_no) 匹配
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        ch_raw, ch_key, sg, stype, qno = _prob_keys(prob)
        if not (ch_key and stype and qno):
            continue
        scored: list[tuple[float, int]] = []
        for a_idx in ans_by_type_no.get((stype, qno), []):
            if a_idx in used_answer_indices:
                continue
            if not _sub_group_compatible(sg, answers[a_idx].sub_group):
                continue
            if not _is_answer_type_compatible(prob, answers[a_idx]):
                continue
            ans_ch = answers[a_idx].chapter_hint or ""
            if not ans_ch:
                continue
            sim = chapter_similarity(ch_raw, ans_ch)
            if sim >= 0.65:
                scored.append((sim, a_idx))
        if scored:
            scored.sort(key=lambda x: -x[0])
            if len(scored) == 1 or (scored[0][0] - scored[1][0] >= 0.1):
                _apply_match(p_idx, scored[0][1], "fuzzy_chapter_type_no")
                matched_by_fuzzy_ch_type_no += 1

    # 第四级：(chapter_key, question_no) 同章唯一匹配（先过滤已用+子分组+题型兼容再判唯一）
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, _, qno = _prob_keys(prob)
        if not (ch_key and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_no.get((ch_key, qno), [])
            if i not in used_answer_indices
            and _sub_group_compatible(sg, answers[i].sub_group)
            and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_and_no")
            matched_by_ch_no += 1

    # 第五级：无章节单卷唯一题号匹配（至少一方无 chapter_key，彻底杜绝跨章错配）
    rem_prob_no: dict[int, tuple[str, str, str]] = {}
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, _, qno = _prob_keys(prob)
        if qno:
            rem_prob_no[p_idx] = (qno, ch_key, sg)

    prob_no_counts = Counter(val[0] for val in rem_prob_no.values())
    rem_ans_by_no: dict[str, list[int]] = {}
    for a_idx, entry in enumerate(answers):
        if a_idx in used_answer_indices or not entry.question_no:
            continue
        rem_ans_by_no.setdefault(entry.question_no, []).append(a_idx)

    for p_idx, (qno, p_ch_key, p_sg) in rem_prob_no.items():
        if prob_no_counts[qno] != 1:
            continue
        cand = rem_ans_by_no.get(qno) or []
        if len(cand) == 1 and cand[0] not in used_answer_indices:
            a_entry = answers[cand[0]]
            # 若双方都有明确 chapter_key 且不同，绝不跨章盲配
            if p_ch_key and a_entry.chapter_key and p_ch_key != a_entry.chapter_key:
                continue
            if not _sub_group_compatible(p_sg, a_entry.sub_group):
                continue
            if not _is_answer_type_compatible(updated[p_idx], a_entry):
                continue
            _apply_match(p_idx, cand[0], "unique_no")
            matched_by_unique_no += 1

    report = {
        "total_problems": len(updated),
        "total_answers": len(answers),
        "matched_count": len(matched_problem_indices),
        "matched_by_chapter_and_no": (
            matched_by_subgroup + matched_by_ch_type_no + matched_by_fuzzy_ch_type_no + matched_by_ch_no
        ),
        "matched_by_subgroup": matched_by_subgroup,
        "matched_by_chapter_type_no": matched_by_ch_type_no,
        "matched_by_fuzzy_chapter_type_no": matched_by_fuzzy_ch_type_no,
        "matched_by_unique_no": matched_by_unique_no,
        "matched_by_llm_semantic": 0,
        "overwritten_llm_answers": overwritten_llm_answers,
        "unmatched_problems": len(updated) - len(matched_problem_indices),
        "unmatched_answers": len(answers) - len(used_answer_indices),
        "already_had_answer": sum(1 for p in problems if str(p.get("correct_answer") or "").strip()),
    }
    return updated, report, matched_pairs


PHASE_C_MAX_LLM_CALLS = 20

_SEMANTIC_MATCH_LLM_PROMPT = """You are matching remaining unmatched exam/workbook questions with remaining unused answers.
Each question has an integer "p_idx", "type", "no", "chapter", "stem", and optional "options".
Each answer has an integer "a_idx", "type", "no", "chapter", "answer", and "exp" (explanation excerpt).

Strict rules:
1. Match each question to its TRUE corresponding answer based on mathematical/domain semantic meaning, options compatibility, chapter hints, and solution/explanation content — do NOT rely blindly on question numbers (numbers, chapter titles, or sub-group labels may be missing or shifted due to OCR).
2. Each p_idx and each a_idx may appear AT MOST ONCE (strict one-to-one matching).
3. If a question has NO clearly corresponding answer in the provided list, OMIT it. NEVER guess or force a weak match.
4. Output ONLY a valid JSON array of objects: [{"p_idx": 12, "a_idx": 45}, ...]. Return [] if no confident matches exist. No markdown fences, no commentary."""


def _written_merged_bucket_type(raw: Any) -> str:
    """将 calculation 与 short_answer 合并到同一书面解答题桶键，避免超大章/全局分桶互相隔离。"""
    st = normalize_section_type(raw)
    if st in {"calculation", "short_answer"}:
        return "short_answer"
    return st


async def match_remaining_with_llm(
    problems: list[dict[str, Any]],
    answers: list[AnswerEntry],
    report: dict[str, Any],
    matched_pairs: list[dict[str, Any]],
    *,
    prefer_external_answers: bool = False,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """对前 5 级确定性匹配后剩余的未匹配题与未匹配答案执行三阶段 LLM 语义补配：

    - Phase A：精确同章桶（阶段内互斥并发，策略标记 ``llm_semantic_chapter``）；
    - Phase B：弱章名模糊桶（基于 Phase A 剩余池，显式排除精确同章，相似度 >= 0.45 严格一对一分配，策略标记 ``llm_semantic_fuzzy_chapter``）；
    - Phase C：无章节/残余全局兜底桶（基于 Phase A+B 剩余池，按题型分桶并兼容注入无题型答案，串行 30×100 非重叠窗口 + 全局调用硬上限，策略标记 ``llm_semantic_global``）。
    - 不原地修改入参，主协程按确定性顺序统一执行一对一/子分组/题型兼容性强校验。
    """
    updated = [dict(p) for p in problems]
    new_report = dict(report)
    new_pairs = list(matched_pairs)

    if not updated or not answers:
        return updated, new_report, new_pairs

    used_answer_indices: set[int] = set()
    for p in updated:
        raw_idx = p.get("_qa_matched_answer_idx")
        if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and 0 <= raw_idx < len(answers):
            used_answer_indices.add(raw_idx)

    matched_p_set: set[int] = {i for i, p in enumerate(updated) if p.get("_qa_match_strategy")}
    if len(matched_p_set) >= len(updated) or len(used_answer_indices) >= len(answers):
        return updated, new_report, new_pairs

    try:
        client = get_llm_client("fast")
        if (
            getattr(client, "provider_name", None) == "mock"
            or client.__class__.__name__.startswith("Mock")
        ):
            return updated, new_report, new_pairs
    except Exception as exc:
        if raise_on_llm_unavailable:
            from libs.exceptions import LLMUnavailableError

            raise LLMUnavailableError(f"LLM semantic matcher unavailable: {exc}") from exc
        return updated, new_report, new_pairs

    def _check_cancel() -> None:
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Semantic QA matching was cancelled.")

    from config import resolve_import_llm_concurrency

    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )
    semantic_matched = 0
    overwritten = int(new_report.get("overwritten_llm_answers") or 0)

    async def _run_bucket(
        order: int,
        p_idxs: list[int],
        a_idxs: list[int],
    ) -> tuple[int, set[int], set[int], list[dict[str, Any]]]:
        _check_cancel()
        q_payload = []
        for pi in p_idxs:
            p = updated[pi]
            opts = p.get("options")
            opts_preview = (
                {str(k): str(v)[:60] for k, v in list(opts.items())[:6]}
                if isinstance(opts, dict) and opts
                else None
            )
            q_payload.append(
                {
                    "p_idx": pi,
                    "type": normalize_section_type(p.get("section_type") or p.get("question_type")) or "unknown",
                    "no": str(p.get("question_no") or ""),
                    "chapter": str(p.get("chapter_hint") or ""),
                    "stem": str(p.get("question") or "")[:360],
                    "options": opts_preview,
                }
            )
        a_payload = []
        for ai in a_idxs:
            ae = answers[ai]
            a_payload.append(
                {
                    "a_idx": ai,
                    "type": normalize_section_type(ae.section_type) or "unknown",
                    "no": ae.question_no,
                    "chapter": ae.chapter_hint or "",
                    "answer": (ae.answer or "")[:260],
                    "exp": (ae.explanation or "")[:240],
                }
            )
        user_msg = json.dumps({"questions": q_payload, "answers": a_payload}, ensure_ascii=False)
        try:
            async with sem:
                _check_cancel()
                raw, _ = await asyncio.wait_for(
                    client.chat(_SEMANTIC_MATCH_LLM_PROMPT, user_msg, temperature=0.0),
                    timeout=90.0,
                )
            parsed = parse_llm_json(raw) if isinstance(raw, str) else None
            if isinstance(parsed, dict):
                for key in ("matches", "pairs", "items", "results"):
                    if isinstance(parsed.get(key), list):
                        parsed = parsed[key]
                        break
            pairs = [it for it in parsed if isinstance(it, dict)] if isinstance(parsed, list) else []
            return order, set(p_idxs), set(a_idxs), pairs
        except ImportJobCancelledError:
            raise
        except Exception as exc:
            from services.llm.errors import is_fatal_llm_error

            logger.warning("LLM semantic QA matching bucket %d failed (%s), skipping", order, type(exc).__name__)
            if raise_on_llm_unavailable:
                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    from libs.exceptions import LLMUnavailableError

                    raise LLMUnavailableError(fatal_msg) from exc
                if not getattr(client, "is_healthy", True):
                    last_cat = getattr(client, "last_error_category", None)
                    if getattr(client, "_circuit_open", False) or last_cat in {"quota_exhausted", "auth", "model_not_found"}:
                        from libs.exceptions import LLMUnavailableError

                        raise LLMUnavailableError(
                            f"LLM semantic QA matching interrupted ({last_cat or 'circuit_open'})."
                        ) from exc
            return order, set(p_idxs), set(a_idxs), []

    def _commit_results(
        bucket_results: list[tuple[int, set[int], set[int], list[dict[str, Any]]]],
        strategy: str,
    ) -> None:
        nonlocal semantic_matched, overwritten
        bucket_results.sort(key=lambda item: item[0])
        for _order, allowed_p, allowed_a, raw_pairs in bucket_results:
            for pair in raw_pairs:
                p_idx = pair.get("p_idx")
                a_idx = pair.get("a_idx")
                if not (isinstance(p_idx, int) and not isinstance(p_idx, bool)):
                    continue
                if not (isinstance(a_idx, int) and not isinstance(a_idx, bool)):
                    continue
                if p_idx not in allowed_p or a_idx not in allowed_a:
                    continue
                if p_idx in matched_p_set or a_idx in used_answer_indices:
                    continue

                prob = updated[p_idx]
                ans = answers[a_idx]
                if not _sub_group_compatible(prob.get("sub_group"), ans.sub_group):
                    continue
                if not _is_answer_type_compatible(prob, ans):
                    continue

                had_ans = bool(str(prob.get("correct_answer") or "").strip())
                had_exp = bool(str(prob.get("explanation") or "").strip())
                can_overwrite = (
                    prefer_external_answers
                    and (str(prob.get("_source_role") or "") != "mixed" or not had_exp)
                )
                if not had_ans:
                    prob["correct_answer"] = ans.answer
                    prob.pop("is_code_answer", None)
                    if not had_exp and ans.explanation:
                        prob["explanation"] = ans.explanation
                elif can_overwrite:
                    prob["correct_answer"] = ans.answer
                    prob.pop("is_code_answer", None)
                    overwritten += 1
                    if ans.explanation:
                        prob["explanation"] = ans.explanation
                else:
                    if not had_exp and ans.explanation:
                        prob["explanation"] = ans.explanation

                prob["_qa_match_strategy"] = strategy
                prob["_qa_matched_answer_idx"] = a_idx
                matched_p_set.add(p_idx)
                used_answer_indices.add(a_idx)
                semantic_matched += 1
                new_pairs.append(
                    {
                        "problem_index": p_idx,
                        "question_no": ans.question_no,
                        "chapter_hint": prob.get("chapter_hint") or ans.chapter_hint,
                        "question": str(prob.get("question") or "")[:300],
                        "options": prob.get("options"),
                        "matched_answer": ans.answer[:200],
                        "strategy": strategy,
                    }
                )

    async def _run_concurrent_tasks(
        work_tasks: list[tuple[int, list[int], list[int]]],
        strategy: str,
    ) -> None:
        if not work_tasks:
            return
        coros = [asyncio.create_task(_run_bucket(order, p_idxs, a_idxs)) for order, p_idxs, a_idxs in work_tasks]
        try:
            bucket_results = await asyncio.gather(*coros)
        except BaseException:
            for t in coros:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*coros, return_exceptions=True)
            raise
        _commit_results(bucket_results, strategy)

    def _build_sub_bucket_tasks(
        ch_p: list[int],
        ch_a: list[int],
        *,
        max_p: int,
        max_a: int,
        start_order: int,
    ) -> list[tuple[int, list[int], list[int]]]:
        """对超大章节按合并题型二次分桶，并兼容注入空题型答案。"""
        tasks_out: list[tuple[int, list[int], list[int]]] = []
        if len(ch_p) <= max_p and len(ch_a) <= max_a:
            tasks_out.append((start_order, ch_p, ch_a))
            return tasks_out

        sub_probs: dict[str, list[int]] = {}
        for p_idx in ch_p:
            st = _written_merged_bucket_type(updated[p_idx].get("section_type") or updated[p_idx].get("question_type"))
            sub_probs.setdefault(st, []).append(p_idx)

        typed_ans: dict[str, list[int]] = {}
        untyped_ans: list[int] = []
        for a_idx in ch_a:
            ast = _written_merged_bucket_type(answers[a_idx].section_type)
            if ast:
                typed_ans.setdefault(ast, []).append(a_idx)
            else:
                untyped_ans.append(a_idx)

        for st, st_p_list in sorted(sub_probs.items()):
            if not st:
                cand_a = list(ch_a)
            else:
                bucket_prob_dicts = [updated[i] for i in st_p_list]
                compat_untyped = [
                    ai
                    for ai in untyped_ans
                    if any(_is_answer_type_compatible(p_d, answers[ai]) for p_d in bucket_prob_dicts)
                ]
                cand_a = list(typed_ans.get(st, [])) + compat_untyped
            if not cand_a:
                continue
            cand_a_capped = cand_a[:max_a]
            for start in range(0, len(st_p_list), max_p):
                tasks_out.append(
                    (start_order + len(tasks_out), st_p_list[start : start + max_p], cand_a_capped)
                )
        return tasks_out

    # ── Phase A：精确同章桶（阶段内互斥并发）──
    max_p_per_batch = 40
    max_a_per_batch = 120
    probs_by_ch: dict[str, list[int]] = {}
    for p_idx in range(len(updated)):
        if p_idx in matched_p_set:
            continue
        ch_key = normalize_chapter_key(str(updated[p_idx].get("chapter_hint") or ""))
        if ch_key:
            probs_by_ch.setdefault(ch_key, []).append(p_idx)

    ans_by_ch: dict[str, list[int]] = {}
    for a_idx in range(len(answers)):
        if a_idx in used_answer_indices:
            continue
        ch_key = answers[a_idx].chapter_key
        if ch_key:
            ans_by_ch.setdefault(ch_key, []).append(a_idx)

    phase_a_tasks: list[tuple[int, list[int], list[int]]] = []
    for ch_key in sorted(probs_by_ch.keys()):
        ch_a = ans_by_ch.get(ch_key) or []
        if not ch_a:
            continue
        phase_a_tasks.extend(
            _build_sub_bucket_tasks(
                probs_by_ch[ch_key],
                ch_a,
                max_p=max_p_per_batch,
                max_a=max_a_per_batch,
                start_order=len(phase_a_tasks),
            )
        )
    await _run_concurrent_tasks(phase_a_tasks, "llm_semantic_chapter")

    # ── Phase B：弱章名模糊桶（基于 Phase A 剩余池，显式排除精确同章，严格一对一分配）──
    rem_probs_by_ch: dict[str, list[int]] = {}
    rem_prob_raw_by_ch: dict[str, str] = {}
    for p_idx in range(len(updated)):
        if p_idx in matched_p_set:
            continue
        ch_raw = str(updated[p_idx].get("chapter_hint") or "").strip()
        ch_key = normalize_chapter_key(ch_raw)
        if ch_key:
            rem_probs_by_ch.setdefault(ch_key, []).append(p_idx)
            rem_prob_raw_by_ch.setdefault(ch_key, ch_raw)

    rem_ans_by_ch: dict[str, list[int]] = {}
    rem_ans_raw_by_ch: dict[str, str] = {}
    for a_idx in range(len(answers)):
        if a_idx in used_answer_indices:
            continue
        ch_key = answers[a_idx].chapter_key
        if ch_key:
            rem_ans_by_ch.setdefault(ch_key, []).append(a_idx)
            rem_ans_raw_by_ch.setdefault(ch_key, answers[a_idx].chapter_hint or ch_key)

    fuzzy_pairs: list[tuple[float, str, str]] = []
    for p_ch_key in sorted(rem_probs_by_ch.keys()):
        for a_ch_key in sorted(rem_ans_by_ch.keys()):
            if p_ch_key == a_ch_key:
                # 精确同章已在 Phase A 处理，严禁在 Phase B 重复调用
                continue
            sim = chapter_similarity(rem_prob_raw_by_ch[p_ch_key], rem_ans_raw_by_ch[a_ch_key])
            if sim >= 0.45:
                fuzzy_pairs.append((sim, p_ch_key, a_ch_key))
    fuzzy_pairs.sort(key=lambda item: (-item[0], item[1], item[2]))

    claimed_p_ch: set[str] = set()
    claimed_a_ch: set[str] = set()
    phase_b_tasks: list[tuple[int, list[int], list[int]]] = []
    for _sim, p_ch_key, a_ch_key in fuzzy_pairs:
        if p_ch_key in claimed_p_ch or a_ch_key in claimed_a_ch:
            continue
        claimed_p_ch.add(p_ch_key)
        claimed_a_ch.add(a_ch_key)
        phase_b_tasks.extend(
            _build_sub_bucket_tasks(
                rem_probs_by_ch[p_ch_key],
                rem_ans_by_ch[a_ch_key],
                max_p=max_p_per_batch,
                max_a=max_a_per_batch,
                start_order=len(phase_b_tasks),
            )
        )
    await _run_concurrent_tasks(phase_b_tasks, "llm_semantic_fuzzy_chapter")

    # ── Phase C：无章节/残余全局兜底桶（串行 30×100 非重叠窗口 + 全局调用硬上限）──
    rem_p_global = [i for i in range(len(updated)) if i not in matched_p_set]
    rem_a_global = [i for i in range(len(answers)) if i not in used_answer_indices]
    if rem_p_global and rem_a_global:
        global_p_by_type: dict[str, list[int]] = {}
        for p_idx in rem_p_global:
            st = _written_merged_bucket_type(updated[p_idx].get("section_type") or updated[p_idx].get("question_type"))
            global_p_by_type.setdefault(st, []).append(p_idx)

        phase_c_calls = 0
        phase_c_p_batch = 30
        phase_c_a_window = 100

        for st, st_p_list in sorted(global_p_by_type.items()):
            if phase_c_calls >= PHASE_C_MAX_LLM_CALLS:
                break
            for p_start in range(0, len(st_p_list), phase_c_p_batch):
                if phase_c_calls >= PHASE_C_MAX_LLM_CALLS:
                    break
                batch_p = [pi for pi in st_p_list[p_start : p_start + phase_c_p_batch] if pi not in matched_p_set]
                if not batch_p:
                    continue

                # 每次基于当前最新未用答案池构建本批兼容答案列表（含 untyped_ans 兼容注入）
                batch_p_dicts = [updated[i] for i in batch_p]
                cur_unused_a = [ai for ai in range(len(answers)) if ai not in used_answer_indices]
                if not st:
                    compat_a = cur_unused_a
                else:
                    compat_a = []
                    for ai in cur_unused_a:
                        ast = _written_merged_bucket_type(answers[ai].section_type)
                        if ast == st:
                            compat_a.append(ai)
                        elif not ast and any(_is_answer_type_compatible(p_d, answers[ai]) for p_d in batch_p_dicts):
                            compat_a.append(ai)
                if not compat_a:
                    continue

                # 确定性非重叠窗口依次扫描答案池，每窗落盘后立即扣减，批空即提前退出
                for a_start in range(0, len(compat_a), phase_c_a_window):
                    if phase_c_calls >= PHASE_C_MAX_LLM_CALLS:
                        break
                    pending_p = [pi for pi in batch_p if pi not in matched_p_set]
                    if not pending_p:
                        break
                    window_a = [
                        ai for ai in compat_a[a_start : a_start + phase_c_a_window] if ai not in used_answer_indices
                    ]
                    if not window_a:
                        continue
                    phase_c_calls += 1
                    res = await _run_bucket(phase_c_calls, pending_p, window_a)
                    _commit_results([res], "llm_semantic_global")

    new_report["matched_by_llm_semantic"] = int(new_report.get("matched_by_llm_semantic") or 0) + semantic_matched
    new_report["matched_count"] = len(matched_p_set)
    new_report["unmatched_problems"] = len(updated) - len(matched_p_set)
    new_report["unmatched_answers"] = len(answers) - len(used_answer_indices)
    new_report["overwritten_llm_answers"] = overwritten
    return updated, new_report, new_pairs


def _pick_stratified_samples(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if len(items) <= limit:
        return list(items)
    if limit <= 1:
        return [items[0]]
    step = (len(items) - 1) / float(limit - 1)
    indices = sorted({round(i * step) for i in range(limit)})
    return [items[idx] for idx in indices]


async def verify_qa_matches_sampled(
    matched_pairs: list[dict[str, Any]],
    *,
    sample_size: int = 8,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """从已匹配的题↔答对中分层抽样（默认 8 题，上限 10 题）做单次批量 LLM 语义一致性校验。"""
    if not matched_pairs:
        return {
            "status": "skipped",
            "sampled_count": 0,
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "No cross-file matches to verify.",
        }

    samples = _pick_stratified_samples(matched_pairs, max(1, min(sample_size, 10)))
    try:
        client = get_llm_client()
    except Exception:
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "LLM client unavailable; skipped semantic QA verification.",
        }
    if getattr(client, "provider_name", None) == "mock":
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "Mock LLM provider active; skipped semantic QA verification.",
        }

    payload = [
        {
            "index": idx,
            "question_no": item.get("question_no"),
            "question": item.get("question"),
            "options": item.get("options"),
            "matched_answer": item.get("matched_answer"),
        }
        for idx, item in enumerate(samples)
    ]

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(
                _VERIFY_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                temperature=0.0,
            ),
            timeout=timeout_seconds,
        )
        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    except Exception as exc:
        logger.warning("Sampled QA verification skipped due to LLM error (%s)", type(exc).__name__)
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": f"Verification skipped ({type(exc).__name__}).",
        }

    if not isinstance(parsed, list) or not parsed:
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "Verification response could not be parsed.",
        }

    passed = 0
    flagged: list[dict[str, Any]] = []
    verdict_by_idx = {
        int(row["index"]): row
        for row in parsed
        if isinstance(row, dict) and isinstance(row.get("index"), int)
    }

    evaluated = 0
    for idx, sample in enumerate(samples):
        verdict = verdict_by_idx.get(idx)
        if verdict is None:
            continue
        evaluated += 1
        if bool(verdict.get("consistent")):
            passed += 1
        else:
            flagged.append(
                {
                    "problem_index": sample.get("problem_index"),
                    "question_no": sample.get("question_no"),
                    "question": sample.get("question"),
                    "matched_answer": sample.get("matched_answer"),
                    "reason": str(verdict.get("reason") or "Potential mismatch"),
                }
            )

    if evaluated == 0:
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "No sample verdicts returned.",
        }

    pass_rate = round(passed / evaluated, 3)
    status = "passed" if pass_rate >= 0.6 else "warning"
    return {
        "status": status,
        "sampled_count": evaluated,
        "passed_count": passed,
        "pass_rate": pass_rate,
        "flagged_samples": flagged,
        "message": (
            "Sampled QA verification passed."
            if status == "passed"
            else "Potential question-answer offset or mismatch detected in sampled pairs."
        ),
    }
