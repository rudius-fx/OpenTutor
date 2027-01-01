"""v0.30.0 统一多文件导入中心流水线（两阶段：异步分析 → 审核后分段短事务应用）。

设计要点：
1. 零数据库 schema 变更：复用 ``GeneratedAsset(asset_type="unified_import_job")`` 与 ``AgentTask(source="task_center")``；
2. 同步预检：任务创建前通过 ``stat().st_size`` 拦截超限非 PDF（>10MB）及不支持扩展名（如 .pptx），杜绝 OOM；
3. SQLite 写锁安全：阶段 2 ``apply`` 严格分段短事务（抢占 applying → 章节落库 commit 释放写锁 → 无外层写锁导入题目 → 闪卡与终态落库）；
4. 仅保存结构化分析结果（绝不持久化各文件原始全文），并带 24h 终态清理与双向取消闭环。
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace as dataclass_replace
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import re
import time
from typing import Any, Literal
import uuid
import weakref

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import resolve_import_llm_concurrency
from libs.datetime_utils import as_utc
from libs.exceptions import AppError, ConflictError, LLMUnavailableError, NotFoundError, ValidationError
from models.content import CourseContentTree
from models.generated_asset import GeneratedAsset
from services.chunked_upload import (
    create_inline_text_source,
    get_owned_uploaded_source_or_404,
)
from services.course_access import get_course_or_404
from services.generated_assets import save_generated_asset
from services.import_center.chapter_alignment import (
    HeadingClassification,
    align_chapters_with_llm_fallback,
    apply_chapter_alignment_plan,
    classify_headings_with_llm,
    clean_and_structure_chapters_with_llm,
    collect_raw_headings,
    deduplicate_file_chapters,
    extract_chapters_from_text,
    extract_section_spans,
    infer_chapter_hierarchy_by_rules,
    normalize_chapter_key,
)
from services.import_center.diagnostics import build_import_diagnostic_log
from services.import_center.mineru_client import (
    is_mineru_configured,
    parse_pdf_via_mineru,
)
from services.import_center.qa_matcher import (
    AnswerEntry,
    extract_answer_entries,
    extract_answer_entries_with_llm,
    extract_question_no_from_text,
    match_questions_with_answers,
    match_remaining_with_llm,
    normalize_section_type,
    verify_qa_matches_sampled,
)
from services.llm.router import get_llm_failure_snapshot, reset_llm_circuit_breakers
from services.practice import importer as practice_importer
from services.practice.importer import (
    ImportJobCancelledError,
    MAX_IMPORT_FILE_BYTES,
    SUPPORTED_IMPORT_EXTENSIONS,
    deduplicate_candidate_problems,
    extract_upload_payload,
    import_practice_problems,
    load_existing_dedupe_snapshot,
)
from services.practice.input_parsers import (
    apkg_cards_to_flashcards,
    extract_markdown_from_image,
    parse_apkg_bytes,
)
from services.practice.source_policy import register_course_source_label
from services.task_center import (
    create_center_task,
    finish_center_task,
    reopen_center_task,
    resolve_task_session_factory,
    update_center_task_progress,
)
from services.upload_utils import (
    extract_pdf_pages_text,
    inspect_pdf_file,
    render_pdf_single_page_to_jpeg,
)

logger = logging.getLogger(__name__)

UNIFIED_IMPORT_ASSET_TYPE = "unified_import_job"
ORPHAN_TIMEOUT_SECONDS = 45
CLEANUP_RETENTION_HOURS = 24
PAUSED_RETENTION_DAYS = 7
TERMINAL_UNIFIED_STATUSES = frozenset({"applied", "failed", "cancelled"})

_ACTIVE_UNIFIED_TASKS: dict[uuid.UUID, asyncio.Task[None]] = {}
_CANCELLED_UNIFIED_IDS: set[uuid.UUID] = set()
_APPLY_LOCKS: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = weakref.WeakValueDictionary()
_RESUME_LOCKS: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = weakref.WeakValueDictionary()

_ANSWER_SECTION_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:参考答案|答案与解析|习题答案|答案解析|Answer\s*Key|Answers)\s*(?:\n|$)",
    re.IGNORECASE,
)

# 结构化表格/JSON 格式不参与文本章节标题收集与正则分块，直接整文件送入统一解析器
_STRUCTURED_FORMATS = frozenset({"json", "csv", "xlsx"})

_MIXED_ANCHOR_KW_RE = re.compile(
    r"(?:答案|解析|解答|参考|answer|solution|key)",
    re.IGNORECASE,
)

_LLM_MIXED_SPLIT_PROMPT = """You are inspecting candidate boundary lines of a study/exam document to decide whether it has a standalone appended answer-key section at the end or inline answers interleaved under each question.

Each candidate entry is formatted as:
[L<1-based line number>] <heading or anchor line>
  next: <brief preview of up to 2 following non-empty lines>

Rules:
1. If the document has full questions in the earlier part and a SEPARATE standalone answer/solution section appended later, return:
   {"mode": "split", "split_line": <exact 1-based line number where the standalone answer section begins>}
2. If answers/explanations appear inline right after each question (or there is NO standalone appended answer section), return:
   {"mode": "inline", "split_line": null}
3. Never pick a line inside the table of contents, an individual question's inline "答案：...", or a mid-document chapter title that still introduces new questions.

Output ONLY a valid JSON object."""


def _get_apply_lock(job_id: uuid.UUID) -> asyncio.Lock:
    lock = _APPLY_LOCKS.get(job_id)
    if lock is None:
        lock = asyncio.Lock()
        _APPLY_LOCKS[job_id] = lock
    return lock


def _get_resume_lock(job_id: uuid.UUID) -> asyncio.Lock:
    lock = _RESUME_LOCKS.get(job_id)
    if lock is None:
        lock = asyncio.Lock()
        _RESUME_LOCKS[job_id] = lock
    return lock


def _dedupe_warnings(warnings: list[str]) -> list[str]:
    """保序去重告警，重复项合并为 `msg (xN)` 避免同类告警占满列表。"""
    counts: dict[str, int] = {}
    order: list[str] = []
    for raw in warnings:
        msg = str(raw or "").strip()
        if not msg:
            continue
        if msg not in counts:
            order.append(msg)
            counts[msg] = 1
        else:
            counts[msg] += 1
    return [f"{m} (x{counts[m]})" if counts[m] > 1 else m for m in order]


def _parse_optional_uuid(raw: Any) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None


def _is_answer_filename(filename: str) -> bool:
    lower_name = (filename or "").lower()
    has_ans = any(kw in lower_name for kw in ("答案", "解析", "解答", "answer", "solution", "key"))
    # 若文件名包含“答案/解析”（例如 “2026库克数学2000题（答案）.pdf”），优先判定为答案本
    return has_ans


_LLM_ROLE_CLASSIFY_PROMPT = """You are classifying an uploaded study/exam file for a question-bank importer based on its ACTUAL CONTENT (not just the filename).

Choose EXACTLY ONE role from:
- "questions": The file contains actual question stems (with or without options, and WITH OR WITHOUT inline answers & explanations right after each question). NOTE: A study sheet or "整理与解析" file that lists full question stems + options + answers + explanations MUST be classified as "questions" (NOT "answers"). Even if it has a short quick-answer summary table at the top followed by full questions, choose "questions".
- "answers": The file contains ONLY an answer key / solution manual WITHOUT the original question stems (e.g. numbered answers like "1. B", "2. 解：..." meant to match a separate question file).
- "mixed": The file has full question stems in the first half and a separate standalone answer-key section appended at the end (no inline answers under each question).
- "outline": The file is ONLY a chapter outline / table of contents / syllabus with no questions and no answers.

Output ONLY a valid JSON object: {"role": "questions" | "answers" | "mixed" | "outline", "reason": "brief reason"}."""


def _sample_text_for_role_classification(text: str) -> str:
    """抽取文件开头 + 中段 + 结尾的代表性内容供 LLM 判断文件角色。"""
    cleaned = (text or "").strip()
    if len(cleaned) <= 4200:
        return cleaned
    mid_start = max(2000, (len(cleaned) // 2) - 600)
    return (
        f"[BEGINNING]\n{cleaned[:2000]}\n\n"
        f"[MIDDLE]\n{cleaned[mid_start:mid_start + 1200]}\n\n"
        f"[END]\n{cleaned[-1000:]}"
    )


async def _detect_auto_role_with_llm(
    filename: str,
    text: str,
    *,
    use_llm_parser: bool = True,
    raise_on_llm_unavailable: bool = False,
) -> Literal["questions", "answers", "mixed", "outline"]:
    """优先使用 LLM 按文件内容判定文件角色，仅在禁用 LLM 或 Mock 时降级规则判定。"""
    if not use_llm_parser or not (text or "").strip():
        return _detect_auto_role(filename, text)

    from libs.text_utils import parse_llm_json
    from services.llm.errors import is_fatal_llm_error
    from services.llm.router import get_llm_client

    try:
        client = get_llm_client()
    except Exception as exc:
        fatal, fatal_msg = is_fatal_llm_error(exc)
        if raise_on_llm_unavailable:
            raise LLMUnavailableError(
                fatal_msg if fatal else "LLM client unavailable for file role classification."
            ) from exc
        return _detect_auto_role(filename, text)

    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return _detect_auto_role(filename, text)

    sample = _sample_text_for_role_classification(text)
    user_prompt = f"Filename: {filename}\n\nContent excerpt:\n{sample}"
    last_role_exc: Exception | None = None
    for role_attempt in range(2):
        try:
            raw, _ = await asyncio.wait_for(
                client.chat(_LLM_ROLE_CLASSIFY_PROMPT, user_prompt, temperature=0.0),
                timeout=20.0,
            )
            parsed = parse_llm_json(raw) if isinstance(raw, str) else None
            if isinstance(parsed, dict):
                role = str(parsed.get("role") or "").strip().lower()
                if role in {"questions", "answers", "mixed", "outline"}:
                    return role  # type: ignore[return-value]
            raise ValueError("LLM role classification returned invalid role JSON")
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                last_role_exc = LLMUnavailableError(fatal_msg)
                break
            last_role_exc = exc
            if role_attempt == 0:
                logger.warning("LLM auto-role classification attempt 1 failed for %s (%s), retrying", filename, type(exc).__name__)

    if last_role_exc is not None:
        if raise_on_llm_unavailable:
            if isinstance(last_role_exc, LLMUnavailableError):
                raise last_role_exc
            raise LLMUnavailableError(
                f"LLM auto-role classification failed for {filename} ({type(last_role_exc).__name__})."
            ) from last_role_exc
        logger.warning("LLM auto-role classification failed for %s, falling back to rules", filename)

    return _detect_auto_role(filename, text)


def _detect_auto_role(filename: str, text: str) -> Literal["questions", "answers", "mixed", "outline"]:
    """对 role='auto' 文件的规则降级判定（先看内容特征，避免仅凭文件名含“解析”误杀题答合一文档）。"""
    has_options = len(re.findall(r"(?:^|\s)[A-D][.、]\s*\S", text)) >= 2
    has_q_marks = len(re.findall(r"[?？]|下列|以下|说法正确|不正确|简述|计算", text)) >= 2
    answer_entries = extract_answer_entries(text)
    chapters = extract_chapters_from_text(text)

    if _is_answer_filename(filename) and not has_options:
        return "answers"

    if _ANSWER_SECTION_RE.search(text) and (has_options or has_q_marks):
        return "mixed"
    if len(answer_entries) >= 2 and not has_options and not has_q_marks:
        return "answers"
    if chapters and not has_options and not has_q_marks and len(answer_entries) == 0:
        return "outline"
    return "questions"


_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def _is_noise_problem_item(item: dict[str, Any]) -> bool:
    """过滤规则降级时误切出的封面纯图片、极短标题词等非题目杂项。"""
    q_raw = str(item.get("question") or "").strip()
    if not q_raw:
        return True
    has_options = bool(item.get("options"))
    has_answer = bool(str(item.get("correct_answer") or "").strip())
    text_no_img = _MD_IMAGE_RE.sub("", q_raw).strip()
    # 纯图片行（如封面图 ![](images/xxx.jpg)）直接丢弃
    if not text_no_img:
        return True
    # 无选项且无答案且有效文字极短（如“题库”“同步教材”），判定为封面/版面杂项
    if not has_options and not has_answer and len(text_no_img) < 8:
        return True
    return False


def _slice_text_by_split_line(text: str, split_line: int | None) -> tuple[str, str]:
    """按 1-based 切分行号精确拆分文本，保证首次切分与断点续跑结果逐字符一致。"""
    if not text:
        return "", ""
    lines = text.splitlines()
    if split_line is not None and 1 < split_line <= len(lines):
        return "\n".join(lines[: split_line - 1]).strip(), "\n".join(lines[split_line - 1 :]).strip()
    return text, ""


def _split_mixed_text_with_line(text: str) -> tuple[str, str, int | None]:
    """规则回退：将混合文档拆分为（题目部分，独立答案部分，1-based 切分行号）。"""
    if not text:
        return "", "", None
    min_pos = int(len(text) * 0.4)
    for m in _ANSWER_SECTION_RE.finditer(text):
        if m.start() < min_pos:
            continue
        # 跳过正则匹配到的前导换行符，确保行号精确指向答案区首行
        line_start = m.start() + (1 if text[m.start() : m.start() + 1] == "\n" else 0)
        split_line = text[:line_start].count("\n") + 1
        prob_part, tail = _slice_text_by_split_line(text, split_line)
        if prob_part and tail and len(extract_answer_entries(tail)) >= 2:
            return prob_part, tail, split_line
    return text, "", None


def _split_mixed_text(text: str) -> tuple[str, str]:
    """将混合文档拆分为（正文/题目部分，独立参考答案部分），带后半段 + 有效答案条数防误切保护。"""
    prob_part, ans_part, _ = _split_mixed_text_with_line(text)
    return prob_part, ans_part


def _collect_mixed_split_anchors(lines: list[str], *, max_anchors: int = 120) -> list[tuple[int, str, list[str]]]:
    """收集文档 15% 之后的候选切分锚点行（优先保留标题与关键词行），附后续 2 行预览。"""
    total = len(lines)
    if total < 2:
        return []
    start_idx = max(1, int(total * 0.15))
    priority_indices: list[int] = []
    secondary_indices: list[int] = []
    for idx in range(start_idx, total):
        stripped = lines[idx].strip()
        if not stripped:
            continue
        if stripped.startswith("#") or _MIXED_ANCHOR_KW_RE.search(stripped):
            priority_indices.append(idx)
        elif 1 <= len(stripped) <= 60:
            secondary_indices.append(idx)

    selected = priority_indices[:max_anchors]
    remaining = max_anchors - len(selected)
    if remaining > 0 and secondary_indices:
        selected.extend(secondary_indices[:remaining])
    selected.sort()

    anchors: list[tuple[int, str, list[str]]] = []
    for idx in selected:
        previews: list[str] = []
        for look_idx in range(idx + 1, min(total, idx + 6)):
            nxt = lines[look_idx].strip()
            if nxt:
                previews.append(nxt[:120])
                if len(previews) >= 2:
                    break
        anchors.append((idx + 1, lines[idx].strip()[:120], previews))
    return anchors


async def _split_mixed_text_with_llm(
    text: str,
    *,
    use_llm_parser: bool = True,
    raise_on_llm_unavailable: bool = False,
) -> tuple[str, str, int | None]:
    """优先由 LLM 定位混排文档的独立答案区起始行，识别 inline 穿插答案防止误切。"""
    if not use_llm_parser or not (text or "").strip():
        return _split_mixed_text_with_line(text)

    from libs.text_utils import parse_llm_json
    from services.llm.errors import is_fatal_llm_error
    from services.llm.router import get_llm_client

    try:
        client = get_llm_client()
    except Exception as exc:
        fatal, fatal_msg = is_fatal_llm_error(exc)
        if raise_on_llm_unavailable:
            raise LLMUnavailableError(
                fatal_msg if fatal else "LLM client unavailable for mixed document split."
            ) from exc
        return _split_mixed_text_with_line(text)

    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return _split_mixed_text_with_line(text)

    lines = text.splitlines()
    anchors = _collect_mixed_split_anchors(lines, max_anchors=120)
    if not anchors:
        return _split_mixed_text_with_line(text)

    anchor_blocks: list[str] = []
    for line_no, heading_text, previews in anchors:
        block = f"[L{line_no}] {heading_text}"
        if previews:
            block += "\n  next: " + " | ".join(previews)
        anchor_blocks.append(block)

    user_prompt = (
        f"Total lines: {len(lines)}\n\n"
        f"Candidate anchor lines:\n" + "\n".join(anchor_blocks)
    )
    last_split_exc: Exception | None = None
    for split_attempt in range(2):
        try:
            raw, _ = await asyncio.wait_for(
                client.chat(_LLM_MIXED_SPLIT_PROMPT, user_prompt, temperature=0.0),
                timeout=25.0,
            )
            parsed = parse_llm_json(raw) if isinstance(raw, str) else None
            if isinstance(parsed, dict):
                mode = str(parsed.get("mode") or "").strip().lower()
                if mode == "inline":
                    return text, "", None
                if mode == "split":
                    raw_line = parsed.get("split_line")
                    split_line: int | None = None
                    if isinstance(raw_line, int) and not isinstance(raw_line, bool):
                        split_line = raw_line
                    elif isinstance(raw_line, str) and raw_line.strip().isdigit():
                        split_line = int(raw_line.strip())
                    if split_line is not None and 1 < split_line <= len(lines):
                        prob_part, ans_part = _slice_text_by_split_line(text, split_line)
                        if prob_part and ans_part:
                            return prob_part, ans_part, split_line
            raise ValueError("LLM mixed-document split returned invalid JSON")
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                last_split_exc = LLMUnavailableError(fatal_msg)
                break
            last_split_exc = exc
            if split_attempt == 0:
                logger.warning("LLM mixed-document split attempt 1 failed (%s), retrying", type(exc).__name__)

    if last_split_exc is not None:
        if raise_on_llm_unavailable:
            if isinstance(last_split_exc, LLMUnavailableError):
                raise last_split_exc
            raise LLMUnavailableError(
                f"LLM mixed-document split failed ({type(last_split_exc).__name__})."
            ) from last_split_exc
        logger.warning("LLM mixed-document split failed, falling back to rules")

    return _split_mixed_text_with_line(text)


def _strip_chapter_heading_lines(text: str, chapters: list[Any]) -> str:
    """将已识别的章节标题行替换为空行，避免规则切题时把章节标题粘进第一题题干。"""
    if not text or not chapters:
        return text
    heading_offsets = {ch.start_offset for ch in chapters}
    out: list[str] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        if offset in heading_offsets:
            out.append("\n")
        else:
            out.append(line)
        offset += len(line)
    return "".join(out)


def _norm_for_line_match(s: str) -> str:
    return re.sub(r"[\s$`]+", "", s or "")


def _tag_problems_with_chapter_and_no(
    problems: list[dict[str, Any]],
    source_text: str,
    chapters: list[Any],
    *,
    default_chapter: str | None = None,
) -> list[dict[str, Any]]:
    """根据题目在源文本中的首次出现位置，标注 chapter_hint 与原始 question_no。"""
    tagged: list[dict[str, Any]] = []
    search_cursor = 0
    chapter_local_counter: dict[str, int] = {}
    source_lines = source_text.splitlines() if source_text else []
    norm_source_lines = [_norm_for_line_match(ln) for ln in source_lines] if source_lines else []

    for idx, prob in enumerate(problems):
        item = dict(prob)
        q_text = str(item.get("question") or "").strip()
        qno = str(item.get("question_no") or "").strip() or extract_question_no_from_text(q_text)

        ch_hint = item.get("chapter_hint") or default_chapter
        if source_text and q_text:
            snippet = q_text[:24]
            pos = source_text.find(snippet, search_cursor)
            if pos < 0:
                pos = source_text.find(snippet)
            if pos >= 0:
                search_cursor = pos
                if not qno:
                    line_start = source_text.rfind("\n", 0, pos) + 1
                    line_end = source_text.find("\n", pos)
                    raw_line = source_text[line_start : (line_end if line_end >= 0 else len(source_text))]
                    qno = extract_question_no_from_text(raw_line)
                if chapters:
                    for ch in chapters:
                        if ch.start_offset <= pos < ch.end_offset:
                            ch_hint = ch.title
                            break
            elif not qno and norm_source_lines:
                # 当 LLM 微调公式空格或 $ 定界符导致精确子串定位失败时，按去空白/$ 归一化行找回原文题号
                norm_q = _norm_for_line_match(q_text)[:18]
                if len(norm_q) >= 6:
                    for ln_idx, n_ln in enumerate(norm_source_lines):
                        if norm_q in n_ln:
                            found_qno = extract_question_no_from_text(source_lines[ln_idx])
                            if found_qno:
                                qno = found_qno
                                break

        if not qno:
            ch_key = ch_hint or "__global__"
            chapter_local_counter[ch_key] = chapter_local_counter.get(ch_key, 0) + 1
            qno = str(chapter_local_counter[ch_key])
            item["_question_no_inferred"] = True

        item["question_no"] = qno
        item["chapter_hint"] = ch_hint
        tagged.append(item)
    return tagged


async def _cleanup_stale_unified_jobs(db: AsyncSession, *, user_id: uuid.UUID) -> None:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=CLEANUP_RETENTION_HOURS)
    paused_cutoff = now - timedelta(days=PAUSED_RETENTION_DAYS)
    rows = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                GeneratedAsset.updated_at < cutoff,
            )
        )
    ).scalars().all()
    stale_ids: list[uuid.UUID] = []
    for row in rows:
        if not isinstance(row.content, dict):
            continue
        st = row.content.get("status")
        if st in TERMINAL_UNIFIED_STATUSES:
            stale_ids.append(row.id)
        elif st == "paused" and row.updated_at is not None and as_utc(row.updated_at) < paused_cutoff:
            stale_ids.append(row.id)
    if stale_ids:
        await db.execute(sa_delete(GeneratedAsset).where(GeneratedAsset.id.in_(stale_ids)))


async def _update_unified_job(
    session_factory: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    updates: dict[str, Any],
) -> None:
    async with session_factory() as job_db:
        row = (
            await job_db.execute(
                select(GeneratedAsset).where(
                    GeneratedAsset.id == job_id,
                    GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return
        existing = row.content if isinstance(row.content, dict) else {}
        row.content = {**existing, **updates}
        row.updated_at = datetime.now(timezone.utc)
        await job_db.commit()


def _build_import_action_url(
    job_id: uuid.UUID,
    *,
    course_id: uuid.UUID | None = None,
    target_problem_set_id: uuid.UUID | None = None,
    completed_set_id: uuid.UUID | None = None,
    completed: bool = False,
) -> str:
    """根据导入上下文动态生成任务中心跳转链接（支持课程题库页与工坊独立题集）。"""
    if completed:
        if completed_set_id is not None:
            return f"/sets/{completed_set_id}"
        if course_id is not None:
            return f"/course/{course_id}/bank"
        return "/sets"
    if course_id is not None:
        return f"/course/{course_id}/bank?importJob={job_id}"
    if target_problem_set_id is not None:
        return f"/sets/{target_problem_set_id}?importJob={job_id}"
    return f"/sets?importJob={job_id}"


def _compute_chapter_hint_stats(problems: Any) -> dict[str, int]:
    if not isinstance(problems, list):
        return {"total": 0, "with_hint": 0, "without_hint": 0}
    total = len(problems)
    with_hint = sum(
        1 for p in problems if isinstance(p, dict) and str(p.get("chapter_hint") or "").strip()
    )
    return {"total": total, "with_hint": with_hint, "without_hint": total - with_hint}


def _serialize_unified_job(asset: GeneratedAsset) -> dict[str, Any]:
    c = asset.content if isinstance(asset.content, dict) else {}
    ch_stats = c.get("chapter_hint_stats")
    if not isinstance(ch_stats, dict):
        ch_stats = _compute_chapter_hint_stats(c.get("candidate_problems"))
    return {
        "job_id": str(asset.id),
        "course_id": str(asset.course_id) if asset.course_id is not None else None,
        "target_problem_set_id": c.get("target_problem_set_id"),
        "center_task_id": c.get("center_task_id"),
        "status": str(c.get("status") or "running"),
        "phase": str(c.get("phase") or ""),
        "completed_steps": int(c.get("completed_steps") or 0),
        "total_steps": int(c.get("total_steps") or 0),
        "error": c.get("error"),
        "options": c.get("options") or {},
        "sources_summary": c.get("sources_summary") or [],
        "chapter_plan": c.get("chapter_plan"),
        "chapter_hint_stats": ch_stats,
        "qa_match_report": c.get("qa_match_report"),
        "qa_verification": c.get("qa_verification"),
        "problem_count": int(c.get("problem_count") or 0),
        "preview_duplicates_skipped": int(c.get("preview_duplicates_skipped") or 0),
        "problem_previews": c.get("problem_previews") or [],
        "flashcard_count": int(c.get("flashcard_count") or 0),
        "warnings": c.get("warnings") or [],
        "pause_info": c.get("pause_info"),
        "diagnostic_log": c.get("diagnostic_log"),
        "apply_result": c.get("apply_result"),
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
        "updated_at": asset.updated_at.isoformat() if asset.updated_at else None,
    }


async def _extract_scanned_pdf_markdown(
    file_path: Path,
    filename: str,
    page_start: int,
    page_end: int,
    is_cancelled,
    on_page_progress=None,
) -> tuple[str, list[str]]:
    """未配置 MinerU 时的兜底通道：并发 2 逐页 VLM 转纯 Markdown 并按页序拼接为整本连续文本。"""
    sem = asyncio.Semaphore(2)
    page_md: dict[int, str] = {}
    warnings: list[str] = []
    total_pages = page_end - page_start + 1
    completed_pages = 0

    async def _ocr_md_one(pnum: int) -> None:
        nonlocal completed_pages
        async with sem:
            if is_cancelled():
                raise ImportJobCancelledError("Unified import job cancelled.")
            try:
                jpeg_bytes = await asyncio.to_thread(
                    render_pdf_single_page_to_jpeg,
                    file_path,
                    pnum,
                )
                payload = {
                    "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                    "media_type": "image/jpeg",
                }
                del jpeg_bytes
                md = await extract_markdown_from_image(
                    payload,
                    filename=f"{filename}#p{pnum}",
                    is_cancelled=is_cancelled,
                )
                if md.strip():
                    page_md[pnum] = md.strip()
            except ImportJobCancelledError:
                raise
            except AppError as exc:
                if "does not support image" in exc.message.lower() or "requires a real vision" in exc.message.lower():
                    raise
                warnings.append(f"{filename} 第 {pnum} 页识图失败：{exc.message}")
            except Exception as exc:
                warnings.append(f"{filename} 第 {pnum} 页识图异常：{type(exc).__name__}")
            finally:
                completed_pages += 1
                if on_page_progress is not None:
                    await on_page_progress(completed_pages, total_pages)

    await asyncio.gather(*[_ocr_md_one(pnum) for pnum in range(page_start, page_end + 1)])
    parts = [page_md[p] for p in range(page_start, page_end + 1) if p in page_md]
    return "\n\n".join(parts), warnings


async def _run_unified_import_job(
    job_id: uuid.UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    course_id: uuid.UUID | None,
    center_task_id: uuid.UUID,
    resolved_sources: list[dict[str, Any]],
    options: dict[str, Any],
    resume_checkpoint: dict[str, Any] | None = None,
    use_llm_override: bool | None = None,
    user_id: uuid.UUID | None = None,
    target_problem_set_id: uuid.UUID | None = None,
) -> None:
    """在后台统一导入协程入口按 user_id 绑定 LLM/MinerU 凭据上下文。"""
    from services.llm.context import bind_user_llm_context_by_id

    if user_id is not None:
        async with bind_user_llm_context_by_id(
            session_factory,
            user_id,
            course_id=course_id,
            call_source="unified_import",
        ):
            await _run_unified_import_job_impl(
                job_id,
                session_factory=session_factory,
                course_id=course_id,
                center_task_id=center_task_id,
                resolved_sources=resolved_sources,
                options=options,
                resume_checkpoint=resume_checkpoint,
                use_llm_override=use_llm_override,
                target_problem_set_id=target_problem_set_id,
            )
        return

    await _run_unified_import_job_impl(
        job_id,
        session_factory=session_factory,
        course_id=course_id,
        center_task_id=center_task_id,
        resolved_sources=resolved_sources,
        options=options,
        resume_checkpoint=resume_checkpoint,
        use_llm_override=use_llm_override,
        target_problem_set_id=target_problem_set_id,
    )


async def _run_unified_import_job_impl(
    job_id: uuid.UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    course_id: uuid.UUID | None,
    center_task_id: uuid.UUID,
    resolved_sources: list[dict[str, Any]],
    options: dict[str, Any],
    resume_checkpoint: dict[str, Any] | None = None,
    use_llm_override: bool | None = None,
    target_problem_set_id: uuid.UUID | None = None,
) -> None:
    from services.practice.importer import empty_dedupe_snapshot

    total_steps = len(resolved_sources) + 2
    cp = resume_checkpoint if isinstance(resume_checkpoint, dict) else {}
    completed_steps = int(cp.get("completed_steps") or 0)
    review_action_url = _build_import_action_url(
        job_id, course_id=course_id, target_problem_set_id=target_problem_set_id
    )

    def _is_cancelled() -> bool:
        return job_id in _CANCELLED_UNIFIED_IDS

    async def _progress(phase: str, step_done: int) -> None:
        if _is_cancelled():
            return
        await _update_unified_job(
            session_factory,
            job_id,
            {
                "status": "running",
                "phase": phase,
                "completed_steps": step_done,
                "total_steps": total_steps,
            },
        )
        await update_center_task_progress(
            center_task_id,
            summary=f"{phase}（{step_done}/{total_steps}）",
            metadata_patch={
                "completed_chunks": step_done,
                "total_chunks": total_steps,
            },
            session_factory=session_factory,
        )

    # 断点跟踪变量（外层 except LLMUnavailableError 直接落盘）
    current_stage: str = str(cp.get("stage") or "heading_classification")
    cur_file_index: int = int(cp.get("file_index") or 0)
    cur_answer_done: bool = bool(cp.get("answer_done_for_current_file") or False)
    cur_span_index: int = int(cp.get("span_index") or 0)
    cur_file_chapters_done: bool = bool(cp.get("current_file_chapters_done") or False)
    cur_file_problem_count: int = int(cp.get("current_file_problem_count") or 0)
    cur_file_answer_count: int = int(cp.get("current_file_answer_count") or 0)
    raw_eff_role = cp.get("current_file_effective_role")
    cur_file_effective_role: str | None = (
        raw_eff_role
        if isinstance(raw_eff_role, str) and raw_eff_role in {"questions", "answers", "mixed", "outline"}
        else None
    )
    cur_file_mixed_split_done: bool = bool(cp.get("current_file_mixed_split_done") or False)
    raw_split_line = cp.get("current_file_mixed_split_line")
    cur_file_mixed_split_line: int | None = (
        int(raw_split_line)
        if isinstance(raw_split_line, int) and not isinstance(raw_split_line, bool)
        else None
    )

    heading_map: HeadingClassification | None = (
        HeadingClassification.from_dict(cp["heading_map"])
        if isinstance(cp.get("heading_map"), dict)
        else None
    )
    all_chapter_titles: list[str] = list(cp.get("all_chapter_titles") or [])
    all_problems: list[dict[str, Any]] = [dict(p) for p in (cp.get("all_problems") or []) if isinstance(p, dict)]
    all_answers: list[AnswerEntry] = [
        AnswerEntry.from_dict(a) if isinstance(a, dict) else a
        for a in (cp.get("all_answers") or [])
        if isinstance(a, (dict, AnswerEntry))
    ]
    all_flashcards: list[dict[str, Any]] = [dict(f) for f in (cp.get("all_flashcards") or []) if isinstance(f, dict)]
    sources_summary: list[dict[str, Any]] = [dict(s) for s in (cp.get("sources_summary") or []) if isinstance(s, dict)]
    warnings: list[str] = list(cp.get("warnings") or [])
    stage2_skipped_duplicates: int = int(cp.get("stage2_skipped_duplicates") or 0)

    try:
        if _is_cancelled():
            raise ImportJobCancelledError("Cancelled before start")

        extract_outline = bool(options.get("extract_outline", True))
        extract_problems = bool(options.get("extract_problems", True))
        extract_answers = bool(options.get("extract_answers", True))
        extract_flashcards = bool(options.get("extract_flashcards", False))
        base_use_llm = bool(options.get("use_llm_parser", True))
        use_llm_parser = base_use_llm if use_llm_override is None else bool(use_llm_override)
        is_rule_fallback_mode = use_llm_override is False and base_use_llm
        reorder_by_file = bool(options.get("reorder_by_file", False))
        effective_concurrency = resolve_import_llm_concurrency(options.get("llm_concurrency"))
        job_llm_sem = asyncio.Semaphore(effective_concurrency)

        if is_rule_fallback_mode and "user_selected_rule_fallback_after_pause" not in warnings:
            warnings.append("user_selected_rule_fallback_after_pause")

        start_file_index = cur_file_index if resume_checkpoint else 0
        skip_file_stage = bool(
            resume_checkpoint
            and current_stage in {"chapter_structuring", "semantic_matching"}
        )

        # ── Stage 1：将待处理源文件转为文本/载荷（续跑时跳过已完成的 idx < start_file_index）──
        prepared_sources: list[dict[str, Any]] = []
        if not skip_file_stage:
            for src_idx, src in enumerate(resolved_sources):
                if src_idx < start_file_index:
                    continue
                if _is_cancelled():
                    raise ImportJobCancelledError("Cancelled")

                filename = src["filename"]
                ext = src["ext"]
                file_path = Path(src["disk_path"])
                req_role = src["role"]
                await _progress(f"正在读取：{filename}", completed_steps)

                raw_text = ""
                direct_items: list[dict[str, Any]] | None = None
                image_payload: dict[str, str] | None = None
                apkg_flashcards: list[dict[str, Any]] = []
                format_hint: str = "auto"
                parser_engine: Literal["mineru", "vlm_markdown", "text"] = "text"

                if ext == ".pdf":
                    format_hint = "pdf"
                    if src["use_vision_ocr"]:
                        if is_mineru_configured():
                            parser_engine = "mineru"

                            async def _on_mineru_progress(msg: str) -> None:
                                await _progress(msg, completed_steps)

                            raw_text = await parse_pdf_via_mineru(
                                file_path,
                                filename,
                                page_start=src["page_start"],
                                page_end=src["page_end"],
                                total_pages=src.get("total_pages"),
                                is_ocr=True,
                                on_progress=_on_mineru_progress,
                                is_cancelled=_is_cancelled,
                            )
                        else:
                            parser_engine = "vlm_markdown"

                            async def _on_md_page(done_p: int, total_p: int, fname: str = filename) -> None:
                                await _progress(f"VLM 转写 Markdown：{fname}（{done_p}/{total_p} 页）", completed_steps)

                            raw_text, ocr_warns = await _extract_scanned_pdf_markdown(
                                file_path,
                                filename,
                                src["page_start"],
                                src["page_end"],
                                _is_cancelled,
                                on_page_progress=_on_md_page,
                            )
                            warnings.extend(ocr_warns)
                    else:
                        raw_text = await asyncio.to_thread(
                            extract_pdf_pages_text,
                            file_path,
                            src["page_start"],
                            src["page_end"],
                            max_pages=src["max_pages"],
                        )
                elif ext == ".apkg":
                    from services.practice.input_parsers import apkg_cards_to_problem_items

                    format_hint = "apkg"
                    data = await asyncio.to_thread(file_path.read_bytes)
                    cards, apkg_warns = await asyncio.to_thread(parse_apkg_bytes, data)
                    warnings.extend(apkg_warns)
                    if extract_flashcards and course_id is not None:
                        apkg_flashcards = apkg_cards_to_flashcards(cards, course_id=course_id)
                    if extract_problems:
                        direct_items = apkg_cards_to_problem_items(cards)
                else:
                    data = await asyncio.to_thread(file_path.read_bytes)
                    extracted = await extract_upload_payload(filename, data)
                    warnings.extend(extracted.warnings)
                    direct_items = extracted.items
                    raw_text = extracted.raw_text or ""
                    image_payload = extracted.image_payload
                    format_hint = extracted.format_hint or "auto"

                if _is_cancelled():
                    raise ImportJobCancelledError("Cancelled")

                is_md_table_structured = False
                if (
                    format_hint not in _STRUCTURED_FORMATS
                    and direct_items is None
                    and image_payload is None
                    and raw_text
                    and "|" in raw_text
                ):
                    from services.practice.markdown_table_parser import extract_markdown_table_records

                    md_probe = extract_markdown_table_records(raw_text)
                    is_md_table_structured = md_probe.is_pure_question_bank_table_doc

                prepared_sources.append(
                    {
                        "src_idx": src_idx,
                        "src": src,
                        "filename": filename,
                        "req_role": req_role,
                        "format_hint": format_hint,
                        "is_md_table_structured": is_md_table_structured,
                        "parser_engine": parser_engine,
                        "raw_text": raw_text,
                        "direct_items": direct_items,
                        "image_payload": image_payload,
                        "apkg_flashcards": apkg_flashcards,
                    }
                )

        # ── Stage 1.5：跨文件汇总候选标题并调用一次轻量 LLM 统一白名单分类 ──
        if _is_cancelled():
            raise ImportJobCancelledError("Cancelled")
        need_heading_classify = (
            not skip_file_stage
            and use_llm_parser
            and heading_map is None
            and not (resume_checkpoint and current_stage == "file_parsing")
        )
        if need_heading_classify:
            current_stage = "heading_classification"
            all_raw_headings: list[str] = []
            seen_h: set[str] = set()
            for p_src in prepared_sources:
                if p_src.get("format_hint") in _STRUCTURED_FORMATS or p_src.get("is_md_table_structured"):
                    continue
                if p_src["raw_text"]:
                    for h in collect_raw_headings(p_src["raw_text"]):
                        if h not in seen_h:
                            seen_h.add(h)
                            all_raw_headings.append(h)
            if all_raw_headings:
                await _progress("正在识别文档章节与栏目结构", completed_steps)
                heading_map = await classify_headings_with_llm(
                    all_raw_headings,
                    raise_on_llm_unavailable=use_llm_parser,
                    max_concurrency=effective_concurrency,
                    semaphore=job_llm_sem,
                )
                if heading_map is None:
                    warnings.append("llm_heading_classifier_fallback_to_rules")
        if _is_cancelled():
            raise ImportJobCancelledError("Cancelled")

        # ── Stage 2：使用共享白名单 heading_map 并发解析多文件（共享 job_llm_sem + 严格前缀提交保序与断点续跑） ──
        if not skip_file_stage:
            current_stage = "file_parsing"
            import_mode_s2 = str(options.get("import_mode") or "bank")
            is_paper_import_s2 = import_mode_s2 in ("single_paper", "multi_paper")
            stage2_skip_dup_global = bool(options.get("skip_duplicates", True)) and not is_paper_import_s2

            # 多文件共享同一份去重快照与 LLM client，避免每个文件重复查库
            shared_dedupe_snapshot: Any | None = None
            if stage2_skip_dup_global and len(prepared_sources) > 1:
                if target_problem_set_id is not None or course_id is not None:
                    async with session_factory() as snap_db:
                        shared_dedupe_snapshot = await load_existing_dedupe_snapshot(
                            snap_db, course_id, problem_set_id=target_problem_set_id
                        )
                else:
                    shared_dedupe_snapshot = empty_dedupe_snapshot()

            # 若是从某文件半途 span 断点恢复，先顺序跑完该文件，再将其余文件全部并行跑满并发池
            serial_sources: list[dict[str, Any]] = []
            parallel_sources: list[dict[str, Any]] = []
            if len(prepared_sources) > 1 and effective_concurrency > 1:
                if resume_checkpoint and cur_span_index > 0:
                    serial_sources = prepared_sources[:1]
                    parallel_sources = prepared_sources[1:]
                else:
                    parallel_sources = list(prepared_sources)
            else:
                serial_sources = list(prepared_sources)

            async def _parse_independent_file(p_src: dict[str, Any]) -> dict[str, Any]:
                """独立协程解析单个源文件（多文件并发时共享 job_llm_sem，绝不直接写外层共享列表）。"""
                if _is_cancelled():
                    raise ImportJobCancelledError("Cancelled")

                src_idx = int(p_src["src_idx"])
                src = p_src["src"]
                filename = p_src["filename"]
                req_role = p_src["req_role"]
                format_hint = str(p_src.get("format_hint") or "auto")
                is_structured_format = (format_hint in _STRUCTURED_FORMATS) or bool(
                    p_src.get("is_md_table_structured")
                )
                parser_engine = p_src["parser_engine"]
                raw_text = p_src["raw_text"]
                direct_items = p_src["direct_items"]
                image_payload = p_src["image_payload"]
                apkg_flashcards = list(p_src.get("apkg_flashcards") or [])

                f_warnings: list[str] = []
                f_problems: list[dict[str, Any]] = []
                f_answers: list[AnswerEntry] = []
                f_skipped_dups = 0

                effective_role = (
                    req_role
                    if req_role != "auto"
                    else (
                        "questions"
                        if (is_structured_format or direct_items is not None or image_payload is not None)
                        else await _detect_auto_role_with_llm(
                            filename,
                            raw_text,
                            use_llm_parser=use_llm_parser,
                            raise_on_llm_unavailable=use_llm_parser,
                        )
                    )
                )

                chapters_in_file = (
                    []
                    if is_structured_format or not raw_text
                    else extract_chapters_from_text(raw_text, heading_map=heading_map)
                )
                f_chapters = deduplicate_file_chapters(chapters_in_file) if extract_outline and chapters_in_file else []

                prob_text = raw_text
                ans_text = ""
                if effective_role == "answers":
                    prob_text = ""
                    ans_text = raw_text
                    direct_items = None
                elif effective_role == "outline":
                    prob_text = ""
                    ans_text = ""
                    direct_items = None
                elif effective_role == "mixed" and raw_text:
                    prob_text, ans_text, _ = await _split_mixed_text_with_llm(
                        raw_text,
                        use_llm_parser=use_llm_parser,
                        raise_on_llm_unavailable=use_llm_parser,
                    )

                src_paper_group_id = str(
                    src.get("paper_group_id")
                    or (src["source_id"] if import_mode_s2 == "multi_paper" else "single")
                )

                if extract_answers and ans_text:
                    if use_llm_parser:
                        ans_entries, ans_warns = await extract_answer_entries_with_llm(
                            ans_text,
                            heading_map=heading_map,
                            is_cancelled=_is_cancelled,
                            raise_on_llm_unavailable=use_llm_parser,
                            max_concurrency=effective_concurrency,
                            semaphore=job_llm_sem,
                        )
                        f_warnings.extend(ans_warns)
                    else:
                        ans_entries = extract_answer_entries(ans_text, heading_map=heading_map)
                    f_answers.extend(
                        dataclass_replace(
                            e,
                            source_id=str(src["source_id"]),
                            paper_group_id=src_paper_group_id,
                        )
                        for e in ans_entries
                    )

                if extract_problems and (direct_items or prob_text.strip() or image_payload):
                    if is_structured_format:
                        dry_res = await import_practice_problems(
                            None,
                            course_id=course_id,
                            problem_set_id=target_problem_set_id,
                            items=direct_items,
                            raw_text=prob_text or None,
                            input_format=format_hint,
                            skip_duplicates=stage2_skip_dup_global,
                            dry_run=True,
                            check_coverage=False,
                            use_llm_parser=use_llm_parser,
                            auto_complete_solutions=True,
                            source_priority=str(options.get("source_priority") or "exercise"),
                            source_label=options.get("source_label"),
                            filename=filename,
                            is_cancelled=_is_cancelled,
                            raise_on_llm_unavailable=use_llm_parser,
                            existing_dedupe_snapshot=shared_dedupe_snapshot,
                            skip_llm_dedupe=True,
                            llm_concurrency=effective_concurrency,
                            llm_semaphore=job_llm_sem,
                        )
                        f_warnings.extend(dry_res.warnings)
                        f_skipped_dups += int(getattr(dry_res, "skipped_duplicates", 0) or 0)
                        parsed_items = [dict(it) for it in dry_res.preview_items]
                        tagged = _tag_problems_with_chapter_and_no(parsed_items, "", [])
                        for t_item in tagged:
                            t_item["_source_role"] = effective_role
                            t_item["_source_id"] = str(src["source_id"])
                            t_item["_paper_group_id"] = src_paper_group_id
                            t_item["section_type"] = normalize_section_type(t_item.get("question_type")) or None
                            if is_rule_fallback_mode or dry_res.parser_used == "rules_fallback":
                                t_item["_parsed_by_rule_fallback"] = True
                        f_problems.extend(tagged)
                    elif direct_items or image_payload:
                        dry_res = await import_practice_problems(
                            None,
                            course_id=course_id,
                            problem_set_id=target_problem_set_id,
                            items=direct_items,
                            raw_text=None,
                            input_format="json" if direct_items else "auto",
                            skip_duplicates=stage2_skip_dup_global,
                            dry_run=True,
                            check_coverage=False,
                            use_llm_parser=use_llm_parser and (direct_items is None),
                            auto_complete_solutions=True,
                            source_priority=str(options.get("source_priority") or "exercise"),
                            source_label=options.get("source_label"),
                            filename=filename,
                            image_payload=image_payload,
                            is_cancelled=_is_cancelled,
                            raise_on_llm_unavailable=use_llm_parser and (direct_items is None),
                            existing_dedupe_snapshot=shared_dedupe_snapshot,
                            skip_llm_dedupe=True,
                            llm_concurrency=effective_concurrency,
                            llm_semaphore=job_llm_sem,
                        )
                        f_warnings.extend(dry_res.warnings)
                        f_skipped_dups += int(getattr(dry_res, "skipped_duplicates", 0) or 0)
                        parsed_items = [dict(it) for it in dry_res.preview_items]
                        tagged = _tag_problems_with_chapter_and_no(parsed_items, prob_text, chapters_in_file)
                        for t_item in tagged:
                            t_item["_source_role"] = effective_role
                            t_item["_source_id"] = str(src["source_id"])
                            t_item["_paper_group_id"] = src_paper_group_id
                            if is_rule_fallback_mode:
                                t_item["_parsed_by_rule_fallback"] = True
                        f_problems.extend(tagged)
                    else:
                        spans = extract_section_spans(prob_text, heading_map=heading_map)
                        f_shared_client: Any | None = None
                        if use_llm_parser and any(sp.text.strip() for sp in spans):
                            try:
                                f_shared_client = practice_importer.get_llm_client()
                            except Exception:
                                f_shared_client = None

                        async def _run_span(sp_obj: Any) -> tuple[list[dict[str, Any]], list[str], int]:
                            if not sp_obj.text.strip():
                                return [], [], 0
                            dry_r = await import_practice_problems(
                                None,
                                course_id=course_id,
                                raw_text=sp_obj.text,
                                input_format="auto",
                                skip_duplicates=stage2_skip_dup_global,
                                dry_run=True,
                                check_coverage=False,
                                use_llm_parser=use_llm_parser,
                                auto_complete_solutions=True,
                                source_priority=str(options.get("source_priority") or "exercise"),
                                source_label=options.get("source_label"),
                                filename=filename,
                                is_cancelled=_is_cancelled,
                                raise_on_llm_unavailable=use_llm_parser,
                                existing_dedupe_snapshot=shared_dedupe_snapshot,
                                skip_llm_dedupe=True,
                                llm_concurrency=effective_concurrency,
                                llm_semaphore=job_llm_sem,
                                llm_client=f_shared_client,
                            )
                            sp_items = [
                                dict(it) for it in dry_r.preview_items if not _is_noise_problem_item(it)
                            ]
                            t_span = _tag_problems_with_chapter_and_no(
                                sp_items, sp_obj.text, [], default_chapter=sp_obj.chapter_title
                            )
                            for t_item in t_span:
                                t_item["chapter_hint"] = t_item.get("chapter_hint") or sp_obj.chapter_title
                                t_item["sub_group"] = sp_obj.sub_group
                                t_item["_source_role"] = effective_role
                                t_item["_source_id"] = str(src["source_id"])
                                t_item["_paper_group_id"] = src_paper_group_id
                                t_item["section_type"] = sp_obj.section_type or normalize_section_type(
                                    t_item.get("question_type")
                                ) or None
                                if is_rule_fallback_mode or dry_r.parser_used == "rules_fallback":
                                    t_item["_parsed_by_rule_fallback"] = True
                            return (
                                t_span,
                                list(dry_r.warnings),
                                int(getattr(dry_r, "skipped_duplicates", 0) or 0),
                            )

                        span_tasks = [asyncio.create_task(_run_span(sp_o)) for sp_o in spans]
                        try:
                            span_outcomes = await asyncio.gather(*span_tasks)
                        except BaseException:
                            for t in span_tasks:
                                if not t.done():
                                    t.cancel()
                            await asyncio.gather(*span_tasks, return_exceptions=True)
                            raise
                        for t_span, sp_warns, sp_skip in span_outcomes:
                            f_problems.extend(t_span)
                            f_warnings.extend(sp_warns)
                            f_skipped_dups += sp_skip

                p_src["raw_text"] = ""
                p_src["image_payload"] = None
                return {
                    "src_idx": src_idx,
                    "chapters": f_chapters,
                    "problems": f_problems,
                    "answers": f_answers,
                    "flashcards": apkg_flashcards,
                    "warnings": f_warnings,
                    "skipped_duplicates": f_skipped_dups,
                    "summary": {
                        "source_id": src["source_id"],
                        "filename": filename,
                        "role": effective_role,
                        "parser_engine": parser_engine,
                        "chapters_found": len(deduplicate_file_chapters(chapters_in_file)),
                        "problems_found": len(f_problems),
                        "answers_found": len(f_answers),
                    },
                }

            for p_src in serial_sources:
                if _is_cancelled():
                    raise ImportJobCancelledError("Cancelled")

                src_idx = int(p_src["src_idx"])
                is_resuming_this_file = bool(resume_checkpoint and src_idx == start_file_index)
                cur_file_index = src_idx
                if not is_resuming_this_file:
                    cur_answer_done = False
                    cur_span_index = 0
                    cur_file_chapters_done = False
                    cur_file_problem_count = 0
                    cur_file_answer_count = 0
                    cur_file_effective_role = None
                    cur_file_mixed_split_done = False
                    cur_file_mixed_split_line = None

                src = p_src["src"]
                filename = p_src["filename"]
                req_role = p_src["req_role"]
                format_hint = str(p_src.get("format_hint") or "auto")
                is_structured_format = (format_hint in _STRUCTURED_FORMATS) or bool(
                    p_src.get("is_md_table_structured")
                )
                parser_engine = p_src["parser_engine"]
                raw_text = p_src["raw_text"]
                direct_items = p_src["direct_items"]
                image_payload = p_src["image_payload"]
                apkg_flashcards = p_src.get("apkg_flashcards") or []
                await _progress(f"正在解析：{filename}", completed_steps)

                if is_resuming_this_file and cur_file_effective_role:
                    effective_role = cur_file_effective_role
                else:
                    effective_role = (
                        req_role
                        if req_role != "auto"
                        else (
                            "questions"
                            if (is_structured_format or direct_items is not None or image_payload is not None)
                            else await _detect_auto_role_with_llm(
                                filename,
                                raw_text,
                                use_llm_parser=use_llm_parser,
                                raise_on_llm_unavailable=use_llm_parser,
                            )
                        )
                    )
                    cur_file_effective_role = effective_role

                chapters_in_file = (
                    []
                    if is_structured_format or not raw_text
                    else extract_chapters_from_text(raw_text, heading_map=heading_map)
                )
                if not cur_file_chapters_done:
                    if extract_outline and chapters_in_file:
                        all_chapter_titles.extend(deduplicate_file_chapters(chapters_in_file))
                    if apkg_flashcards:
                        all_flashcards.extend(apkg_flashcards)
                    cur_file_chapters_done = True

                prob_text = raw_text
                ans_text = ""
                if effective_role == "answers":
                    prob_text = ""
                    ans_text = raw_text
                    direct_items = None
                elif effective_role == "outline":
                    prob_text = ""
                    ans_text = ""
                    direct_items = None
                elif effective_role == "mixed" and raw_text:
                    if is_resuming_this_file and cur_file_mixed_split_done:
                        prob_text, ans_text = _slice_text_by_split_line(raw_text, cur_file_mixed_split_line)
                    else:
                        prob_text, ans_text, split_line = await _split_mixed_text_with_llm(
                            raw_text,
                            use_llm_parser=use_llm_parser,
                            raise_on_llm_unavailable=use_llm_parser,
                        )
                        cur_file_mixed_split_done = True
                        cur_file_mixed_split_line = split_line

                import_mode = str(options.get("import_mode") or "bank")
                is_paper_import = import_mode in ("single_paper", "multi_paper")
                src_paper_group_id = str(
                    src.get("paper_group_id")
                    or (src["source_id"] if import_mode == "multi_paper" else "single")
                )

                if extract_answers and ans_text and not cur_answer_done:
                    if use_llm_parser:
                        async def _on_ans_progress(
                            done_c: int,
                            tot_c: int,
                            cnt_c: int,
                            _fname: str = filename,
                        ) -> None:
                            await _progress(
                                f"结构化提取答案：{_fname}（分块 {done_c}/{tot_c}，已提取 {cnt_c} 条）",
                                completed_steps,
                            )

                        ans_entries, ans_warns = await extract_answer_entries_with_llm(
                            ans_text,
                            heading_map=heading_map,
                            on_progress=_on_ans_progress,
                            is_cancelled=_is_cancelled,
                            raise_on_llm_unavailable=use_llm_parser,
                            max_concurrency=effective_concurrency,
                            semaphore=job_llm_sem,
                        )
                        warnings.extend(ans_warns)
                    else:
                        ans_entries = extract_answer_entries(ans_text, heading_map=heading_map)
                    tagged_ans = [
                        dataclass_replace(
                            e,
                            source_id=str(src["source_id"]),
                            paper_group_id=src_paper_group_id,
                        )
                        for e in ans_entries
                    ]
                    all_answers.extend(tagged_ans)
                    cur_file_answer_count += len(tagged_ans)
                    cur_answer_done = True

                if extract_problems and (direct_items or prob_text.strip() or image_payload):
                    stage2_skip_dup = bool(options.get("skip_duplicates", True)) and not is_paper_import
                    if is_structured_format:
                        # 结构化文件（JSON / CSV / XLSX）跳过正文分块与标题切分，直接整文件送统一解析器
                        async def _on_structured_progress(
                            done_c: int,
                            tot_c: int,
                            parsed_c: int,
                            _failed_c: int,
                            _fname: str = filename,
                        ) -> None:
                            await _progress(
                                f"结构化拆题：{_fname}（分块 {done_c}/{tot_c}，已解析 {parsed_c} 题）",
                                completed_steps,
                            )

                        async with session_factory() as parse_db:
                            struct_snapshot = (
                                await load_existing_dedupe_snapshot(
                                    parse_db, course_id, problem_set_id=target_problem_set_id
                                )
                                if stage2_skip_dup
                                else None
                            )
                            dry_res = await import_practice_problems(
                                parse_db,
                                course_id=course_id,
                                problem_set_id=target_problem_set_id,
                                items=direct_items,
                                raw_text=prob_text or None,
                                input_format=format_hint,
                                skip_duplicates=stage2_skip_dup,
                                dry_run=True,
                                check_coverage=False,
                                use_llm_parser=use_llm_parser,
                                auto_complete_solutions=True,
                                source_priority=str(options.get("source_priority") or "exercise"),
                                source_label=options.get("source_label"),
                                filename=filename,
                                on_progress=_on_structured_progress,
                                is_cancelled=_is_cancelled,
                                raise_on_llm_unavailable=use_llm_parser,
                                existing_dedupe_snapshot=struct_snapshot,
                                skip_llm_dedupe=True,
                                llm_concurrency=effective_concurrency,
                                llm_semaphore=job_llm_sem,
                            )
                        warnings.extend(dry_res.warnings)
                        stage2_skipped_duplicates += int(getattr(dry_res, "skipped_duplicates", 0) or 0)
                        parsed_items = [dict(it) for it in dry_res.preview_items]
                        tagged = _tag_problems_with_chapter_and_no(parsed_items, "", [])
                        for t_item in tagged:
                            t_item["_source_role"] = effective_role
                            t_item["_source_id"] = str(src["source_id"])
                            t_item["_paper_group_id"] = src_paper_group_id
                            t_item["section_type"] = normalize_section_type(
                                t_item.get("question_type")
                            ) or None
                            if is_rule_fallback_mode or dry_res.parser_used == "rules_fallback":
                                t_item["_parsed_by_rule_fallback"] = True
                        all_problems.extend(tagged)
                        cur_file_problem_count += len(tagged)
                    elif direct_items or image_payload:
                        async with session_factory() as parse_db:
                            direct_snapshot = (
                                await load_existing_dedupe_snapshot(
                                    parse_db, course_id, problem_set_id=target_problem_set_id
                                )
                                if stage2_skip_dup
                                else None
                            )
                            dry_res = await import_practice_problems(
                                parse_db,
                                course_id=course_id,
                                problem_set_id=target_problem_set_id,
                                items=direct_items,
                                raw_text=None,
                                input_format="json" if direct_items else "auto",
                                skip_duplicates=stage2_skip_dup,
                                dry_run=True,
                                check_coverage=False,
                                use_llm_parser=use_llm_parser and (direct_items is None),
                                auto_complete_solutions=True,
                                source_priority=str(options.get("source_priority") or "exercise"),
                                source_label=options.get("source_label"),
                                filename=filename,
                                image_payload=image_payload,
                                is_cancelled=_is_cancelled,
                                raise_on_llm_unavailable=use_llm_parser and (direct_items is None),
                                existing_dedupe_snapshot=direct_snapshot,
                                skip_llm_dedupe=True,
                                llm_concurrency=effective_concurrency,
                                llm_semaphore=job_llm_sem,
                            )
                        warnings.extend(dry_res.warnings)
                        stage2_skipped_duplicates += int(getattr(dry_res, "skipped_duplicates", 0) or 0)
                        parsed_items = [dict(it) for it in dry_res.preview_items]
                        tagged = _tag_problems_with_chapter_and_no(parsed_items, prob_text, chapters_in_file)
                        for t_item in tagged:
                            t_item["_source_role"] = effective_role
                            t_item["_source_id"] = str(src["source_id"])
                            t_item["_paper_group_id"] = src_paper_group_id
                            if is_rule_fallback_mode:
                                t_item["_parsed_by_rule_fallback"] = True
                        all_problems.extend(tagged)
                        cur_file_problem_count += len(tagged)
                    else:
                        # Stage 2：按 (chapter_title, sub_group, section_type, block_text) 语义块波次并发解析，0-based 精确前缀断点续跑
                        spans = extract_section_spans(prob_text, heading_map=heading_map)
                        total_spans = len(spans)
                        skip_dup_opt = stage2_skip_dup
                        existing_snapshot = None
                        if skip_dup_opt and cur_span_index < total_spans:
                            if target_problem_set_id is not None or course_id is not None:
                                async with session_factory() as snap_db:
                                    existing_snapshot = await load_existing_dedupe_snapshot(
                                        snap_db, course_id, problem_set_id=target_problem_set_id
                                    )
                            else:
                                existing_snapshot = empty_dedupe_snapshot()

                        has_non_empty_span = any(
                            sp.text.strip() for sp in spans[cur_span_index:]
                        )
                        shared_llm_client: Any | None = None
                        if use_llm_parser and has_non_empty_span:
                            try:
                                shared_llm_client = practice_importer.get_llm_client()
                            except Exception:
                                # 获取失败交由 _parse_text_with_llm_fallback 按原契约包装为 LLMUnavailableError（含 is_mock_client）
                                shared_llm_client = None

                        wave_size = max(1, effective_concurrency)
                        progress_lock = asyncio.Lock()
                        last_progress_ts = 0.0

                        while cur_span_index < total_spans:
                            if _is_cancelled():
                                raise ImportJobCancelledError("Cancelled")

                            wave_start = cur_span_index
                            wave_slice = list(
                                enumerate(spans[wave_start : wave_start + wave_size], start=wave_start)
                            )
                            wave_end = wave_slice[-1][0]

                            await _progress(
                                f"结构化拆题：{filename}（区块 {wave_start + 1}-{wave_end + 1}/{total_spans}）",
                                completed_steps,
                            )

                            completed_ok: dict[int, tuple[list[dict[str, Any]], list[str], int]] = {}
                            wave_errors: dict[int, Exception] = {}
                            task_to_idx: dict[asyncio.Task[tuple[list[dict[str, Any]], list[str], int]], int] = {}

                            async def _parse_one_span(
                                s_idx: int,
                                sp: Any,
                            ) -> tuple[list[dict[str, Any]], list[str], int]:
                                async def _on_chunk_progress(
                                    done_c: int,
                                    tot_c: int,
                                    parsed_c: int,
                                    _failed_c: int,
                                    _s_num: int = s_idx + 1,
                                    _s_tot: int = total_spans,
                                    _fname: str = filename,
                                ) -> None:
                                    nonlocal last_progress_ts
                                    # 忽略 done_c == 0 防止高并发下进度回调重排造成倒退
                                    if done_c == 0 or _is_cancelled():
                                        return
                                    async with progress_lock:
                                        if _is_cancelled():
                                            return
                                        now = time.monotonic()
                                        if (now - last_progress_ts) >= 1.5 or done_c >= tot_c:
                                            last_progress_ts = now
                                            await _progress(
                                                f"结构化拆题：{_fname}（区块 {_s_num}/{_s_tot}，分块 {done_c}/{tot_c}）",
                                                completed_steps,
                                            )

                                dry_res = await import_practice_problems(
                                    None,
                                    course_id=course_id,
                                    raw_text=sp.text,
                                    input_format="auto",
                                    skip_duplicates=skip_dup_opt,
                                    dry_run=True,
                                    check_coverage=False,
                                    use_llm_parser=use_llm_parser,
                                    auto_complete_solutions=True,
                                    source_priority=str(options.get("source_priority") or "exercise"),
                                    source_label=options.get("source_label"),
                                    filename=filename,
                                    on_progress=_on_chunk_progress,
                                    is_cancelled=_is_cancelled,
                                    raise_on_llm_unavailable=use_llm_parser,
                                    existing_dedupe_snapshot=existing_snapshot,
                                    skip_llm_dedupe=True,
                                    llm_concurrency=effective_concurrency,
                                    llm_semaphore=job_llm_sem,
                                    llm_client=shared_llm_client,
                                )
                                span_items = [
                                    dict(it)
                                    for it in dry_res.preview_items
                                    if not _is_noise_problem_item(it)
                                ]
                                tagged_span = _tag_problems_with_chapter_and_no(
                                    span_items,
                                    sp.text,
                                    [],
                                    default_chapter=sp.chapter_title,
                                )
                                for t_item in tagged_span:
                                    t_item["chapter_hint"] = t_item.get("chapter_hint") or sp.chapter_title
                                    t_item["sub_group"] = sp.sub_group
                                    t_item["_source_role"] = effective_role
                                    t_item["_source_id"] = str(src["source_id"])
                                    t_item["_paper_group_id"] = src_paper_group_id
                                    t_item["section_type"] = sp.section_type or normalize_section_type(
                                        t_item.get("question_type")
                                    ) or None
                                    if is_rule_fallback_mode or dry_res.parser_used == "rules_fallback":
                                        t_item["_parsed_by_rule_fallback"] = True
                                return (
                                    tagged_span,
                                    list(dry_res.warnings),
                                    int(getattr(dry_res, "skipped_duplicates", 0) or 0),
                                )

                            pending: set[asyncio.Task[tuple[list[dict[str, Any]], list[str], int]]] = set()
                            for s_idx, sp in wave_slice:
                                if not sp.text.strip():
                                    completed_ok[s_idx] = ([], [], 0)
                                    continue
                                task_item = asyncio.create_task(_parse_one_span(s_idx, sp))
                                task_to_idx[task_item] = s_idx
                                pending.add(task_item)

                            next_prefix_idx = wave_start
                            earliest_failed_idx: int | None = None

                            def _advance_prefix() -> None:
                                nonlocal next_prefix_idx, cur_span_index, cur_file_problem_count, stage2_skipped_duplicates
                                while next_prefix_idx <= wave_end and next_prefix_idx in completed_ok:
                                    tagged_span, span_warns, span_skipped = completed_ok.pop(next_prefix_idx)
                                    warnings.extend(span_warns)
                                    stage2_skipped_duplicates += span_skipped
                                    all_problems.extend(tagged_span)
                                    cur_file_problem_count += len(tagged_span)
                                    next_prefix_idx += 1
                                    cur_span_index = next_prefix_idx

                            _advance_prefix()

                            try:
                                while pending:
                                    done, pending = await asyncio.wait(
                                        pending,
                                        return_when=asyncio.FIRST_COMPLETED,
                                    )

                                    # 先全量扫描 done 集合检查取消（取消优先级严格高于 LLMUnavailableError）
                                    cancel_exc: BaseException | None = None
                                    if _is_cancelled():
                                        cancel_exc = ImportJobCancelledError("Cancelled")
                                    for t in done:
                                        if t.cancelled():
                                            if cancel_exc is None:
                                                cancel_exc = asyncio.CancelledError()
                                            continue
                                        t_exc = t.exception()
                                        if (
                                            cancel_exc is None
                                            and isinstance(t_exc, (ImportJobCancelledError, asyncio.CancelledError))
                                        ):
                                            cancel_exc = t_exc
                                    if cancel_exc is not None:
                                        raise cancel_exc

                                    for t in done:
                                        s_idx = task_to_idx[t]
                                        t_exc = t.exception()
                                        if t_exc is not None:
                                            if not isinstance(t_exc, Exception):
                                                raise t_exc
                                            wave_errors[s_idx] = t_exc
                                            if earliest_failed_idx is None or s_idx < earliest_failed_idx:
                                                earliest_failed_idx = s_idx
                                        else:
                                            completed_ok[s_idx] = t.result()

                                    # 即时后置止损：取消并收割所有 idx > earliest_failed_idx 的 pending 任务
                                    if earliest_failed_idx is not None and pending:
                                        to_cancel = [t for t in pending if task_to_idx[t] > earliest_failed_idx]
                                        if to_cancel:
                                            for t in to_cancel:
                                                pending.discard(t)
                                                if not t.done():
                                                    t.cancel()
                                            await asyncio.gather(*to_cancel, return_exceptions=True)

                                    _advance_prefix()

                                    if earliest_failed_idx is not None and next_prefix_idx == earliest_failed_idx:
                                        raise wave_errors[earliest_failed_idx]
                            finally:
                                if pending:
                                    for t in pending:
                                        if not t.done():
                                            t.cancel()
                                    await asyncio.gather(*pending, return_exceptions=True)
                                    pending.clear()

                            if earliest_failed_idx is not None:
                                _advance_prefix()
                                raise wave_errors[earliest_failed_idx]

                sources_summary.append(
                    {
                        "source_id": src["source_id"],
                        "filename": filename,
                        "role": effective_role,
                        "parser_engine": parser_engine,
                        "chapters_found": len(deduplicate_file_chapters(chapters_in_file)),
                        "problems_found": cur_file_problem_count,
                        "answers_found": cur_file_answer_count,
                    }
                )
                # 释放已处理完毕源文件的文本与图片引用，控制内存峰值
                p_src["raw_text"] = ""
                p_src["image_payload"] = None
                cur_file_index = src_idx + 1
                cur_answer_done = False
                cur_span_index = 0
                cur_file_chapters_done = False
                cur_file_problem_count = 0
                cur_file_answer_count = 0
                cur_file_effective_role = None
                cur_file_mixed_split_done = False
                cur_file_mixed_split_line = None
                completed_steps += 1

            if parallel_sources:
                await _progress(
                    f"正在并发解析 {len(parallel_sources)} 个文件（共享 {effective_concurrency} 并发池）",
                    completed_steps,
                )
                p_task_to_pos: dict[asyncio.Task[dict[str, Any]], int] = {}
                p_pending: set[asyncio.Task[dict[str, Any]]] = set()
                for pos, p_src_item in enumerate(parallel_sources):
                    t_file = asyncio.create_task(_parse_independent_file(p_src_item))
                    p_task_to_pos[t_file] = pos
                    p_pending.add(t_file)

                p_completed: dict[int, dict[str, Any]] = {}
                p_errors: dict[int, Exception] = {}
                p_next_pos = 0
                p_earliest_failed: int | None = None

                async def _commit_file_prefix() -> None:
                    nonlocal p_next_pos, cur_file_index, completed_steps, stage2_skipped_duplicates
                    while p_next_pos < len(parallel_sources) and p_next_pos in p_completed:
                        out = p_completed.pop(p_next_pos)
                        all_chapter_titles.extend(out["chapters"])
                        all_problems.extend(out["problems"])
                        all_answers.extend(out["answers"])
                        all_flashcards.extend(out["flashcards"])
                        warnings.extend(out["warnings"])
                        stage2_skipped_duplicates += int(out["skipped_duplicates"] or 0)
                        sources_summary.append(out["summary"])
                        cur_file_index = int(out["src_idx"]) + 1
                        completed_steps += 1
                        p_next_pos += 1
                        await _progress(
                            f"已完成并发解析：{out['summary']['filename']}（{p_next_pos}/{len(parallel_sources)} 文件）",
                            completed_steps,
                        )

                try:
                    while p_pending:
                        p_done, p_pending = await asyncio.wait(
                            p_pending,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        cancel_exc_f: BaseException | None = None
                        if _is_cancelled():
                            cancel_exc_f = ImportJobCancelledError("Cancelled")
                        for t in p_done:
                            if t.cancelled():
                                if cancel_exc_f is None:
                                    cancel_exc_f = asyncio.CancelledError()
                                continue
                            t_exc = t.exception()
                            if cancel_exc_f is None and isinstance(
                                t_exc, (ImportJobCancelledError, asyncio.CancelledError)
                            ):
                                cancel_exc_f = t_exc
                        if cancel_exc_f is not None:
                            raise cancel_exc_f

                        for t in p_done:
                            pos = p_task_to_pos[t]
                            t_exc = t.exception()
                            if t_exc is not None:
                                if not isinstance(t_exc, Exception):
                                    raise t_exc
                                p_errors[pos] = t_exc
                                if p_earliest_failed is None or pos < p_earliest_failed:
                                    p_earliest_failed = pos
                            else:
                                p_completed[pos] = t.result()

                        if p_earliest_failed is not None and p_pending:
                            to_cancel_f = [
                                t for t in p_pending if p_task_to_pos[t] > p_earliest_failed
                            ]
                            if to_cancel_f:
                                for t in to_cancel_f:
                                    p_pending.discard(t)
                                    if not t.done():
                                        t.cancel()
                                await asyncio.gather(*to_cancel_f, return_exceptions=True)

                        await _commit_file_prefix()

                        if p_earliest_failed is not None and p_next_pos == p_earliest_failed:
                            raise p_errors[p_earliest_failed]
                finally:
                    if p_pending:
                        for t in p_pending:
                            if not t.done():
                                t.cancel()
                        await asyncio.gather(*p_pending, return_exceptions=True)
                        p_pending.clear()

                if p_earliest_failed is not None:
                    await _commit_file_prefix()
                    raise p_errors[p_earliest_failed]

        if _is_cancelled():
            raise ImportJobCancelledError("Cancelled")

        # 倒数第二步：章节目录对齐 + 跨文件题↔答匹配与抽样校验
        current_stage = "chapter_structuring"
        await _progress("正在对齐章节目录与匹配答案", completed_steps)

        # 若结构化源（JSON / Markdown 表格等）自带有效 chapter_hint，保序汇总进 all_chapter_titles，
        # 打通 chapter_hint → chapter_plan → section_chapter_strategy="from_files" 建章闭环
        if extract_outline and all_problems:
            from services.import_center.chapter_alignment import is_question_type_group_heading

            for p_obj in all_problems:
                if not isinstance(p_obj, dict):
                    continue
                ch_h = str(p_obj.get("chapter_hint") or "").strip()
                if ch_h and not is_question_type_group_heading(ch_h):
                    all_chapter_titles.append(ch_h)

        dedup_chapters: list[str] = []
        seen_keys: set[str] = set()
        for t in all_chapter_titles:
            k = normalize_chapter_key(t)
            if k and k not in seen_keys:
                seen_keys.add(k)
                dedup_chapters.append(t)

        chapter_plan: dict[str, Any] | None = None
        if extract_outline and dedup_chapters:
            # 先在 DB 会话外部整理章节层级树（LLM 清洗或规则推导），避免等待 LLM 期间持有数据库连接
            if use_llm_parser:
                structured_chapters = await clean_and_structure_chapters_with_llm(
                    dedup_chapters,
                    raise_on_llm_unavailable=use_llm_parser,
                )
            else:
                structured_chapters = infer_chapter_hierarchy_by_rules(dedup_chapters)
            # 当本次导入开启了拆题且已抽取出题目/闪卡时，剔除 0 题空叶子章节（如文末空大题栏），保留含非空子章节的祖先节点
            if structured_chapters and extract_problems and (all_problems or all_flashcards):
                used_chapter_keys: set[str] = set()
                for item_obj in (*all_problems, *all_flashcards):
                    if isinstance(item_obj, dict):
                        hint = str(item_obj.get("chapter_hint") or "").strip()
                        if hint:
                            hk = normalize_chapter_key(hint)
                            if hk:
                                used_chapter_keys.add(hk)
                children_by_pt: dict[str, list[str]] = {}
                for ch_entry in structured_chapters:
                    pt = ch_entry.get("parent_title")
                    if pt:
                        children_by_pt.setdefault(str(pt), []).append(str(ch_entry.get("title") or ""))

                direct_used: set[str] = set()
                for ch_entry in structured_chapters:
                    t_title = str(ch_entry.get("title") or "")
                    keys = {normalize_chapter_key(t_title)}
                    for al in ch_entry.get("aliases") or []:
                        ak = normalize_chapter_key(str(al or ""))
                        if ak:
                            keys.add(ak)
                    if keys & used_chapter_keys:
                        direct_used.add(t_title)

                keep_titles: set[str] = set()

                def _has_used_subtree(title_str: str, seen: set[str]) -> bool:
                    if title_str in keep_titles:
                        return True
                    if title_str in seen:
                        return False
                    seen.add(title_str)
                    if title_str in direct_used:
                        keep_titles.add(title_str)
                        return True
                    for child_t in children_by_pt.get(title_str, ()):
                        if _has_used_subtree(child_t, seen):
                            keep_titles.add(title_str)
                            return True
                    return False

                for ch_entry in structured_chapters:
                    _has_used_subtree(str(ch_entry.get("title") or ""), set())

                structured_chapters = [
                    ch_entry
                    for ch_entry in structured_chapters
                    if str(ch_entry.get("title") or "") in keep_titles
                ]
            if structured_chapters:
                if course_id is not None:
                    async with session_factory() as read_db:
                        existing_nodes = list(
                            (
                                await read_db.execute(
                                    select(CourseContentTree).where(
                                        CourseContentTree.course_id == course_id,
                                        CourseContentTree.retired_at.is_(None),
                                    )
                                )
                            ).scalars().all()
                        )
                elif target_problem_set_id is not None:
                    from dataclasses import dataclass
                    from models.problem_set import ProblemSetSection

                    @dataclass
                    class _SectionAlignNode:
                        id: uuid.UUID
                        title: str
                        parent_id: uuid.UUID | None
                        level: int
                        order_index: int
                        created_at: Any
                        retired_at: Any = None
                        content_category: str = "textbook"

                    async with session_factory() as read_db:
                        sec_rows = list(
                            (
                                await read_db.execute(
                                    select(ProblemSetSection)
                                    .where(
                                        ProblemSetSection.problem_set_id == target_problem_set_id,
                                        ProblemSetSection.section_type == "chapter",
                                    )
                                    .order_by(
                                        ProblemSetSection.order_index.asc(),
                                        ProblemSetSection.created_at.asc(),
                                    )
                                )
                            ).scalars().all()
                        )
                    sec_by_id = {s.id: s for s in sec_rows}

                    def _sec_level(sec_obj: Any) -> int:
                        lvl = 0
                        cur_pid = sec_obj.parent_id
                        visited: set[uuid.UUID] = {sec_obj.id}
                        while cur_pid and cur_pid in sec_by_id and cur_pid not in visited and lvl < 2:
                            visited.add(cur_pid)
                            lvl += 1
                            cur_pid = sec_by_id[cur_pid].parent_id
                        return lvl

                    existing_nodes = [
                        _SectionAlignNode(
                            id=s.id,
                            title=s.title,
                            parent_id=s.parent_id,
                            level=_sec_level(s),
                            order_index=int(s.order_index or 0),
                            created_at=s.created_at,
                        )
                        for s in sec_rows
                    ]
                else:
                    existing_nodes = []
                chapter_plan = await align_chapters_with_llm_fallback(
                    structured_chapters,
                    existing_nodes,
                    reorder_by_file=reorder_by_file,
                    use_llm_parser=use_llm_parser,
                    raise_on_llm_unavailable=use_llm_parser,
                )

        current_stage = "semantic_matching"
        import_mode_stage3 = str(options.get("import_mode") or "bank")
        is_paper_import_stage3 = import_mode_stage3 in ("single_paper", "multi_paper")
        qa_match_report: dict[str, Any] | None = None
        qa_verification: dict[str, Any] | None = None
        has_external_answer_file = any(
            s.get("role") == "answers" and int(s.get("answers_found") or 0) > 0
            for s in sources_summary
        )
        if extract_answers and all_answers and all_problems:
            distinct_groups = list(
                dict.fromkeys(
                    str(p.get("_paper_group_id") or "single")
                    for p in all_problems
                    if isinstance(p, dict)
                )
            )
            if import_mode_stage3 == "multi_paper" and len(distinct_groups) >= 2:
                # R7 多卷隔离配对：按分卷组独立运行 qa_matcher，杜绝跨卷题号串配答案
                probs_by_gid: dict[str, list[dict[str, Any]]] = {g: [] for g in distinct_groups}
                for p in all_problems:
                    gid = str(p.get("_paper_group_id") or "single")
                    probs_by_gid.setdefault(gid, []).append(p)
                ans_by_gid: dict[str, list[AnswerEntry]] = {g: [] for g in distinct_groups}
                for a in all_answers:
                    gid = str(a.paper_group_id or "single")
                    ans_by_gid.setdefault(gid, []).append(a)

                merged_problems: list[dict[str, Any]] = []
                merged_pairs: list[dict[str, Any]] = []
                group_reports: dict[str, dict[str, Any]] = {}
                total_matched = 0
                total_unmatched_p = 0
                total_unmatched_a = 0
                for gid in distinct_groups:
                    g_probs = probs_by_gid.get(gid) or []
                    g_ans = ans_by_gid.get(gid) or []
                    base_offset = len(merged_problems)
                    if g_probs and g_ans:
                        g_probs, g_rep, g_pairs = match_questions_with_answers(
                            g_probs,
                            g_ans,
                            prefer_external_answers=has_external_answer_file,
                        )
                        if (
                            use_llm_parser
                            and g_rep.get("unmatched_problems", 0) > 0
                            and g_rep.get("unmatched_answers", 0) > 0
                        ):
                            await _progress(f"正在按分卷语义匹配剩余题答（{gid}）", completed_steps)
                            g_probs, g_rep, g_pairs = await match_remaining_with_llm(
                                g_probs,
                                g_ans,
                                g_rep,
                                g_pairs,
                                prefer_external_answers=has_external_answer_file,
                                is_cancelled=_is_cancelled,
                                raise_on_llm_unavailable=use_llm_parser,
                                max_concurrency=effective_concurrency,
                                semaphore=job_llm_sem,
                            )
                        group_reports[gid] = g_rep
                        total_matched += int(g_rep.get("matched_count", g_rep.get("matched", 0)) or 0)
                        total_unmatched_p += int(g_rep.get("unmatched_problems", 0) or 0)
                        total_unmatched_a += int(g_rep.get("unmatched_answers", 0) or 0)
                        for pair_dict in g_pairs:
                            if isinstance(pair_dict, dict):
                                remapped = dict(pair_dict)
                                if isinstance(remapped.get("problem_index"), int):
                                    remapped["problem_index"] = base_offset + remapped["problem_index"]
                                merged_pairs.append(remapped)
                    else:
                        total_unmatched_p += len(g_probs)
                        total_unmatched_a += len(g_ans)
                        group_reports[gid] = {
                            "total_problems": len(g_probs),
                            "total_answers": len(g_ans),
                            "matched_count": 0,
                            "unmatched_problems": len(g_probs),
                            "unmatched_answers": len(g_ans),
                        }
                    merged_problems.extend(g_probs)

                all_problems = merged_problems
                qa_match_report = {
                    "total_problems": len(all_problems),
                    "total_answers": len(all_answers),
                    "matched_count": total_matched,
                    "unmatched_problems": total_unmatched_p,
                    "unmatched_answers": total_unmatched_a,
                    "group_reports": group_reports,
                }
                qa_verification = await verify_qa_matches_sampled(merged_pairs, sample_size=8)
            else:
                all_problems, qa_match_report, matched_pairs = match_questions_with_answers(
                    all_problems,
                    all_answers,
                    prefer_external_answers=has_external_answer_file,
                )
                if (
                    use_llm_parser
                    and qa_match_report.get("unmatched_problems", 0) > 0
                    and qa_match_report.get("unmatched_answers", 0) > 0
                ):
                    await _progress("正在按章节语义匹配剩余题答", completed_steps)
                    all_problems, qa_match_report, matched_pairs = await match_remaining_with_llm(
                        all_problems,
                        all_answers,
                        qa_match_report,
                        matched_pairs,
                        prefer_external_answers=has_external_answer_file,
                        is_cancelled=_is_cancelled,
                        raise_on_llm_unavailable=use_llm_parser,
                        max_concurrency=effective_concurrency,
                        semaphore=job_llm_sem,
                    )
                qa_verification = await verify_qa_matches_sampled(matched_pairs, sample_size=8)

        if _is_cancelled():
            raise ImportJobCancelledError("Cancelled")

        # ── Stage 3.5：跨文件 + 对库预去重与互补字段合并 ──
        preview_duplicates_skipped = stage2_skipped_duplicates
        preview_dedupe_llm_done = False
        preview_dedupe_existing_fingerprint: str | None = None
        if is_paper_import_stage3 and all_problems:
            # R7 套卷模式：仅按 (分卷组, 组合指纹) 做组内去重，不丢弃库中已有同题（仅打标提示），保障套卷完整无缺
            from services.practice.annotation import build_problem_content_fingerprint
            from services.import_center.paper_builder import load_existing_fingerprint_map

            existing_fps: set[str] = set()
            if target_problem_set_id is not None:
                async with session_factory() as fp_db:
                    existing_fps = set(
                        (
                            await load_existing_fingerprint_map(
                                fp_db, problem_set_id=target_problem_set_id
                            )
                        ).keys()
                    )
            elif course_id is not None:
                from models.problem_set import CourseProblemSet

                async with session_factory() as fp_db:
                    def_ps_id = (
                        await fp_db.execute(
                            select(CourseProblemSet.problem_set_id).where(
                                CourseProblemSet.course_id == course_id,
                                CourseProblemSet.is_default.is_(True),
                            )
                        )
                    ).scalar_one_or_none()
                    if def_ps_id is not None:
                        existing_fps = set(
                            (
                                await load_existing_fingerprint_map(
                                    fp_db, problem_set_id=def_ps_id
                                )
                            ).keys()
                        )

            seen_group_fp: set[tuple[str, str]] = set()
            kept_paper_problems: list[dict[str, Any]] = []
            intra_dups = 0
            for p_item in all_problems:
                gid = str(p_item.get("_paper_group_id") or "single")
                fp = build_problem_content_fingerprint(
                    p_item.get("question"), p_item.get("options")
                )
                key = (gid, fp)
                if key in seen_group_fp:
                    intra_dups += 1
                    continue
                seen_group_fp.add(key)
                if fp in existing_fps:
                    p_item["already_in_bank"] = True
                kept_paper_problems.append(p_item)
            all_problems = kept_paper_problems
            preview_duplicates_skipped = stage2_skipped_duplicates + intra_dups
        elif bool(options.get("skip_duplicates", True)) and all_problems:
            await _progress("正在跨文件去重与合并题目", completed_steps)
            if target_problem_set_id is not None or course_id is not None:
                async with session_factory() as snap_db:
                    preview_snapshot = await load_existing_dedupe_snapshot(
                        snap_db, course_id, problem_set_id=target_problem_set_id
                    )
            else:
                preview_snapshot = empty_dedupe_snapshot()
            dedupe_res = await deduplicate_candidate_problems(
                all_problems,
                existing_snapshot=preview_snapshot,
                skip_llm_dedupe=not use_llm_parser,
                llm_concurrency=effective_concurrency,
                llm_semaphore=job_llm_sem,
                raise_on_fatal_llm=use_llm_parser,
            )
            all_problems = dedupe_res.items
            if dedupe_res.warnings:
                warnings.extend(dedupe_res.warnings)
            preview_duplicates_skipped = stage2_skipped_duplicates + dedupe_res.skipped_duplicates
            preview_dedupe_llm_done = dedupe_res.llm_adjudicated
            preview_dedupe_existing_fingerprint = preview_snapshot.content_fingerprint

            # 同步重映射 qa_verification.flagged_samples[].problem_index，防止诊断日志张冠李戴
            if isinstance(qa_verification, dict) and isinstance(qa_verification.get("flagged_samples"), list):
                remapped_samples: list[dict[str, Any]] = []
                seen_new_idxs: set[int] = set()
                for sample in qa_verification["flagged_samples"]:
                    if not isinstance(sample, dict):
                        continue
                    old_idx = sample.get("problem_index")
                    if isinstance(old_idx, int) and not isinstance(old_idx, bool):
                        new_idx = dedupe_res.old_to_new_index.get(old_idx)
                        if new_idx is None or new_idx in seen_new_idxs:
                            continue
                        seen_new_idxs.add(new_idx)
                        remapped_samples.append({**sample, "problem_index": new_idx})
                    else:
                        remapped_samples.append(dict(sample))
                qa_verification = {**qa_verification, "flagged_samples": remapped_samples}

            if _is_cancelled():
                raise ImportJobCancelledError("Cancelled")

        diagnostic_log = build_import_diagnostic_log(
            all_problems,
            all_answers,
            qa_verification,
        )
        deduped_warnings = _dedupe_warnings(warnings)[:50]

        completed_steps = total_steps
        problem_previews = [
            {
                "index": idx + 1,
                "question_no": p.get("question_no"),
                "chapter_hint": p.get("chapter_hint"),
                "question_type": p.get("question_type") or "short_answer",
                "question": str(p.get("question") or "")[:240],
                "correct_answer": (str(p.get("correct_answer"))[:120] if p.get("correct_answer") else None),
                "has_explanation": bool(str(p.get("explanation") or "").strip()),
                "qa_match_strategy": p.get("_qa_match_strategy"),
            }
            for idx, p in enumerate(all_problems[:50])
        ]

        chapter_hint_stats = _compute_chapter_hint_stats(all_problems)

        await _update_unified_job(
            session_factory,
            job_id,
            {
                "status": "ready_for_review",
                "phase": "分析完成，等待确认应用",
                "completed_steps": completed_steps,
                "total_steps": total_steps,
                "error": None,
                "pause_info": None,
                "checkpoint": None,
                "sources_summary": sources_summary,
                "chapter_plan": chapter_plan,
                "chapter_hint_stats": chapter_hint_stats,
                "qa_match_report": qa_match_report,
                "qa_verification": qa_verification,
                "diagnostic_log": diagnostic_log,
                "problem_count": len(all_problems),
                "preview_duplicates_skipped": preview_duplicates_skipped,
                "preview_dedupe_llm_done": preview_dedupe_llm_done,
                "preview_dedupe_existing_fingerprint": preview_dedupe_existing_fingerprint,
                "problem_previews": problem_previews,
                "candidate_problems": all_problems,
                "flashcard_count": len(all_flashcards),
                "candidate_flashcards": all_flashcards,
                "warnings": deduped_warnings,
            },
        )

        summary_parts: list[str] = []
        if chapter_plan:
            summary_parts.append(
                f"章节 {chapter_plan['matched_count']} 复用/{chapter_plan['new_count']} 新建"
            )
        if all_problems:
            summary_parts.append(f"题目 {len(all_problems)} 道")
        if preview_duplicates_skipped > 0:
            summary_parts.append(f"已去重 {preview_duplicates_skipped} 道")
        if qa_match_report and qa_match_report.get("matched_count"):
            summary_parts.append(f"题答匹配 {qa_match_report['matched_count']} 题")
        if all_flashcards:
            summary_parts.append(f"闪卡 {len(all_flashcards)} 张")
        summary_text = (
            f"分析完成（{'，'.join(summary_parts)}），请审核并确认应用"
            if summary_parts
            else "分析完成，未提取到可导入内容"
        )

        await finish_center_task(
            center_task_id,
            status="pending_approval",
            summary=summary_text,
            result_json={
                "unified_import_job_id": str(job_id),
                "problem_count": len(all_problems),
                "flashcard_count": len(all_flashcards),
                "qa_verification_status": qa_verification.get("status") if qa_verification else None,
            },
            action_url=review_action_url,
            action_label="审核并应用",
            session_factory=session_factory,
        )
    except (ImportJobCancelledError, asyncio.CancelledError):
        await _update_unified_job(
            session_factory,
            job_id,
            {"status": "cancelled", "phase": "已取消"},
        )
        await finish_center_task(
            center_task_id,
            status="cancelled",
            summary="已取消统一导入任务",
            notify=False,
            session_factory=session_factory,
        )
    except LLMUnavailableError as exc:
        snap = get_llm_failure_snapshot("fast") or get_llm_failure_snapshot() or {}
        category = str(snap.get("category") or "unknown")
        status_code = snap.get("status_code")
        detail = snap.get("detail") or exc.message
        pause_info = {
            "stage": current_stage,
            "category": category,
            "status_code": status_code,
            "message": exc.message,
            "detail": detail,
            "paused_at": datetime.now(timezone.utc).isoformat(),
            "saved_problems_count": len(all_problems),
            "saved_answers_count": len(all_answers),
        }
        checkpoint_payload = {
            "stage": current_stage,
            "heading_map": heading_map.to_dict() if heading_map is not None else None,
            "file_index": cur_file_index,
            "answer_done_for_current_file": cur_answer_done,
            "span_index": cur_span_index,
            "current_file_chapters_done": cur_file_chapters_done,
            "current_file_problem_count": cur_file_problem_count,
            "current_file_answer_count": cur_file_answer_count,
            "current_file_effective_role": cur_file_effective_role,
            "current_file_mixed_split_done": cur_file_mixed_split_done,
            "current_file_mixed_split_line": cur_file_mixed_split_line,
            "all_chapter_titles": all_chapter_titles,
            "all_problems": all_problems,
            "all_answers": [a.to_dict() for a in all_answers],
            "all_flashcards": all_flashcards,
            "sources_summary": sources_summary,
            "warnings": _dedupe_warnings(warnings),
            "stage2_skipped_duplicates": stage2_skipped_duplicates,
            "completed_steps": completed_steps,
        }
        await _update_unified_job(
            session_factory,
            job_id,
            {
                "status": "paused",
                "phase": "LLM 调用中断，等待处理",
                "completed_steps": completed_steps,
                "total_steps": total_steps,
                "error": None,
                "pause_info": pause_info,
                "checkpoint": checkpoint_payload,
                "sources_summary": sources_summary,
                "problem_count": len(all_problems),
                "warnings": _dedupe_warnings(warnings)[:50],
            },
        )
        await finish_center_task(
            center_task_id,
            status="pending_approval",
            summary=f"导入已暂停（{category}）：已保留 {len(all_problems)} 道题断点，请处理后继续或降级规则解析",
            result_json={
                "unified_import_job_id": str(job_id),
                "paused": True,
                "category": category,
                "saved_problems_count": len(all_problems),
            },
            action_url=review_action_url,
            action_label="处理并继续",
            session_factory=session_factory,
        )
    except AppError as exc:
        await _update_unified_job(
            session_factory,
            job_id,
            {"status": "failed", "error": exc.message},
        )
        await finish_center_task(
            center_task_id,
            status="failed",
            summary=f"统一导入分析失败：{exc.message}",
            error_message=exc.message,
            action_url=review_action_url,
            session_factory=session_factory,
        )
    except Exception as exc:
        logger.exception("Unified import job %s failed", job_id)
        err_msg = f"Unified import analysis failed ({type(exc).__name__})."
        await _update_unified_job(
            session_factory,
            job_id,
            {"status": "failed", "error": err_msg},
        )
        await finish_center_task(
            center_task_id,
            status="failed",
            summary=f"统一导入分析失败：{err_msg}",
            error_message=err_msg,
            action_url=review_action_url,
            session_factory=session_factory,
        )
    finally:
        _ACTIVE_UNIFIED_TASKS.pop(job_id, None)
        _CANCELLED_UNIFIED_IDS.discard(job_id)


async def create_unified_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
    target_problem_set_id: uuid.UUID | None = None,
    sources: list[dict[str, Any]],
    inline_texts: list[dict[str, Any]] | None = None,
    options: dict[str, Any],
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    user: Any | None = None,
) -> dict[str, Any]:
    """前置同步预检多文件/纯文本归属、格式、体积与 PDF 页码，随后启动后台分析任务（支持课程与无课程工坊模式）。"""
    inline_list = list(inline_texts or [])
    total_inputs = len(sources) + len(inline_list)
    if total_inputs < 1 or total_inputs > 20:
        raise ValidationError("Unified import requires between 1 and 20 source inputs.")

    if course_id is not None:
        await get_course_or_404(db, course_id, user_id=user_id)
    if target_problem_set_id is not None:
        from models.user import User as UserModel
        from services.problem_sets.access import get_problem_set_for_edit_or_404

        user_obj = user or (
            await db.execute(select(UserModel).where(UserModel.id == user_id))
        ).scalar_one_or_none()
        if user_obj is None:
            raise NotFoundError("User", user_id)
        await get_problem_set_for_edit_or_404(db, target_problem_set_id, user_obj)

    await _cleanup_stale_unified_jobs(db, user_id=user_id)

    combined_sources: list[dict[str, Any]] = list(sources)
    for item in inline_list:
        txt_title = str(item.get("title") or "粘贴文本").strip()[:180]
        txt_body = str(item.get("content") or "")
        if not txt_body.strip():
            raise ValidationError(f"Inline text '{txt_title}' cannot be empty.")
        src_asset = await create_inline_text_source(
            db,
            user_id=user_id,
            course_id=course_id,
            title=txt_title,
            content=txt_body,
        )
        combined_sources.append(
            {
                "source_id": str(src_asset.id),
                "role": item.get("role") or "mixed",
                "paper_group_id": item.get("paper_group_id"),
            }
        )

    resolved_sources: list[dict[str, Any]] = []
    for spec in combined_sources:
        source_id = uuid.UUID(str(spec["source_id"]))
        src_row, file_path = await get_owned_uploaded_source_or_404(
            db,
            user_id=user_id,
            course_id=course_id,
            source_id=source_id,
        )
        meta = src_row.content if isinstance(src_row.content, dict) else {}
        filename = str(meta.get("filename") or src_row.title or file_path.name)
        ext = str(meta.get("ext") or file_path.suffix).lower()

        if ext != ".pdf":
            if ext not in SUPPORTED_IMPORT_EXTENSIONS:
                raise ValidationError(
                    f"Unsupported file format '{ext}' for unified import ({filename})."
                )
            file_size = file_path.stat().st_size
            if file_size > MAX_IMPORT_FILE_BYTES:
                limit_mb = max(1, MAX_IMPORT_FILE_BYTES // (1024 * 1024))
                raise ValidationError(
                    f"Non-PDF file '{filename}' exceeds safety limit ({limit_mb}MB)."
                )
            resolved_sources.append(
                {
                    "source_id": str(source_id),
                    "filename": filename,
                    "ext": ext,
                    "disk_path": str(file_path),
                    "role": spec.get("role") or "auto",
                    "paper_group_id": spec.get("paper_group_id"),
                    "page_start": None,
                    "page_end": None,
                    "max_pages": 30,
                    "use_vision_ocr": False,
                }
            )
            continue

        # PDF 预检
        pdf_info = meta.get("pdf_info") if isinstance(meta.get("pdf_info"), dict) else None
        if pdf_info is None:
            pdf_info = await asyncio.to_thread(inspect_pdf_file, file_path)
        total_pages = int(pdf_info.get("page_count") or 0)
        if total_pages <= 0:
            raise ValidationError(f"PDF file '{filename}' contains no pages.")
        use_vision = bool(spec.get("use_vision_ocr") or pdf_info.get("is_scanned"))
        req_max = spec.get("max_pages")
        eff_max = max(1, int(req_max)) if req_max is not None else None
        p_start = 1 if spec.get("page_start") is None else int(spec["page_start"])
        p_end = total_pages if spec.get("page_end") is None else int(spec["page_end"])
        if p_start < 1 or p_end < p_start or p_end > total_pages:
            raise ValidationError(
                f"Invalid PDF page range for '{filename}': {p_start}-{p_end} (total {total_pages} pages)."
            )
        if eff_max is not None and (p_end - p_start + 1) > eff_max:
            raise ValidationError(
                f"Selected page range for '{filename}' exceeds per-batch limit ({eff_max} pages)."
            )

        resolved_sources.append(
            {
                "source_id": str(source_id),
                "filename": filename,
                "ext": ext,
                "disk_path": str(file_path),
                "role": spec.get("role") or "auto",
                "paper_group_id": spec.get("paper_group_id"),
                "page_start": p_start,
                "page_end": p_end,
                "total_pages": total_pages,
                "max_pages": eff_max,
                "use_vision_ocr": use_vision,
            }
        )

    normalized_options = dict(options or {})
    if course_id is None:
        normalized_options["extract_flashcards"] = False
    normalized_options["llm_concurrency"] = resolve_import_llm_concurrency(
        normalized_options.get("llm_concurrency")
    )

    job_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    title_names = ", ".join(s["filename"] for s in resolved_sources[:2])
    if len(resolved_sources) > 2:
        title_names += f" 等 {len(resolved_sources)} 个文件"
    initial_action_url = _build_import_action_url(
        job_id, course_id=course_id, target_problem_set_id=target_problem_set_id
    )

    center_task = await create_center_task(
        db,
        user_id=user_id,
        course_id=course_id,
        task_type="unified_import",
        title=f"统一导入分析：{title_names}",
        summary="正在后台解析多文件、目录与答案...",
        metadata_json={
            "unified_import_job_id": str(job_id),
            "target_problem_set_id": str(target_problem_set_id) if target_problem_set_id else None,
            "source_count": len(resolved_sources),
            "action_url": initial_action_url,
        },
    )

    asset = GeneratedAsset(
        id=job_id,
        user_id=user_id,
        course_id=course_id,
        asset_type=UNIFIED_IMPORT_ASSET_TYPE,
        title=f"unified_import:{title_names}"[:200],
        content={
            "status": "running",
            "phase": "准备分析...",
            "completed_steps": 0,
            "total_steps": len(resolved_sources) + 2,
            "center_task_id": str(center_task.id),
            "target_problem_set_id": str(target_problem_set_id) if target_problem_set_id else None,
            "options": normalized_options,
            "resolved_sources": resolved_sources,
            "sources_summary": [],
            "chapter_plan": None,
            "qa_match_report": None,
            "qa_verification": None,
            "diagnostic_log": None,
            "pause_info": None,
            "checkpoint": None,
            "problem_count": 0,
            "preview_duplicates_skipped": 0,
            "problem_previews": [],
            "candidate_problems": [],
            "flashcard_count": 0,
            "candidate_flashcards": [],
            "warnings": [],
            "apply_result": None,
            "error": None,
        },
        created_at=now,
        updated_at=now,
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)

    from services.agent.background_runtime import track_background_task

    factory = resolve_task_session_factory(db, session_factory)
    task = track_background_task(
        asyncio.create_task(
            _run_unified_import_job(
                job_id,
                session_factory=factory,
                course_id=course_id,
                center_task_id=center_task.id,
                resolved_sources=resolved_sources,
                options=normalized_options,
                user_id=user_id,
                target_problem_set_id=target_problem_set_id,
            )
        )
    )
    _ACTIVE_UNIFIED_TASKS[job_id] = task
    return _serialize_unified_job(asset)


async def get_unified_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
) -> dict[str, Any]:
    row = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == job_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(resource="unified_import_job", resource_id=str(job_id))

    c = row.content if isinstance(row.content, dict) else {}
    if c.get("status") == "running" and job_id not in _ACTIVE_UNIFIED_TASKS:
        now = datetime.now(timezone.utc)
        ref_time = as_utc(row.updated_at or row.created_at or now)
        if (now - ref_time).total_seconds() >= ORPHAN_TIMEOUT_SECONDS:
            row.content = {
                **c,
                "status": "failed",
                "error": "Unified import analysis was interrupted by a server restart. Please retry.",
            }
            row.updated_at = now
            await db.commit()
            await db.refresh(row)

    return _serialize_unified_job(row)


async def _ensure_sections_from_chapter_plan(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    organization_mode: str,
    chapter_plan: dict[str, Any] | None,
) -> tuple[dict[str, uuid.UUID], int]:
    """将 chapter_plan 转为 ProblemSetSection 并返回 (章节标题/规范键/别名 -> section_id, 新建数量)。

    支持复用 ``action == 'match'`` 的已有 ``matched_node_id``、按 ``parent_id`` / ``parent_title`` 建立层级，
    并将全部 ``aliases`` 映射至同一 ``section_id``，避免重复建章或别名题落入未归章。
    """
    from sqlalchemy import func
    from models.problem_set import ProblemSetSection

    if not isinstance(chapter_plan, dict) or not isinstance(chapter_plan.get("items"), list):
        return {}, 0

    sec_type = "paper" if organization_mode == "past_papers" else "chapter"
    existing_secs = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(
                    ProblemSetSection.problem_set_id == problem_set_id,
                    ProblemSetSection.section_type == sec_type,
                )
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    by_id: dict[uuid.UUID, ProblemSetSection] = {sec.id: sec for sec in existing_secs}
    by_parent_norm: dict[tuple[uuid.UUID | None, str], ProblemSetSection] = {}
    by_norm_title: dict[str, ProblemSetSection] = {}
    for sec in existing_secs:
        nk = normalize_chapter_key(sec.title)
        if nk:
            by_parent_norm.setdefault((sec.parent_id, nk), sec)
            by_norm_title.setdefault(nk, sec)

    max_order = (
        await db.execute(
            select(func.max(ProblemSetSection.order_index)).where(
                ProblemSetSection.problem_set_id == problem_set_id
            )
        )
    ).scalar()
    next_order = int(max_order) + 1 if max_order is not None else 0

    title_to_sec_id: dict[str, uuid.UUID] = {}
    created = 0

    def _register_aliases(sec_id: uuid.UUID, raw_title: str, norm_key: str, aliases: Any) -> None:
        if raw_title:
            title_to_sec_id[raw_title] = sec_id
        if norm_key:
            title_to_sec_id[norm_key] = sec_id
        if isinstance(aliases, list):
            for raw_alias in aliases:
                alias_s = str(raw_alias or "").strip()
                if not alias_s:
                    continue
                title_to_sec_id.setdefault(alias_s, sec_id)
                alias_nk = normalize_chapter_key(alias_s)
                if alias_nk:
                    title_to_sec_id.setdefault(alias_nk, sec_id)

    for item in chapter_plan.get("items") or []:
        if not isinstance(item, dict):
            continue
        raw_title = str(item.get("file_title") or item.get("title") or "").strip()
        if not raw_title:
            continue
        norm_key = str(item.get("normalized_key") or normalize_chapter_key(raw_title))
        aliases = item.get("aliases")
        action = str(item.get("action") or "create")

        matched_id = _parse_optional_uuid(item.get("matched_node_id"))
        if action == "match" and matched_id is not None and matched_id in by_id:
            matched = by_id[matched_id]
            _register_aliases(matched.id, raw_title, norm_key, aliases)
            continue

        resolved_parent_id: uuid.UUID | None = None
        raw_parent_id = _parse_optional_uuid(item.get("parent_id"))
        parent_title = str(item.get("parent_title") or "").strip()
        if raw_parent_id is not None and raw_parent_id in by_id:
            resolved_parent_id = raw_parent_id
        elif parent_title:
            resolved_parent_id = (
                title_to_sec_id.get(parent_title)
                or title_to_sec_id.get(normalize_chapter_key(parent_title))
                or (
                    by_norm_title[normalize_chapter_key(parent_title)].id
                    if normalize_chapter_key(parent_title) in by_norm_title
                    else None
                )
            )

        matched = by_parent_norm.get((resolved_parent_id, norm_key)) if norm_key else None
        if matched is None and resolved_parent_id is None and norm_key:
            matched = by_norm_title.get(norm_key)

        if matched is None:
            matched = ProblemSetSection(
                id=uuid.uuid4(),
                problem_set_id=problem_set_id,
                parent_id=resolved_parent_id,
                section_type=sec_type,
                title=raw_title[:200],
                description=None,
                order_index=next_order,
                paper_config=None,
            )
            db.add(matched)
            by_id[matched.id] = matched
            if norm_key:
                by_parent_norm[(resolved_parent_id, norm_key)] = matched
                by_norm_title.setdefault(norm_key, matched)
            next_order += 1
            created += 1

        _register_aliases(matched.id, raw_title, norm_key, aliases)

    if created:
        await db.flush()
    return title_to_sec_id, created


async def apply_unified_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    apply_chapters: bool = True,
    create_new_chapters: bool = True,
    reorder_by_file: bool | None = None,
    apply_problems: bool = True,
    apply_flashcards: bool = True,
    skip_duplicates: bool | None = None,
    auto_complete_solutions: bool | None = None,
    source_priority: str | None = None,
    source_label: str | None = None,
    target_mode: Literal["course_default", "new_set", "existing_set"] = "course_default",
    target_problem_set_id: uuid.UUID | None = None,
    target_section_id: uuid.UUID | None = None,
    target_content_node_id: uuid.UUID | None = None,
    new_set_title: str | None = None,
    new_set_description: str | None = None,
    new_set_organization_mode: Literal["flat", "workbook", "past_papers"] = "flat",
    new_set_visibility: Literal["private", "internal_public", "guest_public"] = "private",
    create_sections_from_chapters: bool = False,
    section_chapter_strategy: Literal["from_files", "ai_reorganize", "none"] | None = None,
    mount_to_course: bool = True,
    import_mode: Literal["bank", "single_paper", "multi_paper"] | None = None,
    paper_groups: list[dict[str, Any]] | None = None,
    single_paper_config: dict[str, Any] | None = None,
    user: Any | None = None,
) -> dict[str, Any]:
    """分段短事务确认应用统一导入方案（支持课程默认题集、新建独立题集与追加到已有可编辑题集）。"""
    from libs.exceptions import PermissionDeniedError
    from models.problem_set import ProblemSet, ProblemSetSection
    from models.user import User as UserModel
    from services.auth.guest import is_guest_user
    from services.practice.importer import empty_dedupe_snapshot
    from services.problem_sets.access import (
        VALID_ORGANIZATION_MODES,
        get_problem_set_for_edit_or_404,
        validate_visibility_change,
    )
    from services.problem_sets.mounting import mount_problem_set_to_course
    from services.problem_sets.service import create_problem_set

    lock = _get_apply_lock(job_id)
    async with lock:
        # ── 短事务 0：校验归属并原子抢占 applying 状态 ──
        row = (
            await db.execute(
                select(GeneratedAsset).where(
                    GeneratedAsset.id == job_id,
                    GeneratedAsset.user_id == user_id,
                    GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError(resource="unified_import_job", resource_id=str(job_id))

        content = dict(row.content or {})
        status = str(content.get("status") or "")
        if status == "applied":
            raise ConflictError("Unified import job has already been applied.")
        if status == "applying":
            raise ConflictError("Unified import job is currently being applied.")
        if status != "ready_for_review":
            raise ConflictError(f"Unified import job cannot be applied from status '{status}'.")

        course_id = row.course_id
        if target_mode == "course_default" and course_id is None:
            raise ValidationError(
                "Standalone workshop import requires target_mode='new_set' or 'existing_set'."
            )
        if course_id is not None:
            await get_course_or_404(db, course_id, user_id=user_id)
            if target_content_node_id is not None:
                node_ok = (
                    await db.execute(
                        select(CourseContentTree.id).where(
                            CourseContentTree.id == target_content_node_id,
                            CourseContentTree.course_id == course_id,
                            CourseContentTree.retired_at.is_(None),
                        )
                    )
                ).scalar_one_or_none()
                if node_ok is None:
                    raise ValidationError("target_content_node_id does not belong to the course.")

        user_obj = user or (
            await db.execute(select(UserModel).where(UserModel.id == user_id))
        ).scalar_one_or_none()
        if user_obj is None:
            raise NotFoundError("User", user_id)

        eff_target_ps_id = target_problem_set_id or _parse_optional_uuid(
            content.get("target_problem_set_id")
        )
        existing_target_ps = None
        if target_mode == "existing_set":
            if eff_target_ps_id is None:
                raise ValidationError("target_problem_set_id is required when target_mode='existing_set'.")
            existing_target_ps = await get_problem_set_for_edit_or_404(db, eff_target_ps_id, user_obj)
            if target_section_id is not None:
                sec_ok = (
                    await db.execute(
                        select(ProblemSetSection.id).where(
                            ProblemSetSection.id == target_section_id,
                            ProblemSetSection.problem_set_id == existing_target_ps.id,
                        )
                    )
                ).scalar_one_or_none()
                if sec_ok is None:
                    raise ValidationError("target_section_id does not belong to the target problem set.")
        elif target_mode == "new_set":
            # 在首次 commit 落盘前完成新题集权限与参数预校验，杜绝写章节后才抛 403/422 留下半落库状态
            if is_guest_user(user_obj):
                raise PermissionDeniedError("Guest users cannot create problem sets.")
            if new_set_organization_mode not in VALID_ORGANIZATION_MODES:
                raise ValidationError(f"Unsupported organization_mode: {new_set_organization_mode}")
            temp_ps = ProblemSet(owner_id=user_obj.id, visibility="private", is_featured=False)
            validate_visibility_change(
                temp_ps,
                user_obj,
                new_visibility=new_set_visibility,
                new_featured=False,
            )

        # 读取已有 apply_checkpoint（用于失败重试幂等续跑），校验不与先前已落库的目标模式冲突
        apply_checkpoint: dict[str, Any] = (
            dict(content.get("apply_checkpoint"))
            if isinstance(content.get("apply_checkpoint"), dict)
            else {}
        )
        prev_target_mode = apply_checkpoint.get("target_mode")
        if prev_target_mode and prev_target_mode != target_mode:
            raise ConflictError(
                f"Cannot change target_mode from '{prev_target_mode}' to '{target_mode}' after partial apply."
            )
        prev_existing_ps_id = apply_checkpoint.get("existing_target_ps_id")
        if (
            target_mode == "existing_set"
            and prev_existing_ps_id
            and existing_target_ps is not None
            and str(existing_target_ps.id) != str(prev_existing_ps_id)
        ):
            raise ConflictError(
                "Cannot change target_problem_set_id after partial apply."
            )

        orig_opts = content.get("options") if isinstance(content.get("options"), dict) else {}
        eff_reorder = (
            bool(orig_opts.get("reorder_by_file", False))
            if reorder_by_file is None
            else bool(reorder_by_file)
        )
        eff_skip_dup = (
            bool(orig_opts.get("skip_duplicates", True))
            if skip_duplicates is None
            else bool(skip_duplicates)
        )
        eff_auto_sol = (
            bool(orig_opts.get("auto_complete_solutions", False))
            if auto_complete_solutions is None
            else bool(auto_complete_solutions)
        )
        eff_priority = source_priority or str(orig_opts.get("source_priority") or "exercise")
        eff_label = source_label if source_label is not None else orig_opts.get("source_label")
        chapter_plan = content.get("chapter_plan")
        candidate_problems = list(content.get("candidate_problems") or [])
        candidate_flashcards = list(content.get("candidate_flashcards") or [])
        resolved_sources = list(content.get("resolved_sources") or [])
        center_task_id = _parse_optional_uuid(content.get("center_task_id"))
        analyzed_target_ps_id = _parse_optional_uuid(content.get("target_problem_set_id"))

        row.content = {**content, "status": "applying", "error": None}
        row.updated_at = datetime.now(timezone.utc)
        await db.commit()

        async def _persist_apply_checkpoint(updates: dict[str, Any]) -> None:
            apply_checkpoint.update(updates)
            row_cp = (
                await db.execute(
                    select(GeneratedAsset).where(
                        GeneratedAsset.id == job_id,
                        GeneratedAsset.user_id == user_id,
                        GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                    )
                )
            ).scalar_one_or_none()
            if row_cp is not None:
                row_cp.content = {
                    **(row_cp.content or {}),
                    "apply_checkpoint": dict(apply_checkpoint),
                }
                row_cp.updated_at = datetime.now(timezone.utc)

        try:
            # ── 短事务 1：章节对齐/新建（仅在有课程且用户显式勾选 apply_chapters 时写入 CourseContentTree）──
            if apply_checkpoint.get("chapters_applied") and isinstance(
                apply_checkpoint.get("chapter_outcome"), dict
            ):
                chapter_outcome = dict(apply_checkpoint["chapter_outcome"])
            else:
                chapter_outcome = {
                    "title_to_node_id": {},
                    "created_count": 0,
                    "matched_count": 0,
                    "reordered": False,
                }
                if (
                    course_id is not None
                    and apply_chapters
                    and isinstance(chapter_plan, dict)
                    and chapter_plan.get("items")
                ):
                    chapter_outcome = await apply_chapter_alignment_plan(
                        db,
                        course_id=course_id,
                        plan=chapter_plan,
                        reorder_by_file=eff_reorder,
                        create_new_chapters=create_new_chapters,
                    )
                    await _persist_apply_checkpoint(
                        {
                            "chapters_applied": True,
                            "chapter_outcome": chapter_outcome,
                        }
                    )
                    await db.commit()

            title_to_node_id: dict[str, str] = dict(chapter_outcome.get("title_to_node_id") or {})

            # ── 短事务 1.5：解析或新建目标题目集、可选创建 ProblemSetSection 并挂载到课程 ──
            resolved_ps_id: uuid.UUID | None = None
            resolved_ps_title: str | None = None
            sections_created = int(apply_checkpoint.get("sections_created") or 0)
            section_id_by_chapter_title: dict[str, uuid.UUID] = {}
            raw_sec_map = apply_checkpoint.get("section_id_by_chapter_title")
            if isinstance(raw_sec_map, dict):
                for k, v in raw_sec_map.items():
                    parsed_sid = _parse_optional_uuid(v)
                    if parsed_sid is not None:
                        section_id_by_chapter_title[str(k)] = parsed_sid
            mounted_to_course = bool(apply_checkpoint.get("mounted_to_course", False))

            eff_import_mode = str(import_mode or orig_opts.get("import_mode") or "bank")
            if target_mode != "course_default" and eff_import_mode == "bank":
                if section_chapter_strategy is not None:
                    eff_section_strategy = section_chapter_strategy
                else:
                    eff_section_strategy = "from_files" if create_sections_from_chapters else "none"
            else:
                eff_section_strategy = "none"

            if target_mode == "new_set":
                existing_cp_ps_id = _parse_optional_uuid(apply_checkpoint.get("created_problem_set_id"))
                reused_ps = None
                if existing_cp_ps_id is not None:
                    reused_ps = (
                        await db.execute(
                            select(ProblemSet).where(
                                ProblemSet.id == existing_cp_ps_id,
                                ProblemSet.owner_id == user_obj.id,
                                ProblemSet.is_archived.is_(False),
                            )
                        )
                    ).scalar_one_or_none()
                if reused_ps is not None:
                    resolved_ps_id = reused_ps.id
                    resolved_ps_title = reused_ps.title
                    ps_mutated = False
                    if eff_section_strategy == "from_files" and not apply_checkpoint.get("sections_applied"):
                        section_id_by_chapter_title, sections_created = (
                            await _ensure_sections_from_chapter_plan(
                                db,
                                problem_set_id=resolved_ps_id,
                                organization_mode=reused_ps.organization_mode,
                                chapter_plan=chapter_plan,
                            )
                        )
                        ps_mutated = True
                    if course_id is not None and mount_to_course and not mounted_to_course:
                        await mount_problem_set_to_course(
                            db,
                            course_id=course_id,
                            problem_set_id=resolved_ps_id,
                            user=user_obj,
                        )
                        mounted_to_course = True
                        ps_mutated = True
                    if ps_mutated:
                        await _persist_apply_checkpoint(
                            {
                                "target_mode": target_mode,
                                "created_problem_set_id": str(resolved_ps_id),
                                "created_problem_set_title": resolved_ps_title,
                                "sections_applied": eff_section_strategy == "from_files" or bool(apply_checkpoint.get("sections_applied")),
                                "sections_created": sections_created,
                                "section_id_by_chapter_title": {
                                    k: str(v) for k, v in section_id_by_chapter_title.items()
                                },
                                "mounted_to_course": mounted_to_course,
                            }
                        )
                        await db.commit()
                else:
                    fallback_name = "导入题目集"
                    if resolved_sources and isinstance(resolved_sources[0], dict):
                        raw_fn = str(resolved_sources[0].get("filename") or "").strip()
                        if raw_fn:
                            fallback_name = Path(raw_fn).stem or raw_fn
                    final_title = (new_set_title or "").strip() or fallback_name
                    created_ps_detail = await create_problem_set(
                        db,
                        user=user_obj,
                        title=final_title[:200],
                        description=new_set_description,
                        organization_mode=new_set_organization_mode,
                        visibility=new_set_visibility,
                        tags=[],
                    )
                    resolved_ps_id = uuid.UUID(str(created_ps_detail["id"]))
                    resolved_ps_title = str(created_ps_detail["title"])
                    if eff_section_strategy == "from_files":
                        section_id_by_chapter_title, sections_created = (
                            await _ensure_sections_from_chapter_plan(
                                db,
                                problem_set_id=resolved_ps_id,
                                organization_mode=new_set_organization_mode,
                                chapter_plan=chapter_plan,
                            )
                        )
                    if course_id is not None and mount_to_course:
                        await mount_problem_set_to_course(
                            db,
                            course_id=course_id,
                            problem_set_id=resolved_ps_id,
                            user=user_obj,
                        )
                        mounted_to_course = True
                    await _persist_apply_checkpoint(
                        {
                            "target_mode": target_mode,
                            "created_problem_set_id": str(resolved_ps_id),
                            "created_problem_set_title": resolved_ps_title,
                            "sections_applied": eff_section_strategy == "from_files",
                            "sections_created": sections_created,
                            "section_id_by_chapter_title": {
                                k: str(v) for k, v in section_id_by_chapter_title.items()
                            },
                            "mounted_to_course": mounted_to_course,
                        }
                    )
                    await db.commit()
            elif target_mode == "existing_set" and existing_target_ps is not None:
                resolved_ps_id = existing_target_ps.id
                resolved_ps_title = existing_target_ps.title
                ps_mutated = False
                if eff_section_strategy == "from_files" and not apply_checkpoint.get("sections_applied"):
                    section_id_by_chapter_title, sections_created = (
                        await _ensure_sections_from_chapter_plan(
                            db,
                            problem_set_id=resolved_ps_id,
                            organization_mode=existing_target_ps.organization_mode,
                            chapter_plan=chapter_plan,
                        )
                    )
                    ps_mutated = True
                if course_id is not None and mount_to_course and not mounted_to_course:
                    await mount_problem_set_to_course(
                        db,
                        course_id=course_id,
                        problem_set_id=resolved_ps_id,
                        user=user_obj,
                    )
                    mounted_to_course = True
                    ps_mutated = True
                if ps_mutated:
                    await _persist_apply_checkpoint(
                        {
                            "target_mode": target_mode,
                            "existing_target_ps_id": str(resolved_ps_id),
                            "sections_applied": eff_section_strategy == "from_files" or bool(apply_checkpoint.get("sections_applied")),
                            "sections_created": sections_created,
                            "section_id_by_chapter_title": {
                                k: str(v) for k, v in section_id_by_chapter_title.items()
                            },
                            "mounted_to_course": mounted_to_course,
                        }
                    )
                    await db.commit()

            # ── 阶段 2：无外层写锁执行题库入库（importer 内部自带无锁 LLM + 短写事务）──
            problems_created = int(apply_checkpoint.get("problems_created") or 0)
            problems_skipped = int(apply_checkpoint.get("problems_skipped") or 0)
            created_paper_sections: list[dict[str, Any]] = list(
                apply_checkpoint.get("created_paper_sections") or []
            )
            created_course_papers: list[dict[str, Any]] = list(
                apply_checkpoint.get("created_course_papers") or []
            )
            ai_chapter_reconcile: dict[str, Any] | None = (
                dict(apply_checkpoint["ai_chapter_reconcile"])
                if isinstance(apply_checkpoint.get("ai_chapter_reconcile"), dict)
                else None
            )
            apply_warnings: list[str] = list(apply_checkpoint.get("apply_warnings") or [])
            eff_paper_groups = (
                paper_groups
                if paper_groups is not None
                else (
                    orig_opts.get("paper_groups")
                    if isinstance(orig_opts.get("paper_groups"), list)
                    else []
                )
            )
            fallback_node_id = str(target_content_node_id) if target_content_node_id else None

            if apply_problems and candidate_problems and not apply_checkpoint.get("problems_applied"):
                is_course_default_mode = target_mode == "course_default"
                if eff_import_mode in ("single_paper", "multi_paper"):
                    from models.problem_set import ProblemSet
                    from services.import_center.paper_builder import (
                        load_existing_fingerprint_map,
                        materialize_imported_papers,
                        partition_candidates_for_paper_import,
                        resolve_paper_group_specs,
                    )
                    from services.problem_sets.access import ensure_course_default_problem_set

                    if is_course_default_mode and course_id is not None:
                        course_obj = await get_course_or_404(db, course_id, user_id=user_id)
                        target_ps_obj = await ensure_course_default_problem_set(db, course_obj)
                    else:
                        target_ps_obj = (
                            await db.execute(
                                select(ProblemSet).where(ProblemSet.id == resolved_ps_id)
                            )
                        ).scalar_one()

                    existing_fp_to_id = await load_existing_fingerprint_map(
                        db, problem_set_id=target_ps_obj.id
                    )
                    unique_new_items, unique_new_fps, group_ordered_fps = (
                        partition_candidates_for_paper_import(
                            candidate_problems,
                            existing_fp_to_id=existing_fp_to_id,
                        )
                    )
                    fp_to_pid: dict[str, uuid.UUID] = dict(existing_fp_to_id)

                    if unique_new_items:
                        prepared_new_items: list[dict[str, Any]] = []
                        for p in unique_new_items:
                            ch_hint = str(p.get("chapter_hint") or "").strip()
                            mapped_nid = (
                                title_to_node_id.get(ch_hint)
                                or title_to_node_id.get(normalize_chapter_key(ch_hint))
                                if title_to_node_id
                                else None
                            )
                            prepared_new_items.append(
                                {
                                    "question": p.get("question"),
                                    "question_type": p.get("question_type"),
                                    "options": p.get("options"),
                                    "correct_answer": p.get("correct_answer"),
                                    "explanation": p.get("explanation"),
                                    "knowledge_points": p.get("knowledge_points") or [],
                                    "difficulty_layer": p.get("difficulty_layer") or 2,
                                    "content_node_id": mapped_nid or fallback_node_id,
                                    "section_id": str(target_section_id) if target_section_id else None,
                                    "source_priority": eff_priority,
                                    "is_code_answer": p.get("is_code_answer"),
                                }
                            )
                        imp_res = await import_practice_problems(
                            db,
                            course_id=course_id,
                            problem_set_id=target_ps_obj.id,
                            section_id=target_section_id,
                            write_course_id=is_course_default_mode,
                            bind_chapters_to_course_id=(
                                course_id
                                if (course_id is not None and not is_course_default_mode and mounted_to_course)
                                else None
                            ),
                            items=prepared_new_items,
                            input_format="json",
                            assignment_mode="auto",
                            skip_duplicates=False,
                            dry_run=False,
                            check_coverage=is_course_default_mode,
                            use_llm_parser=False,
                            auto_complete_solutions=eff_auto_sol,
                            allow_missing_answer_override=True,
                            source_priority=eff_priority,
                            source_label=eff_label,
                            skip_llm_dedupe=True,
                            llm_concurrency=resolve_import_llm_concurrency(orig_opts.get("llm_concurrency")),
                        )
                        problems_created = imp_res.created_count
                        from services.practice.annotation import build_problem_content_fingerprint

                        for idx_c, created_prob in enumerate(imp_res.created_problems):
                            c_fp = build_problem_content_fingerprint(
                                created_prob.question, created_prob.options
                            )
                            fp_to_pid[c_fp] = created_prob.id
                            if idx_c < len(unique_new_fps):
                                fp_to_pid.setdefault(unique_new_fps[idx_c], created_prob.id)

                    problems_skipped = max(0, len(candidate_problems) - problems_created)

                    fallback_paper_title = "导入试卷"
                    if resolved_sources and isinstance(resolved_sources[0], dict):
                        raw_fn0 = str(resolved_sources[0].get("filename") or "").strip()
                        if raw_fn0:
                            fallback_paper_title = Path(raw_fn0).stem or raw_fn0

                    paper_specs = resolve_paper_group_specs(
                        import_mode=eff_import_mode,
                        group_ordered_fps=group_ordered_fps,
                        paper_groups_config=eff_paper_groups,
                        single_paper_config=single_paper_config,
                        fallback_title=fallback_paper_title,
                    )
                    created_paper_sections, created_course_papers = await materialize_imported_papers(
                        db,
                        user_id=user_id,
                        target_mode=target_mode,
                        course_id=course_id,
                        target_problem_set=target_ps_obj,
                        paper_specs=paper_specs,
                        fp_to_problem_id=fp_to_pid,
                        source_priority=eff_priority,
                        source_label=eff_label,
                    )
                    if eff_label and course_id is not None and is_course_default_mode:
                        course_fresh = await get_course_or_404(db, course_id, user_id=user_id)
                        register_course_source_label(course_fresh, eff_label)
                    await _persist_apply_checkpoint(
                        {
                            "target_mode": target_mode,
                            "problems_applied": True,
                            "papers_applied": bool(created_paper_sections or created_course_papers),
                            "problems_created": problems_created,
                            "problems_skipped": problems_skipped,
                            "created_paper_sections": created_paper_sections,
                            "created_course_papers": created_course_papers,
                        }
                    )
                    await db.commit()

                    # ── 阶段 2.5：若用户选择 ai_reorganize，跳过文件自带雏形，基于已入库题目统一 AI 建章与归章 ──
                    if (
                        eff_section_strategy == "ai_reorganize"
                        and resolved_ps_id is not None
                        and problems_created > 0
                    ):
                        from services.problem_sets.chapters_ai import reconcile_problem_set_chapters

                        try:
                            reconcile_summary = await reconcile_problem_set_chapters(
                                db,
                                problem_set_id=resolved_ps_id,
                                user=user_obj,
                                allow_create_sections=True,
                                mode="unassigned_only",
                                use_llm=True,
                            )
                            await db.commit()
                            sections_created += int(reconcile_summary.get("sections_created") or 0)
                            ai_chapter_reconcile = {"status": "ok", **reconcile_summary}
                        except Exception as rec_exc:
                            await db.rollback()
                            from services.llm.errors import is_fatal_llm_error

                            fatal_rec, fatal_rec_msg = is_fatal_llm_error(rec_exc)
                            err_msg_rec = (
                                f"AI 章节重组失败：{fatal_rec_msg}"
                                if fatal_rec
                                else (str(rec_exc) or type(rec_exc).__name__)
                            )
                            logger.warning(
                                "AI chapter reorganize after import failed for set %s: %s",
                                resolved_ps_id,
                                err_msg_rec,
                            )
                            ai_chapter_reconcile = {"status": "failed", "error": err_msg_rec}
                            apply_warnings.append(f"ai_chapter_reconcile_failed:{err_msg_rec[:160]}")
                else:
                    prepared_items: list[dict[str, Any]] = []
                    for p in candidate_problems:
                        ch_hint = str(p.get("chapter_hint") or "").strip()
                        mapped_nid = (
                            title_to_node_id.get(ch_hint)
                            or title_to_node_id.get(normalize_chapter_key(ch_hint))
                            if title_to_node_id
                            else None
                        )
                        if eff_section_strategy == "ai_reorganize":
                            mapped_sec_id = None
                        else:
                            mapped_sec_id = (
                                section_id_by_chapter_title.get(ch_hint)
                                or section_id_by_chapter_title.get(normalize_chapter_key(ch_hint))
                                or target_section_id
                            )
                        prepared_items.append(
                            {
                                "question": p.get("question"),
                                "question_type": p.get("question_type"),
                                "options": p.get("options"),
                                "correct_answer": p.get("correct_answer"),
                                "explanation": p.get("explanation"),
                                "knowledge_points": p.get("knowledge_points") or [],
                                "difficulty_layer": p.get("difficulty_layer") or 2,
                                "content_node_id": mapped_nid or fallback_node_id,
                                "section_id": str(mapped_sec_id) if mapped_sec_id else None,
                                "source_priority": eff_priority,
                                "is_code_answer": p.get("is_code_answer"),
                            }
                        )

                    apply_snapshot = None
                    can_skip_llm_dedupe = False
                    if eff_skip_dup:
                        if target_mode == "new_set":
                            apply_snapshot = empty_dedupe_snapshot()
                            can_skip_llm_dedupe = False
                        elif target_mode == "existing_set" and resolved_ps_id is not None:
                            apply_snapshot = await load_existing_dedupe_snapshot(
                                db, problem_set_id=resolved_ps_id
                            )
                            saved_fp = content.get("preview_dedupe_existing_fingerprint")
                            can_skip_llm_dedupe = (
                                analyzed_target_ps_id == resolved_ps_id
                                and bool(content.get("preview_dedupe_llm_done"))
                                and isinstance(saved_fp, str)
                                and bool(saved_fp)
                                and apply_snapshot.content_fingerprint == saved_fp
                            )
                        else:
                            apply_snapshot = await load_existing_dedupe_snapshot(db, course_id)
                            saved_fp = content.get("preview_dedupe_existing_fingerprint")
                            can_skip_llm_dedupe = (
                                analyzed_target_ps_id is None
                                and bool(content.get("preview_dedupe_llm_done"))
                                and isinstance(saved_fp, str)
                                and bool(saved_fp)
                                and apply_snapshot.content_fingerprint == saved_fp
                            )

                    imp_res = await import_practice_problems(
                        db,
                        course_id=course_id,
                        problem_set_id=resolved_ps_id,
                        section_id=None if eff_section_strategy == "ai_reorganize" else target_section_id,
                        write_course_id=is_course_default_mode,
                        bind_chapters_to_course_id=(
                            course_id
                            if (course_id is not None and not is_course_default_mode and mounted_to_course)
                            else None
                        ),
                        items=prepared_items,
                        input_format="json",
                        assignment_mode="auto",
                        skip_duplicates=eff_skip_dup,
                        dry_run=False,
                        check_coverage=is_course_default_mode,
                        use_llm_parser=False,
                        auto_complete_solutions=eff_auto_sol,
                        allow_missing_answer_override=True,
                        source_priority=eff_priority,
                        source_label=eff_label,
                        existing_dedupe_snapshot=apply_snapshot,
                        skip_llm_dedupe=can_skip_llm_dedupe,
                        llm_concurrency=resolve_import_llm_concurrency(orig_opts.get("llm_concurrency")),
                    )
                    problems_created = imp_res.created_count
                    problems_skipped = imp_res.skipped_duplicates
                    if eff_label and course_id is not None and is_course_default_mode:
                        course_fresh = await get_course_or_404(db, course_id, user_id=user_id)
                        register_course_source_label(course_fresh, eff_label)
                    await _persist_apply_checkpoint(
                        {
                            "target_mode": target_mode,
                            "problems_applied": True,
                            "papers_applied": bool(created_paper_sections or created_course_papers),
                            "problems_created": problems_created,
                            "problems_skipped": problems_skipped,
                            "created_paper_sections": created_paper_sections,
                            "created_course_papers": created_course_papers,
                        }
                    )
                    await db.commit()

                    # ── 阶段 2.5：若用户选择 ai_reorganize，跳过文件自带雏形，基于已入库题目统一 AI 建章与归章 ──
                    if (
                        eff_section_strategy == "ai_reorganize"
                        and resolved_ps_id is not None
                        and problems_created > 0
                    ):
                        from services.problem_sets.chapters_ai import reconcile_problem_set_chapters

                        try:
                            reconcile_summary = await reconcile_problem_set_chapters(
                                db,
                                problem_set_id=resolved_ps_id,
                                user=user_obj,
                                allow_create_sections=True,
                                mode="unassigned_only",
                                use_llm=True,
                            )
                            await db.commit()
                            sections_created += int(reconcile_summary.get("sections_created") or 0)
                            ai_chapter_reconcile = {"status": "ok", **reconcile_summary}
                        except Exception as rec_exc:
                            await db.rollback()
                            from services.llm.errors import is_fatal_llm_error

                            fatal_rec, fatal_rec_msg = is_fatal_llm_error(rec_exc)
                            err_msg_rec = (
                                f"AI 章节重组失败：{fatal_rec_msg}"
                                if fatal_rec
                                else (str(rec_exc) or type(rec_exc).__name__)
                            )
                            logger.warning(
                                "AI chapter reorganize after import failed for set %s: %s",
                                resolved_ps_id,
                                err_msg_rec,
                            )
                            ai_chapter_reconcile = {"status": "failed", "error": err_msg_rec}
                            apply_warnings.append(f"ai_chapter_reconcile_failed:{err_msg_rec[:160]}")

            # ── 短事务 3：闪卡落库（仅课程上下文）与任务收敛 ──
            flashcards_created = 0
            if course_id is not None and apply_flashcards and candidate_flashcards:
                normalized_cards: list[dict[str, Any]] = []
                for card in candidate_flashcards:
                    ch_hint = str(card.get("chapter_hint") or "").strip()
                    mapped_nid = title_to_node_id.get(ch_hint) or title_to_node_id.get(
                        normalize_chapter_key(ch_hint)
                    )
                    existing_nid = card.get("content_node_id")
                    final_nid = str(mapped_nid or existing_nid) if (mapped_nid or existing_nid) else None
                    fsrs_raw = card.get("fsrs") if isinstance(card.get("fsrs"), dict) else {}
                    normalized_cards.append(
                        {
                            "id": str(card.get("id") or uuid.uuid4()),
                            "course_id": str(course_id),
                            "front": str(card.get("front") or "").strip(),
                            "back": str(card.get("back") or "").strip(),
                            "difficulty": str(card.get("difficulty") or "medium"),
                            "knowledge_points": list(card.get("knowledge_points") or []),
                            "content_node_id": final_nid,
                            "chapter_assignment_source": "manual" if final_nid else "auto",
                            "fsrs": {
                                "difficulty": float(fsrs_raw.get("difficulty", 5.0)),
                                "stability": float(fsrs_raw.get("stability", 0.0)),
                                "reps": int(fsrs_raw.get("reps", 0)),
                                "lapses": int(fsrs_raw.get("lapses", 0)),
                                "state": str(fsrs_raw.get("state", "new")),
                                "due": fsrs_raw.get("due"),
                            },
                        }
                    )
                normalized_cards = [c for c in normalized_cards if c["front"] and c["back"]]
                if normalized_cards:
                    await save_generated_asset(
                        db,
                        user_id=user_id,
                        course_id=course_id,
                        asset_type="flashcards",
                        title=f"统一导入闪卡 ({len(normalized_cards)})",
                        content={"cards": normalized_cards},
                        metadata={
                            "count": len(normalized_cards),
                            "source": "unified_import",
                            "unified_import_job_id": str(job_id),
                        },
                    )
                    flashcards_created = len(normalized_cards)

            apply_result = {
                "chapters_created": chapter_outcome["created_count"],
                "chapters_matched": chapter_outcome["matched_count"],
                "chapters_reordered": chapter_outcome["reordered"],
                "problems_created": problems_created,
                "problems_skipped_duplicates": problems_skipped,
                "flashcards_created": flashcards_created,
                "problem_set_id": str(resolved_ps_id) if resolved_ps_id else None,
                "problem_set_title": resolved_ps_title,
                "sections_created": sections_created + len(created_paper_sections),
                "mounted_to_course": mounted_to_course,
                "created_paper_sections": created_paper_sections,
                "created_course_papers": created_course_papers,
                "section_chapter_strategy": eff_section_strategy,
                "ai_chapter_reconcile": ai_chapter_reconcile,
                "warnings": apply_warnings,
            }

            row_fresh = (
                await db.execute(
                    select(GeneratedAsset).where(
                        GeneratedAsset.id == job_id,
                        GeneratedAsset.user_id == user_id,
                        GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                    )
                )
            ).scalar_one()
            merged_warnings = list((row_fresh.content or {}).get("warnings") or [])
            if apply_warnings:
                merged_warnings.extend(apply_warnings)
            row_fresh.content = {
                **(row_fresh.content or {}),
                "status": "applied",
                "phase": "已应用入库",
                "apply_result": apply_result,
                "apply_checkpoint": None,
                "warnings": merged_warnings,
                "error": None,
            }
            row_fresh.updated_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(row_fresh)

            if center_task_id is not None:
                done_action_url = _build_import_action_url(
                    job_id,
                    course_id=course_id,
                    completed_set_id=resolved_ps_id if target_mode != "course_default" else None,
                    completed=True,
                )
                done_label = "前往题目集" if target_mode != "course_default" else "前往题库"
                reported_chapters = (
                    apply_result["sections_created"]
                    if target_mode != "course_default"
                    else chapter_outcome["created_count"]
                )
                await finish_center_task(
                    center_task_id,
                    status="completed",
                    summary=(
                        f"统一导入已应用：新建章节 {reported_chapters} 个，"
                        f"入库题目 {problems_created} 道，闪卡 {flashcards_created} 张"
                    ),
                    result_json=apply_result,
                    action_url=done_action_url,
                    action_label=done_label,
                    session_factory=resolve_task_session_factory(db),
                )

            return _serialize_unified_job(row_fresh)
        except Exception as exc:
            await db.rollback()
            err_msg = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            row_revert = (
                await db.execute(
                    select(GeneratedAsset).where(
                        GeneratedAsset.id == job_id,
                        GeneratedAsset.user_id == user_id,
                        GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                    )
                )
            ).scalar_one_or_none()
            if row_revert is not None:
                row_revert.content = {
                    **(row_revert.content or {}),
                    "status": "ready_for_review",
                    "error": err_msg[:500],
                }
                row_revert.updated_at = datetime.now(timezone.utc)
                await db.commit()
            raise


async def cancel_unified_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    sync_center_task: bool = True,
) -> dict[str, Any]:
    """取消进行中或待审阅的统一导入任务（幂等，默认双向同步任务中心）。"""
    row = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == job_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(resource="unified_import_job", resource_id=str(job_id))

    content = dict(row.content or {})
    status = str(content.get("status") or "")
    if status not in TERMINAL_UNIFIED_STATUSES:
        _CANCELLED_UNIFIED_IDS.add(job_id)
        row.content = {**content, "status": "cancelled", "phase": "已取消"}
        row.updated_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(row)

    if sync_center_task:
        center_task_id = _parse_optional_uuid(content.get("center_task_id"))
        if center_task_id is not None:
            await finish_center_task(
                center_task_id,
                status="cancelled",
                summary="已取消统一导入任务",
                notify=False,
                session_factory=resolve_task_session_factory(db),
            )

    return _serialize_unified_job(row)


async def resume_unified_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    mode: Literal["retry_llm", "fallback_rules"],
    llm_concurrency: int | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    """从 paused 断点续跑统一导入任务（支持重置熔断器继续 LLM 或降级规则解析）。"""
    lock = _get_resume_lock(job_id)
    async with lock:
        row = (
            await db.execute(
                select(GeneratedAsset).where(
                    GeneratedAsset.id == job_id,
                    GeneratedAsset.user_id == user_id,
                    GeneratedAsset.asset_type == UNIFIED_IMPORT_ASSET_TYPE,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError(resource="unified_import_job", resource_id=str(job_id))

        content = dict(row.content or {})
        status = str(content.get("status") or "")
        if status != "paused":
            raise ConflictError(f"Unified import job is in status '{status}' and cannot be resumed.")
        if job_id in _ACTIVE_UNIFIED_TASKS and not _ACTIVE_UNIFIED_TASKS[job_id].done():
            raise ConflictError("Unified import job is already running.")

        resolved_sources = content.get("resolved_sources")
        if not isinstance(resolved_sources, list) or not resolved_sources:
            raise ValidationError("Checkpoint source metadata is missing; please start a new import job.")

        checkpoint = content.get("checkpoint") if isinstance(content.get("checkpoint"), dict) else {}
        start_file_index = int(checkpoint.get("file_index") or 0)
        resume_stage = str(checkpoint.get("stage") or "heading_classification")
        if resume_stage not in {"chapter_structuring", "semantic_matching"}:
            for idx, src in enumerate(resolved_sources):
                if idx < start_file_index:
                    continue
                disk_path = Path(str(src.get("disk_path") or ""))
                if not disk_path.exists():
                    raise NotFoundError(
                        resource="uploaded_source",
                        resource_id=str(src.get("source_id") or src.get("filename") or idx),
                    )

        if mode == "retry_llm":
            reset_llm_circuit_breakers()

        options = dict(content.get("options") or {})
        if llm_concurrency is not None:
            options["llm_concurrency"] = resolve_import_llm_concurrency(llm_concurrency)
        center_task_id = _parse_optional_uuid(content.get("center_task_id"))
        course_id = row.course_id
        target_ps_id = _parse_optional_uuid(content.get("target_problem_set_id"))

        phase_label = "已恢复，继续 LLM 解析..." if mode == "retry_llm" else "已降级为规则解析继续..."
        _CANCELLED_UNIFIED_IDS.discard(job_id)
        row.content = {
            **content,
            "options": options,
            "status": "running",
            "phase": phase_label,
            "error": None,
            "pause_info": None,
        }
        row.updated_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(row)

        factory = resolve_task_session_factory(db, session_factory)
        if center_task_id is not None:
            await reopen_center_task(
                center_task_id,
                summary=phase_label,
                session_factory=factory,
            )

        from services.agent.background_runtime import track_background_task

        task = track_background_task(
            asyncio.create_task(
                _run_unified_import_job(
                    job_id,
                    session_factory=factory,
                    course_id=course_id,
                    center_task_id=center_task_id or uuid.uuid4(),
                    resolved_sources=resolved_sources,
                    options=options,
                    resume_checkpoint=checkpoint,
                    use_llm_override=(mode == "retry_llm"),
                    user_id=user_id,
                    target_problem_set_id=target_ps_id,
                )
            )
        )
        _ACTIVE_UNIFIED_TASKS[job_id] = task
        return _serialize_unified_job(row)


async def wait_for_unified_import_job(job_id: uuid.UUID, *, timeout: float = 10.0) -> None:
    task = _ACTIVE_UNIFIED_TASKS.get(job_id)
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)


async def cancel_all_unified_import_jobs() -> None:
    tasks = list(_ACTIVE_UNIFIED_TASKS.values())
    for jid in list(_ACTIVE_UNIFIED_TASKS.keys()):
        _CANCELLED_UNIFIED_IDS.add(jid)
    for t in tasks:
        if not t.done():
            t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _ACTIVE_UNIFIED_TASKS.clear()
    _CANCELLED_UNIFIED_IDS.clear()
    _APPLY_LOCKS.clear()
