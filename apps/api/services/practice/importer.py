"""轻量原题导入服务（确定性优先、安全内存解析、原样入库）。

特点：
1. 绝不走 ``document_loader.extract_content``（避免触发 Crawl4AI/Marker 与破坏 CSV 原始文本）；
2. 全程在 ``io.BytesIO`` 内存中读取与解析，零磁盘临时文件，带 10MB 体积上限、magic bytes 校验、
   ``.docx`` zip-bomb 防护（条目数 <= 500、总未压缩体积 <= 50MB）与 ``.pdf`` 页数上限（<= 200）；
3. 支持结构化 ``items``、``json``、``csv``（含中英文表头与 UTF-8 BOM）与 ``text``/``markdown`` 规则切分，
   仅在纯文本规则切出 0 题且显式 ``use_llm_parser=True`` 时调用真实 LLM 做「原样切分、禁止改写」；
4. 同课程既有题 + 批内双去重，写入 ``source="imported"``、``source_owner="user"``、``locked=True``，
   并在正式入库时默认自动执行笔记覆盖核对。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import csv
import hashlib
import io
import json
import logging
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Literal
import uuid
import zipfile

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import resolve_import_llm_concurrency
from libs.exceptions import LLMUnavailableError, ValidationError
from models.content import CourseContentTree
from models.practice import PracticeProblem
from services.content.chapter_assignment import (
    AssignableItem,
    match_items_to_chapters,
    pick_most_specific_node,
)
from services.llm.errors import is_fatal_llm_error
from services.llm.router import get_llm_client
from services.practice.annotation import (
    VALID_QUESTION_TYPES,
    build_question_dedupe_key,
    normalize_mc_answer,
    normalize_question_options,
    normalize_select_all_answer,
    normalize_tf_answer,
)
from services.practice.explanation_service import SolutionTarget, batch_complete_solutions
from services.practice.note_coverage import (
    apply_note_coverage,
    evaluate_problems_note_coverage,
    load_course_knowledge_nodes,
)
from services.practice.source_policy import SOURCE_IMPORTED
from services.upload_utils import (
    DEFAULT_MAX_DOCX_ENTRIES,
    DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES,
    DEFAULT_MAX_PDF_PAGES,
    extract_docx_text_from_bytes,
    extract_pdf_text_from_bytes,
    get_default_max_upload_bytes,
)

logger = logging.getLogger(__name__)

MAX_IMPORT_FILE_BYTES = get_default_max_upload_bytes()
MAX_IMPORT_PROBLEMS = 3000
MAX_PDF_PAGES = DEFAULT_MAX_PDF_PAGES
MAX_DOCX_ENTRIES = DEFAULT_MAX_DOCX_ENTRIES
MAX_DOCX_UNCOMPRESSED_BYTES = DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES

# LLM 分块解析参数（小块并发 + 退避重试，降低超时与截断风险）
LLM_CHUNK_MAX_CHARS = 5200
LLM_CHUNK_TIMEOUT_SECONDS = 120.0
LLM_CHUNK_MAX_ATTEMPTS = 3
LLM_CHUNK_RETRY_BASE_SECONDS = 1.5
LLM_CHUNK_CONCURRENCY = 2


class ImportJobCancelledError(Exception):
    """异步导入解析任务被用户主动取消时抛出，不得被 LLM 降级分支吞掉。"""

TEXT_IMPORT_EXTENSIONS: frozenset[str] = frozenset(
    {".txt", ".md", ".markdown", ".json", ".csv", ".docx", ".pdf"}
)
IMAGE_IMPORT_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp"}
)
SUPPORTED_IMPORT_EXTENSIONS: frozenset[str] = (
    TEXT_IMPORT_EXTENSIONS | IMAGE_IMPORT_EXTENSIONS | {".xlsx", ".apkg"}
)

_QUESTION_TYPE_ALIASES: dict[str, str] = {
    "mc": "mc",
    "mcq": "mc",
    "single_choice": "mc",
    "multiple_choice": "mc",
    "choice": "mc",
    "单选": "mc",
    "单选题": "mc",
    "选择题": "mc",
    "select_all": "select_all",
    "multi_choice": "select_all",
    "multi_select": "select_all",
    "多选": "select_all",
    "多选题": "select_all",
    "tf": "tf",
    "true_false": "tf",
    "boolean": "tf",
    "判断": "tf",
    "判断题": "tf",
    "fill_blank": "fill_blank",
    "fill_in_the_blank": "fill_blank",
    "blank": "fill_blank",
    "填空": "fill_blank",
    "填空题": "fill_blank",
    "short_answer": "short_answer",
    "简答": "short_answer",
    "简答题": "short_answer",
    "matching": "fill_blank",
    "ordering": "fill_blank",
    "配对": "fill_blank",
    "连线": "fill_blank",
    "coding": "coding",
    "code": "coding",
    "code_external": "coding",
    "编程": "coding",
    "编程题": "coding",
    "代码": "coding",
    "free_response": "short_answer",
    "open": "short_answer",
    "essay": "short_answer",
    "calculation": "short_answer",
    "calc": "short_answer",
    "proof": "short_answer",
    "解答": "short_answer",
    "解答题": "short_answer",
    "计算": "short_answer",
    "计算题": "short_answer",
    "证明": "short_answer",
    "证明题": "short_answer",
    "主观题": "short_answer",
    "大题": "short_answer",
}

_CSV_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "question": ("question", "stem", "prompt", "题干", "题目", "问题"),
    "question_type": ("question_type", "type", "qtype", "题型", "类型"),
    "options": ("options", "choices", "选项"),
    "correct_answer": ("correct_answer", "answer", "key", "答案", "参考答案", "标准答案"),
    "explanation": ("explanation", "analysis", "solution", "解析", "答案解析", "详解"),
    "knowledge_points": ("knowledge_points", "concepts", "tags", "kp", "知识点", "考点"),
    "difficulty_layer": ("difficulty_layer", "difficulty", "level", "难度", "难度层级"),
}

_LLM_SPLIT_PROMPT = """You are a precise, lossless question-bank parser that converts raw exam/exercise text, CSV/Excel tabular rows, or third-party JSON into structured JSON.

Strict rules:
1. Extract EVERY real question from the input WITHOUT inventing extra questions.
2. SKIP cover pages, promotional blurbs, tables of contents, preface/study-guide notes, and section headings/dividers (such as "一、选择题（基础语法与程序阅读）", "二、填空题", "三、编程题", "Part 1", "CONTENTS", "易考题型"). NEVER output non-question text as a question. If the input contains NO real questions, return an empty JSON array [].
3. Split distinct top-level numbered questions cleanly ("1.", "1、", "题型1：", "Q1:", etc.) and NEVER merge two distinct top-level questions into one item. HOWEVER, multiple sub-questions under the SAME top-level question number (such as "(1)", "（1）", "①", "a)", e.g. "1. 计算下列极限：(1) ... (2) ...") MUST be kept MERGED together as ONE single complete problem carrying the top-level question_no (e.g. "1"); NEVER split sub-questions (1)(2) into separate problems.
4. Keep the original question stem wording faithful; format code snippets inside questions using fenced Markdown code blocks (e.g. ```c ... ```). For multi-part questions with sub-questions such as `(1)` / `(2)` / `（1）` / `（2）` / `①` / `②` or multi-statement stems (`Ⅰ.` / `Ⅱ.` / `Ⅲ.`), format each sub-question or statement on its own line using `\n` so the stem is cleanly readable instead of one unbroken line.
5. SEPARATE answers, reference code, solution steps, and explanations OUT of "question":
   - For objective questions (`mc`, `select_all`, `tf`): if the input writes "答案：C。C语言标识符不能以数字开头。", set "correct_answer": "C" and "explanation": "C语言标识符不能以数字开头。".
   - Visual emphasis tags (`<mark>...</mark>`) represent colored or highlighted text in the original Word/document (e.g. red-colored or yellow-highlighted answer options like `<mark>B. 1968 年 NATO 会议</mark>`). When one or more options or inline answer text is wrapped in `<mark>...</mark>`, treat the marked option(s)/text as the EXPLICITLY provided "correct_answer", and ALWAYS strip `<mark>` and `</mark>` tags from the output "question", "options", "correct_answer", and "explanation".
   - For fill-in-the-blank notes written as complete statements under a "填空题" section (e.g. "C语言中，字符串在内存中存储时，末尾会被系统自动加上字符 '\\0' 作为结束标志。"), convert the key answer into a blank "_____" in "question", set "question_type": "fill_blank", put the exact target term in "correct_answer" (e.g. "'\\0'"), and put any reasoning into "explanation".
   - For written/calculation/derivation/proof/essay problems (`short_answer`): "correct_answer" MUST contain the COMPLETE reference solution (formula + key calculation/derivation steps + final value & unit). Even when the source splits them into separate lines such as "公式：...", "解答：...", "答案：...", you MUST merge the formula, derivation steps, and final result together into "correct_answer" (NEVER keep only the bare final number in "correct_answer"), AND format distinct sections/steps/sub-answers on separate lines using `\n` (e.g., `公式：...\n解答：\n（1）...\n（2）...\n答案：...`) rather than cramming everything into a single line. Put ONLY extra concept takeaways, key points, or pitfall notes into "explanation" (or null if the source has no extra commentary beyond the solution steps), also using `\n` between distinct points.
   - For programming problems with reference code / solution outline, set "question_type": "coding", put only the problem statement in "question", put the reference code in "correct_answer", and put the solution outline/notes in "explanation".
   - For code-output reading problems with a concrete output value (e.g. "分析以下代码的输出结果" -> 1), set "question_type": "short_answer", put the exact output (plus brief trace if given as the reference solution) in "correct_answer", and put extra analysis in "explanation".
   - If the input does NOT explicitly provide an answer for a question, you MUST set "correct_answer": null. NEVER solve the question yourself or guess/fabricate "correct_answer".
   - If a question truly has no explanation in the input, set "explanation": null.
6. Allowed question_type (ONLY these 6 canonical values): mc, select_all, tf, fill_blank, short_answer, coding.
   - Use `short_answer` for ALL written/open-ended responses including short-answer, calculation, derivation, proof, and essay problems.
   - For mc/select_all, provide "options" as {"A": "...", "B": "...", ...}. Only set "correct_answer" (e.g. "C" or "A,C") if the answer is explicitly present in the input; otherwise set "correct_answer": null.
   - For tf, only set "correct_answer" to "True" or "False" if the answer is explicitly present in the input; otherwise set "correct_answer": null.
7. For EACH question, provide 1-3 concise, clean canonical domain concepts in "knowledge_points" (e.g. ["标识符", "命名规则"], ["指针与数组"], ["字符串结束符"], ["while循环"], ["文件操作"]). NEVER put sentence fragments ("有定义", "的值为") or string literals ("%d\\n", "ex16_1.dat") in "knowledge_points".
8. Preserve the original question number (if present in the input, e.g. "1", "9", "R2-9") in an optional "question_no" string field (otherwise null).
9. Preserve the language of the input. Output ONLY a valid JSON array of objects with keys:
   question_no, question_type, question, options, correct_answer, explanation, knowledge_points, difficulty_layer (1|2|3)."""


@dataclass
class NormalizedImportItem:
    index: int
    question_type: str
    question: str
    options: dict[str, str] | None
    correct_answer: str | None
    explanation: str | None
    knowledge_points: list[str]
    difficulty_layer: int
    content_node_id: uuid.UUID | None
    dedupe_key: str
    explicit_node: bool = False
    answer_provided: bool = False
    explanation_provided: bool = False
    difficulty_provided: bool = False
    source_priority: str = "exercise"
    question_no: str | None = None
    section_id: uuid.UUID | None = None
    chapter_hint: str | None = None
    is_code_answer: bool | None = None


@dataclass
class ImportParseFailure:
    index: int
    reason: str
    snippet: str = ""


@dataclass
class ImportResult:
    dry_run: bool
    detected_format: str
    parser_used: str
    parsed_count: int
    created_count: int
    skipped_duplicates: int
    failed_items: list[ImportParseFailure] = field(default_factory=list)
    preview_items: list[dict[str, Any]] = field(default_factory=list)
    created_problems: list[PracticeProblem] = field(default_factory=list)
    ordered_problem_ids: list[uuid.UUID] = field(default_factory=list)
    coverage_summary: dict[str, int] = field(default_factory=dict)
    solutions_completed: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _decode_text_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationError("Unable to decode text file. Please use UTF-8 or GB18030 encoding.")


def _extract_docx_text_sync(data: bytes) -> str:
    return extract_docx_text_from_bytes(
        data,
        max_entries=MAX_DOCX_ENTRIES,
        max_uncompressed_bytes=MAX_DOCX_UNCOMPRESSED_BYTES,
    )


def _extract_pdf_text_sync(data: bytes) -> str:
    return extract_pdf_text_from_bytes(data, max_pages=MAX_PDF_PAGES)


@dataclass
class ExtractedUploadPayload:
    raw_text: str | None = None
    items: list[dict[str, Any]] | None = None
    image_payload: dict[str, str] | None = None
    format_hint: str = "auto"
    warnings: list[str] = field(default_factory=list)


async def extract_text_from_upload_bytes(
    filename: str | None,
    data: bytes,
) -> tuple[str, str]:
    """将文本/文档类上传字节安全解码/提取为纯文本，返回 ``(raw_text, format_hint)``。"""
    if not data:
        raise ValidationError("Uploaded file is empty.")
    if len(data) > MAX_IMPORT_FILE_BYTES:
        raise ValidationError(f"Uploaded file exceeds size limit ({MAX_IMPORT_FILE_BYTES // (1024 * 1024)}MB).")

    ext = Path(filename or "upload.txt").suffix.lower()
    if ext not in TEXT_IMPORT_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file type '{ext or '(none)'}'. Supported: {', '.join(sorted(TEXT_IMPORT_EXTENSIONS))}."
        )

    if ext in {".txt", ".md", ".markdown"}:
        return _decode_text_bytes(data), "text"
    if ext == ".json":
        return _decode_text_bytes(data), "json"
    if ext == ".csv":
        return _decode_text_bytes(data), "csv"
    if ext == ".docx":
        text = await asyncio.to_thread(_extract_docx_text_sync, data)
        return text, "text"
    if ext == ".pdf":
        text = await asyncio.to_thread(_extract_pdf_text_sync, data)
        return text, "text"
    raise ValidationError(f"Unsupported file type '{ext}'.")


async def extract_upload_payload(
    filename: str | None,
    data: bytes,
) -> ExtractedUploadPayload:
    """统一提取全格式上传文件（文本/文档 + .xlsx + .apkg + 图片）的导入载荷。"""
    if not data:
        raise ValidationError("Uploaded file is empty.")
    if len(data) > MAX_IMPORT_FILE_BYTES:
        raise ValidationError(f"Uploaded file exceeds size limit ({MAX_IMPORT_FILE_BYTES // (1024 * 1024)}MB).")

    ext = Path(filename or "upload.txt").suffix.lower()
    if ext not in SUPPORTED_IMPORT_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file type '{ext or '(none)'}'. Supported: {', '.join(sorted(SUPPORTED_IMPORT_EXTENSIONS))}."
        )

    if ext in TEXT_IMPORT_EXTENSIONS:
        raw_text, format_hint = await extract_text_from_upload_bytes(filename, data)
        return ExtractedUploadPayload(raw_text=raw_text, format_hint=format_hint)

    from services.practice.input_parsers import (
        apkg_cards_to_problem_items,
        extract_xlsx_payload_sync,
        parse_apkg_bytes,
        prepare_image_for_vlm,
    )

    if ext == ".xlsx":
        raw_rows_json, rule_items = await asyncio.to_thread(extract_xlsx_payload_sync, data)
        return ExtractedUploadPayload(
            raw_text=raw_rows_json,
            items=rule_items,
            format_hint="xlsx",
        )

    if ext == ".apkg":
        cards, apkg_warnings = await asyncio.to_thread(parse_apkg_bytes, data)
        return ExtractedUploadPayload(
            items=apkg_cards_to_problem_items(cards),
            format_hint="apkg",
            warnings=apkg_warnings,
        )

    if ext in IMAGE_IMPORT_EXTENSIONS:
        img_payload = await asyncio.to_thread(prepare_image_for_vlm, filename, data)
        return ExtractedUploadPayload(image_payload=img_payload, format_hint="image")

    raise ValidationError(f"Unsupported file type '{ext}'.")


def _canonical_question_type(raw: Any, *, options: dict[str, str] | None, answer: str | None, question: str) -> str:
    key = re.sub(r"\s+", "_", str(raw or "").strip().lower())
    if key in _QUESTION_TYPE_ALIASES:
        return _QUESTION_TYPE_ALIASES[key]
    if key in VALID_QUESTION_TYPES:
        return key

    # 无显式题型时按选项与答案自动推断
    ans = (answer or "").strip()
    if options and len(options) >= 2:
        letters = [p.strip().upper() for p in re.split(r"[,，/;；|、\s]+", ans) if p.strip()]
        if len(letters) == 1 and len(letters[0]) > 1 and all(ch in options for ch in letters[0]):
            return "select_all"
        if len(letters) >= 2 and all(ch in options for ch in letters):
            return "select_all"
        return "mc"
    if ans and normalize_tf_answer(ans) in {"True", "False"} and ans.lower() in {
        "true", "false", "t", "f", "yes", "no", "对", "错", "正确", "错误", "是", "否", "真", "假", "√", "×", "✓", "✗"
    }:
        return "tf"
    if re.search(r"_{3,}|（\s*）|\(\s*\)", question) and (not ans or len(ans) <= 80):
        return "fill_blank"
    return "short_answer"


def _parse_knowledge_points(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        items = [str(x).strip() for x in raw if str(x or "").strip()]
    elif isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[,，;；、|]+", raw) if part.strip()]
    else:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        low = item.lower()
        if low not in seen:
            seen.add(low)
            result.append(item[:120])
    return result[:10]


def _parse_difficulty_layer(raw: Any) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw in (1, 2, 3):
        return raw
    text = str(raw or "").strip().lower()
    if text in {"1", "easy", "基础", "简单", "易", "识记"}:
        return 1
    if text in {"3", "hard", "困难", "拔高", "压轴", "较难", "难", "应用", "综合"}:
        return 3
    return 2


def _parse_json_items(raw_text: str) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid JSON payload: {exc.msg}") from exc
    if isinstance(parsed, dict):
        for container_key in ("items", "questions", "problems"):
            if isinstance(parsed.get(container_key), list):
                parsed = parsed[container_key]
                break
        else:
            parsed = [parsed]
    if not isinstance(parsed, list):
        raise ValidationError("JSON import expects a list of question objects.")
    return [item for item in parsed if isinstance(item, dict)]


def _parse_csv_items(raw_text: str) -> list[dict[str, Any]]:
    from services.practice.input_parsers import normalize_tabular_rows

    clean_text = (raw_text or "").lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(clean_text, newline=""))
    if not reader.fieldnames:
        raise ValidationError("CSV file is missing a header row.")
    headers = [h.lstrip("\ufeff") for h in reader.fieldnames if h]
    rows = [dict(row) for row in reader]
    return normalize_tabular_rows(headers, rows)


def _parse_xlsx_json_chunk_fallback(chunk_json: str) -> list[dict[str, Any]]:
    """当 .xlsx LLM 分块局部失败时，将原始行 JSON 块回退为规则列映射并过滤空题干项。"""
    from services.practice.input_parsers import normalize_tabular_rows

    try:
        rows = json.loads(chunk_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(rows, list):
        return []
    dict_rows = [r for r in rows if isinstance(r, dict)]
    if not dict_rows:
        return []
    headers: list[str] = []
    seen_h: set[str] = set()
    for row in dict_rows:
        for k in row.keys():
            ks = str(k)
            if ks not in seen_h:
                seen_h.add(ks)
                headers.append(ks)
    normalized = normalize_tabular_rows(headers, dict_rows)
    return [it for it in normalized if str(it.get("question") or "").strip()]


_SECTION_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:[一二三四五六七八九十百]+[、.．]|Part\s*\d+[:：\.\s]|第[一二三四五六七八九十\d]+[部分章节篇])\s*",
    flags=re.IGNORECASE,
)
_BLOCK_START_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:(?:(?:第\s*\d+\s*题)|(?:题型\s*\d+)|(?:Q\s*\d+)|(?:\d+))\s*[\.、\)）:：]\s*|(?:[A-Za-z]{1,4}\d+-\d+)(?:[\.、\)）:：]|\s|\u3000)+\s*)",
    flags=re.IGNORECASE,
)
# 只看「行首数字 + 分隔符」的题号，用于区分顶层题号与题内的 1. 2. 3. 子项。
# (?!\d) 排除 "69.1 0.02" 这种以小数开头的样例输出行——它不是题号。
_LEADING_SERIAL_RE = re.compile(r"^(?:#{1,4}\s*)?(\d+)\s*[\.、\)）:：]\s*(?!\d)")
_DECIMAL_SAMPLE_RE = re.compile(r"^\d+\.\d")
_OPTION_LINE_RE = re.compile(r"^(?:[\(\（]?([A-Ha-h])[\)\）\.、:：])\s*(.+)$")
_INLINE_OPTION_SPLIT_RE = re.compile(r"(?:^|[\s\u3000]+)(?:[\(\（]?([A-Ha-h])[\)\）\.、:：])\s*")
_META_FIELD_RE = re.compile(
    r"^(?:【)?(解析与答案|答案与解析|参考答案|标准答案|答案|Answer|参考代码(?:（[^）]*）|\([^)]*\))?|参考框架(?:（[^）]*）|\([^)]*\))?|解题思路|答案解析|解析|详解|Explanation|知识点|考点|Knowledge\s*Points?|题型|Type|难度|Difficulty)(?:】)?\s*[:：]\s*(.*)$",
    flags=re.IGNORECASE,
)
_INLINE_CHOICE_ANSWER_RE = re.compile(
    r"^([A-Ha-h](?:\s*[,，/;|、]\s*[A-Ha-h])*)\s*[。\.；;，,：:\s]\s*(.+)$",
    flags=re.DOTALL,
)
_INLINE_TF_ANSWER_RE = re.compile(
    r"^(True|False|正确|错误|对|错|是|否)\s*[。\.；;，,：:\s]\s*(.+)$",
    flags=re.IGNORECASE | re.DOTALL,
)


def _split_inline_answer_and_explanation(
    answer_text: str,
    *,
    has_options: bool,
) -> tuple[str, str | None]:
    """拆分「C。C语言标识符不能以数字开头。」为答案 key 与解析文本。"""
    cleaned = answer_text.strip()
    if has_options:
        m = _INLINE_CHOICE_ANSWER_RE.match(cleaned)
        if m:
            return m.group(1).strip(), m.group(2).strip() or None
    else:
        m = _INLINE_TF_ANSWER_RE.match(cleaned)
        if m:
            return m.group(1).strip(), m.group(2).strip() or None
    return cleaned, None


def _parse_plain_text_items(raw_text: str) -> list[dict[str, Any]]:
    """确定性规则解析常见题库文本 / Markdown（作为无 LLM 时的离线兜底）。"""
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[tuple[str | None, list[str]]] = []
    current_qno: str | None = None
    current: list[str] = []

    def _extract_prefix_qno(prefix_text: str) -> str | None:
        m_num = re.search(r"([A-Za-z]\d+(?:-\d+)+|\d{1,4})", prefix_text)
        return m_num.group(1) if m_num else None

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            if current:
                current.append("")
            continue
        # 跳过纯大题分节标题（如「一、选择题」「二、填空题」「三、编程题」），避免误当成题目或粘入上一题
        if _SECTION_HEADER_RE.match(stripped) and len(stripped) <= 60:
            if current:
                blocks.append((current_qno, current))
                current = []
                current_qno = None
            continue
        m_start = _BLOCK_START_RE.match(stripped)
        if m_start:
            if current:
                blocks.append((current_qno, current))
            current_qno = _extract_prefix_qno(m_start.group(0))
            current = [_BLOCK_START_RE.sub("", stripped, count=1).strip()]
        else:
            if not current:
                current_qno = None
                current = [stripped]
            else:
                current.append(stripped)
    if current:
        blocks.append((current_qno, current))

    # 若整个文档没有任何题号分隔，按双空行切块尝试
    if len(blocks) == 1:
        para_blocks: list[tuple[str | None, list[str]]] = [
            (None, [ln.strip() for ln in chunk.split("\n") if ln.strip()])
            for chunk in re.split(r"\n\s*\n+", raw_text.strip())
            if chunk.strip() and not _SECTION_HEADER_RE.match(chunk.strip())
        ]
        if len(para_blocks) > 1:
            blocks = para_blocks

    parsed: list[dict[str, Any]] = []
    for block_qno, block in blocks:
        stem_lines: list[str] = []
        options: dict[str, str] = {}
        answer: str | None = None
        explanation_lines: list[str] = []
        knowledge_points: str | None = None
        qtype: str | None = None
        difficulty: str | None = None
        active_field: str = "stem"

        for line in block:
            if not line:
                continue
            meta_m = _META_FIELD_RE.match(line)
            if meta_m:
                label = meta_m.group(1).lower()
                val = meta_m.group(2).strip()
                if "解析与答案" in label or "答案与解析" in label:
                    if val:
                        explanation_lines.append(val)
                    active_field = "explanation"
                elif "参考代码" in label or "参考框架" in label:
                    if not qtype:
                        qtype = "coding"
                    if val:
                        answer = f"{answer}\n{val}".strip() if answer else val
                    active_field = "answer"
                elif "解题思路" in label:
                    if val:
                        explanation_lines.append(val)
                    active_field = "explanation"
                elif any(k in label for k in ("答案", "answer")):
                    split_ans, inline_expl = _split_inline_answer_and_explanation(
                        val,
                        has_options=bool(options),
                    )
                    answer = split_ans
                    if inline_expl:
                        explanation_lines.append(inline_expl)
                        active_field = "explanation"
                    else:
                        active_field = "answer"
                elif any(k in label for k in ("解析", "详解", "explanation")):
                    if val:
                        explanation_lines.append(val)
                    active_field = "explanation"
                elif any(k in label for k in ("知识点", "考点", "knowledge")):
                    knowledge_points = val
                    active_field = "kp"
                elif any(k in label for k in ("题型", "type")):
                    qtype = val
                    active_field = "other"
                elif any(k in label for k in ("难度", "difficulty")):
                    difficulty = val
                    active_field = "other"
                continue

            opt_m = _OPTION_LINE_RE.match(line)
            if opt_m and active_field in {"stem", "options"}:
                # 处理单行多个选项（兼容半角/全角空格），如 "A. _abc　　B. abc123"
                inline_matches = list(_INLINE_OPTION_SPLIT_RE.finditer(line))
                if len(inline_matches) >= 2:
                    for idx, match in enumerate(inline_matches):
                        key = match.group(1).upper()
                        start = match.end()
                        end = inline_matches[idx + 1].start() if idx + 1 < len(inline_matches) else len(line)
                        val = line[start:end].strip()
                        if val:
                            options[key] = val
                else:
                    options[opt_m.group(1).upper()] = opt_m.group(2).strip()
                active_field = "options"
                continue

            if active_field == "explanation":
                explanation_lines.append(line)
            elif active_field == "answer":
                answer = f"{answer}\n{line}".strip() if answer else line
            elif active_field == "stem":
                stem_lines.append(line)
            elif active_field == "options" and options:
                last_key = next(reversed(options))
                options[last_key] = f"{options[last_key]} {line}".strip()

        question_text = "\n".join(stem_lines).strip()
        if not question_text:
            continue
        if (
            not options
            and not answer
            and not qtype
            and len(blocks) == 1
            and not re.search(r"_{2,}|（[\s\u3000]*）|\([\s\u3000]*\)", question_text)
        ):
            continue
        parsed.append(
            {
                "question_no": block_qno,
                "question": question_text,
                "question_type": qtype,
                "options": options or None,
                "correct_answer": answer,
                "explanation": "\n".join(explanation_lines).strip() or None,
                "knowledge_points": knowledge_points,
                "difficulty_layer": difficulty,
            }
        )
    return parsed


def _split_oversized_paragraph(para: str, max_chars: int) -> list[str]:
    """对超出 max_chars 的单段按单换行二次拆分；单行仍超限时按 max_chars 硬切。"""
    if len(para) <= max_chars:
        return [para]
    lines = para.split("\n")
    parts: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if len(line) > max_chars:
            if buf:
                parts.append("\n".join(buf))
                buf = []
                buf_len = 0
            for start in range(0, len(line), max_chars):
                parts.append(line[start : start + max_chars])
            continue
        if buf and buf_len + len(line) + 1 > max_chars:
            parts.append("\n".join(buf))
            buf = [line]
            buf_len = len(line)
        else:
            buf.append(line)
            buf_len += len(line) + (1 if buf_len > 0 else 0)
    if buf:
        parts.append("\n".join(buf))
    return parts or [para[:max_chars]]


def _group_lines_by_question_boundary(text: str) -> list[str]:
    """按题号（_BLOCK_START_RE）与大题标题（_SECTION_HEADER_RE）将文本聚合成完整题目块。

    防止切块把同一道题的题干与选项/答案腰斩到两个不同的 LLM chunk 中。

    题内的编号子项（如编程题要求里的 ``1. 首先输入n`` … ``4. 最后一行…``）同样
    匹配 ``_BLOCK_START_RE``，但它们不是新题：只有当行首数字**大于**上一道顶层
    题号时才算新题，否则一律当作当前题的续行。曾因此把第 25 题从「3.」与「4.」
    之间切成两个 chunk，第二个 chunk 被 LLM 当成新题（v0.38.4 修复）。
    """
    blocks: list[list[str]] = []
    current: list[str] = []
    question_block_count = 0
    last_top_serial: int | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if current:
                current.append("")
            continue
        is_q_start = bool(_BLOCK_START_RE.match(stripped))
        is_sec_start = bool(_SECTION_HEADER_RE.match(stripped))
        if is_sec_start:
            if current:
                blocks.append(current)
            current = [stripped]
            last_top_serial = None
            continue
        if is_q_start:
            serial_match = _LEADING_SERIAL_RE.match(stripped)
            serial = int(serial_match.group(1)) if serial_match else None
            if serial is None and _DECIMAL_SAMPLE_RE.match(stripped):
                # "69.1 0.02" 这类样例输出被 _BLOCK_START_RE 误命中 —— 是续行
                current.append(stripped)
                continue
            if serial is not None and last_top_serial is not None and serial <= last_top_serial:
                # 题内的编号子项（1. 2. 3. …）——是上一题的续行，不能开新块
                current.append(stripped)
                continue
            if current:
                blocks.append(current)
            current = [stripped]
            question_block_count += 1
            if serial is not None:
                last_top_serial = serial
            continue
        current.append(stripped)

    if current:
        blocks.append(current)

    if question_block_count < 2:
        return []
    return ["\n".join(lines).strip() for lines in blocks if any(ln.strip() for ln in lines)]


def _split_text_for_llm_chunks_with_meta(
    raw_text: str,
    max_chars: int = LLM_CHUNK_MAX_CHARS,
) -> tuple[list[str], bool]:
    """将长文本切分为纯净原始块，并返回是否触发了无题号段落回退（used_paragraph_fallback）。"""
    text = raw_text.strip()
    if len(text) <= max_chars:
        return [text], False

    # 优先按题号边界聚合完整题目（题干 + 选项 + 答案 + 解析不拆分）
    primary_units = _group_lines_by_question_boundary(text)
    used_paragraph_fallback = False
    if not primary_units:
        used_paragraph_fallback = True
        primary_units = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]

    atomic_units: list[str] = []
    for unit in primary_units:
        if len(unit) > max_chars:
            atomic_units.extend(_split_oversized_paragraph(unit, max_chars))
        else:
            atomic_units.append(unit)

    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for unit in atomic_units:
        if buf and buf_len + len(unit) + 2 > max_chars:
            chunks.append("\n\n".join(buf))
            buf = [unit]
            buf_len = len(unit)
        else:
            buf.append(unit)
            buf_len += len(unit) + (2 if buf_len > 0 else 0)
    if buf:
        chunks.append("\n\n".join(buf))
    return (chunks or [text[:max_chars]]), used_paragraph_fallback


def _split_text_for_llm_chunks(raw_text: str, max_chars: int = LLM_CHUNK_MAX_CHARS) -> list[str]:
    """将长文本切分为适合单次 LLM 调用的纯净小块：严格不超过 max_chars，不注入额外标记。"""
    chunks, _ = _split_text_for_llm_chunks_with_meta(raw_text, max_chars=max_chars)
    return chunks


def _build_chunk_llm_message(
    raw_chunks: list[str],
    idx: int,
    *,
    used_paragraph_fallback: bool,
    max_chars: int = LLM_CHUNK_MAX_CHARS,
) -> str:
    """仅在发送给 LLM 时对无题号回退分块按需注入上一块末尾重叠上下文，防止块边界腰斩题目。"""
    current = raw_chunks[idx]
    if not used_paragraph_fallback or idx <= 0:
        return current
    prev = raw_chunks[idx - 1]
    overlap_limit = min(600, max(120, max_chars // 3))
    if len(prev) <= overlap_limit:
        tail = prev
    else:
        tail_lines: list[str] = []
        acc = 0
        for ln in reversed(prev.splitlines()):
            add = len(ln) + (1 if tail_lines else 0)
            if tail_lines and acc + add > overlap_limit:
                break
            tail_lines.append(ln)
            acc += add
        tail = "\n".join(reversed(tail_lines))
        if len(tail) > overlap_limit:
            tail = prev[-overlap_limit:]
    if not tail.strip():
        return current
    return (
        "[PREVIOUS_CHUNK_TAIL_CONTEXT — Do NOT repeat complete questions already finished here; "
        "ONLY use this if a question starts here and its options/answer continue below]\n"
        f"{tail}\n\n"
        "[CURRENT_CHUNK]\n"
        f"{current}"
    )


def _split_csv_for_llm_chunks(raw_text: str, *, max_chars: int = LLM_CHUNK_MAX_CHARS) -> list[str]:
    """按完整 CSV 行分批切块，每块自带原始表头行，既供 LLM 解析也原生兼容 _parse_csv_items 回退。"""
    clean_text = (raw_text or "").lstrip("\ufeff")
    if not clean_text.strip():
        return [clean_text]

    rows: list[list[str]] = []
    for row in csv.reader(io.StringIO(clean_text, newline="")):
        if any(str(cell or "").strip() for cell in row):
            rows.append(row)

    if len(rows) <= 1:
        return [clean_text[:max_chars]]

    header = rows[0]
    data_rows = rows[1:]

    def _serialize_csv_rows(target_rows: list[list[str]]) -> str:
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\n")
        for r in target_rows:
            writer.writerow(r)
        return buf.getvalue()

    header_line = _serialize_csv_rows([header])
    chunks: list[str] = []
    batch: list[list[str]] = []
    batch_len = len(header_line)

    for row in data_rows:
        row_text = _serialize_csv_rows([row])
        if batch and batch_len + len(row_text) > max_chars:
            chunks.append(_serialize_csv_rows([header, *batch]))
            batch = [row]
            batch_len = len(header_line) + len(row_text)
        else:
            batch.append(row)
            batch_len += len(row_text)
    if batch:
        chunks.append(_serialize_csv_rows([header, *batch]))
    return chunks or [clean_text[:max_chars]]


def _split_json_for_llm_chunks(raw_text: str, *, max_chars: int = LLM_CHUNK_MAX_CHARS) -> list[str]:
    """按完整 JSON 题目对象分批切块，避免截断单个对象，供 LLM 统一解析任意第三方 JSON 结构。"""
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        return _split_text_for_llm_chunks(raw_text, max_chars=max_chars)

    items: list[Any] | None = None
    if isinstance(parsed, list):
        items = parsed
    elif isinstance(parsed, dict):
        for container_key in ("items", "questions", "problems"):
            if isinstance(parsed.get(container_key), list):
                items = parsed[container_key]
                break
        if items is None:
            list_candidates = [
                v for v in parsed.values()
                if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)
            ]
            if list_candidates:
                items = max(list_candidates, key=len)

    if not items:
        return _split_text_for_llm_chunks(raw_text, max_chars=max_chars)

    chunks: list[str] = []
    batch: list[Any] = []
    batch_len = 2  # "[]"
    for obj in items:
        serialized = json.dumps(obj, ensure_ascii=False)
        extra = len(serialized) + (1 if batch else 0)
        if batch and batch_len + extra > max_chars:
            chunks.append(json.dumps(batch, ensure_ascii=False))
            batch = [obj]
            batch_len = 2 + len(serialized)
        else:
            batch.append(obj)
            batch_len += extra
    if batch:
        chunks.append(json.dumps(batch, ensure_ascii=False))
    return chunks or [raw_text[:max_chars]]


async def _parse_text_with_llm_fallback(
    raw_text: str,
    *,
    warnings: list[str] | None = None,
    on_progress: Callable[[int, int, int, int], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    chunks_override: list[str] | None = None,
    chunk_fallback_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
) -> list[dict[str, Any]]:
    if client is None:
        try:
            client = get_llm_client()
        except Exception as exc:
            raise LLMUnavailableError(
                "Automatic text splitting requires a configured LLM provider, or format input as JSON/CSV/numbered questions."
            ) from exc
    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        # 显式标记为 mock，便于外层区分“测试用 mock 回退”与“真实 LLM 故障暂停”
        exc = LLMUnavailableError(
            "Automatic text splitting requires a configured LLM provider, or format input as JSON/CSV/numbered questions."
        )
        setattr(exc, "is_mock_client", True)
        raise exc

    from libs.text_utils import parse_llm_json

    if chunks_override is not None:
        chunks = chunks_override
        used_paragraph_fallback = False
    else:
        chunks, used_paragraph_fallback = _split_text_for_llm_chunks_with_meta(
            raw_text,
            max_chars=LLM_CHUNK_MAX_CHARS,
        )
    total_chunks = len(chunks)
    if on_progress is not None:
        await on_progress(0, total_chunks, 0, 0)

    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )
    state_lock = asyncio.Lock()
    chunk_items: dict[int, list[dict[str, Any]]] = {}
    llm_succeeded_chunks = 0
    completed_chunks = 0
    failed_chunks = 0
    failed_indices: list[int] = []
    parsed_count = 0

    def _check_cancel() -> None:
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Import parsing job was cancelled.")

    def _split_chunk_in_half(text_piece: str) -> tuple[str, str] | None:
        if len(text_piece) <= 1200:
            return None
        mid = len(text_piece) // 2
        # 优先在中点附近的换行符处切分，避免截断题干或 JSON 行
        search_start = max(200, mid - 600)
        search_end = min(len(text_piece) - 200, mid + 600)
        best_nl = text_piece.rfind("\n", search_start, mid)
        if best_nl == -1:
            best_nl = text_piece.find("\n", mid, search_end)
        split_at = best_nl + 1 if best_nl != -1 else mid
        left = text_piece[:split_at].strip()
        right = text_piece[split_at:].strip()
        if not left or not right:
            return None
        return left, right

    async def _call_llm_split_once(msg: str) -> list[dict[str, Any]]:
        async with sem:
            _check_cancel()
            raw, _ = await asyncio.wait_for(
                client.chat(_LLM_SPLIT_PROMPT, msg, temperature=0.0),
                timeout=LLM_CHUNK_TIMEOUT_SECONDS,
            )
        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
        if isinstance(parsed, dict):
            for key in ("items", "questions", "problems"):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        raise ValueError("LLM response is not a JSON array")

    async def _process_chunk(idx: int, chunk: str) -> None:
        nonlocal llm_succeeded_chunks, completed_chunks, failed_chunks, parsed_count
        _check_cancel()
        last_exc: Exception | None = None
        parsed_list: list[dict[str, Any]] | None = None

        user_msg = _build_chunk_llm_message(
            chunks,
            idx,
            used_paragraph_fallback=used_paragraph_fallback,
            max_chars=LLM_CHUNK_MAX_CHARS,
        )

        for attempt in range(max(1, LLM_CHUNK_MAX_ATTEMPTS)):
            _check_cancel()
            try:
                # 单点加锁契约：仅在单次 LLM 请求期间占用并发槽位，退避睡眠与进度回调不占槽位
                parsed_list = await _call_llm_split_once(user_msg)
                last_exc = None
                break
            except ImportJobCancelledError:
                raise
            except (asyncio.TimeoutError, LLMUnavailableError, Exception) as exc:
                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    logger.warning("LLM import chunk %d/%d aborted on fatal error: %s", idx + 1, total_chunks, fatal_msg)
                    raise LLMUnavailableError(fatal_msg) from exc
                last_exc = exc
                status_code = getattr(exc, "status_code", None)
                if status_code is None:
                    status_code = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning(
                    "LLM import chunk %d/%d attempt %d failed (%s, status_code=%s)",
                    idx + 1,
                    total_chunks,
                    attempt + 1,
                    type(exc).__name__,
                    status_code,
                )
                if attempt + 1 < LLM_CHUNK_MAX_ATTEMPTS:
                    delay = LLM_CHUNK_RETRY_BASE_SECONDS * (2**attempt)
                    if delay > 0:
                        await asyncio.sleep(delay)

        # 大分片重试仍失败（常见于输出过长被截断或超时）：对半拆成两小块继续走 LLM 重跑，绝不直接降级规则
        if last_exc is not None:
            halves = _split_chunk_in_half(chunk)
            if halves is not None:
                logger.info(
                    "LLM import chunk %d/%d failed after %d attempts, retrying via half-split LLM",
                    idx + 1,
                    total_chunks,
                    LLM_CHUNK_MAX_ATTEMPTS,
                )
                half_results: list[dict[str, Any]] = []
                half_failed = False
                for h_idx, half_text in enumerate(halves):
                    h_ok = False
                    for h_attempt in range(2):
                        _check_cancel()
                        try:
                            h_items = await _call_llm_split_once(
                                f"Source text:\n{half_text}\n\nExtract all questions into a JSON array."
                            )
                            half_results.extend(h_items)
                            h_ok = True
                            break
                        except ImportJobCancelledError:
                            raise
                        except Exception as h_exc:
                            fatal, fatal_msg = is_fatal_llm_error(h_exc, client)
                            if fatal:
                                raise LLMUnavailableError(fatal_msg) from h_exc
                            last_exc = h_exc
                            logger.warning(
                                "LLM import chunk %d/%d half %d attempt %d failed (%s)",
                                idx + 1,
                                total_chunks,
                                h_idx + 1,
                                h_attempt + 1,
                                type(h_exc).__name__,
                            )
                            if h_attempt == 0 and LLM_CHUNK_RETRY_BASE_SECONDS > 0:
                                await asyncio.sleep(LLM_CHUNK_RETRY_BASE_SECONDS)
                    if not h_ok:
                        half_failed = True
                        break
                if not half_failed:
                    parsed_list = half_results
                    last_exc = None

        _check_cancel()
        async with state_lock:
            if last_exc is None and parsed_list is not None:
                llm_succeeded_chunks += 1
                chunk_items[idx] = parsed_list
                parsed_count += len(parsed_list)
            else:
                failed_chunks += 1
                failed_indices.append(idx)
            completed_chunks += 1
            snap_completed = completed_chunks
            snap_parsed = parsed_count
            snap_failed = failed_chunks

        if on_progress is not None:
            await on_progress(snap_completed, total_chunks, snap_parsed, snap_failed)

    tasks = [asyncio.create_task(_process_chunk(i, ch)) for i, ch in enumerate(chunks)]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    # 没有任何一块经 LLM 成功解析时，统一抛出 LLMUnavailableError
    if llm_succeeded_chunks == 0:
        raise LLMUnavailableError("LLM question parser failed for all chunks.")

    # 只要调用方禁止静默降级（raise_on_llm_unavailable=True），任何失败分片均中断并暂停等待用户决定重试或显式同意降级
    if failed_indices and raise_on_llm_unavailable:
        failed_nums = [i + 1 for i in sorted(failed_indices)]
        raise LLMUnavailableError(
            f"LLM question parser failed on {len(failed_nums)}/{total_chunks} chunk(s) ({failed_nums})."
        )

    # 仅在显式允许局部降级（raise_on_llm_unavailable=False）时才执行规则兜底
    fallback_fn = chunk_fallback_fn or _parse_plain_text_items
    for idx in sorted(failed_indices):
        fallback_items = fallback_fn(chunks[idx])
        chunk_items[idx] = fallback_items
        if warnings is not None:
            warnings.append(f"llm_chunk_fallback:{idx + 1}")

    all_items: list[dict[str, Any]] = []
    for idx in range(total_chunks):
        all_items.extend(chunk_items.get(idx, []))
    return all_items


def _build_safe_dedupe_key(question: str) -> str:
    key = build_question_dedupe_key(question)
    if key:
        return key
    return re.sub(r"\s+", " ", question.strip().lower())


_FENCED_BLOCK_START_RE = re.compile(r"^\s*```", flags=re.MULTILINE)
_CHINESE_BLANK_FILL_RE = re.compile(r"第\s*\d+\s*空")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_STRONG_CODE_STRUCTURE_RE = re.compile(
    r"(?:"
    r"\b(?:import\s+java\.|public\s+class\b|class\s+\w+\s*[\{:(]|System\.out\b|implements\s+\w+|extends\s+\w+|function\s+\w+\s*\()"
    r"|^\s*(?:def\s+\w+\(|import\s+\w+|from\s+\w+\s+import\b|print\()"
    r"|<\s*(?:html|body|form|table|jsp:|c:|!DOCTYPE|web-app|\?xml|%|/[a-zA-Z][\w:-]*\s*>)"
    r"|\b(?:SELECT\s+.+\s+FROM\b|CREATE\s+TABLE\b|ALTER\s+TABLE\b|INSERT\s+INTO\b|UPDATE\s+\w+\s+SET\b|DELETE\s+FROM\b)"
    r"|\{[\s\S]*\}"
    r")",
    flags=re.IGNORECASE | re.MULTILINE,
)


def _looks_like_chinese_prose_answer(text: str) -> bool:
    """识别编码题中的中文分空说明或文字设计要点（不应强包进不换行的代码块围栏）。"""
    if _CHINESE_BLANK_FILL_RE.search(text):
        return True
    # 含强代码结构特征（含 XML/HTML 闭合标签、SQL、Java/Python 定义、大括号代码块）时视为代码
    if _STRONG_CODE_STRUCTURE_RE.search(text):
        # 特殊情形：无换行且只是用中文叙述提及了 EL `${...}` 或少量符号（汉字密集且含中文句号/分号）
        if "\n" not in text:
            cjk_cnt = len(_CJK_CHAR_RE.findall(text))
            if cjk_cnt >= 10 and ("；" in text or "。" in text) and not re.match(
                r"^\s*(?:import|public|class|def|SELECT|CREATE|ALTER|INSERT|UPDATE|DELETE|<)",
                text,
                flags=re.IGNORECASE,
            ):
                return True
        return False
    # 无强代码结构特征时，含明显中文叙述（单行或 <br> 展开的多行中文要点）均跳过围栏
    cjk_cnt = len(_CJK_CHAR_RE.findall(text))
    return cjk_cnt >= 6 or ("；" in text) or ("。" in text)


def ensure_fenced_code_answer(answer: str, *, force: bool = False) -> str:
    """把编码题的裸代码参考答案统一包进 Markdown 代码围栏（幂等）；默认对中文分空/设计要点保持普通段落。

    当 `force=True`（由解析器显式判定为可执行源码）时跳过中文散文启发式，直接按语言探测包裹代码围栏；
    若文本自身已包含任何独立三反引号围栏行，均原样返回以防嵌套破坏 Markdown 渲染。
    """
    text = (answer or "").strip()
    if not text or _FENCED_BLOCK_START_RE.search(text):
        return text
    if not force and _looks_like_chinese_prose_answer(text):
        return text
    if re.search(r"\b(?:import\s+java\.|public\s+class\b|System\.out\b|implements\s+\w+)", text):
        language = "java"
    elif re.search(r"^\s*(?:def\s+\w+\(|import\s+\w+|print\()", text, flags=re.M):
        language = "python"
    elif re.search(r"\b(?:SELECT\s+.+\s+FROM\b|CREATE\s+TABLE\b|ALTER\s+TABLE\b|INSERT\s+INTO\b|DELETE\s+FROM\b)", text, flags=re.IGNORECASE):
        language = "sql"
    elif re.search(r"<\s*(?:html|form|table|jsp:|c:|%|web-app|/[a-zA-Z][\w:-]*\s*>)", text, flags=re.IGNORECASE):
        language = "html"
    else:
        language = ""
    return f"```{language}\n{text}\n```"


_LLM_DEDUPE_PROMPT = """你是题库去重判定器。下面给你一条【待导入题目】和若干条【已有题目】——它们与待导入题目在字面上最接近，但未达到自动合并阈值。请严格判断待导入题目是否与其中某一条是「同一道原题」。

核心原则：严守“宁漏不误杀”，宁可保留两道相近题，也绝不误合并不同题；不确定时一律判 `false`。

仅当满足以下全部条件时，才判为同一道题 (`duplicate: true`)：
- 两题本质上是同一道原题在不同文件/重解析中的排版或轻度措辞漂移（例如 OCR 差异、标点/空格/题号/分值标注/样例提示语增删、个别同义词或语序微调）；
- 核心考查对象、限定范围、关键术语/类/接口/方法/事件与条件完全等价；
- 选择题：选项集合高度一致且正确选项所指内容一致（不能只看选项字母 A/B/C/D 相同）；编程/解答题：题意、输入输出要求与样例实质相同；
- 注意：若其中一方的参考答案为 `(空)`，仅表示该来源缺失答案，不算答案冲突——只要题干与选项实质为同一道原题，仍判为同一道题。

出现以下任意情况，一律判为不同题 (`duplicate: false`)：
- 数字、变量、关键字、API/类/接口/对象名、限定条件或正反断言不同（如 10BASE-2 与 10BASE-5、一台计算机与两台计算机、不同 API 类名与内置对象名）；
- 考查范围、粒度或侧重点不同（如一题泛指某机制/概念定义，另一题特指具体类名、具体对象列表或具体生命周期事件/方法）；
- 选项集合差异明显或正确选项内容不同；
- 只是同一知识点下的两道相近练习题。

只输出一段 JSON，不要 markdown 围栏：
{"duplicate": true, "match_index": 1}
或
{"duplicate": false, "match_index": null}
match_index 是【已有题目】的编号（从 1 开始）；duplicate 为 false 时 match_index 写 null。"""

_LLM_DEDUPE_BATCH_PROMPT = """你是题库批量去重判定器。下面给你多组待判定案例（每组含 `case_id`、一条【待导入题目】与若干条【已有题目】）。
请严守“宁漏不误杀”原则，对每组严格判断【待导入题目】是否与某一条【已有题目】为「同一道原题」；不确定时一律判 `false`。

判为同一道题 (`duplicate: true`)：必须是同一道原题的排版/标点/题号/分值/样例提示语或极轻度措辞漂移，核心考查对象、限定范围、具体类/接口/对象/事件、选项集合与正确选项所指内容完全等价（若其中一方参考答案为 `(空)` 仅表示缺失答案，不算答案冲突，题干与选项实质为同一道原题仍判同一道题）。
判为不同题 (`duplicate: false`)：数字/变量/关键字/API/类/对象名/条件/正反断言不同；考查粒度或范围不同（如泛指机制 vs 特指具体类名、对象列表或生命周期事件）；选择题正确选项内容不同（禁止只看字母相同）或选项集合差异明显；仅同知识点下的另一道相近题。

只输出纯 JSON 数组（不要 markdown 围栏），长度与输入组数一致，每项格式：
{"case_id": 0, "duplicate": true, "match_index": 1}
或
{"case_id": 0, "duplicate": false, "match_index": null}
match_index 为该组【已有题目】编号（1-based）；duplicate 为 false 时写 null。"""

_LLM_DEDUPE_TIMEOUT_SECONDS = 30.0
_LLM_DEDUPE_BATCH_MIN_CASES = 3
_LLM_DEDUPE_BATCH_SIZE = 6
_LLM_DEDUPE_BATCH_MAX_CHARS = 10000


def _format_dedupe_block(
    label: str,
    *,
    question_type: str | None,
    question: str | None,
    options: Any,
    correct_answer: str | None,
) -> str:
    from services.practice.question_similarity import resolve_objective_answer_display

    is_coding = str(question_type or "").strip().lower() == "coding"
    q_limit = 1200 if is_coding else 800
    opt_limit = 300 if is_coding else 200
    ans_limit = 800 if is_coding else 400
    lines = [label, f"题型: {question_type or ''}", "题干:", (question or "")[:q_limit]]
    if isinstance(options, dict) and options:
        lines.append("选项:")
        for key in sorted(options, key=str):
            lines.append(f"{key}. {str(options[key])[:opt_limit]}")
    elif options:
        lines.append(f"选项: {str(options)[:opt_limit * 2]}")
    else:
        lines.append("选项: 无")
    answer = (correct_answer or "").strip()
    lines.append("参考答案:")
    if answer:
        resolved_display = resolve_objective_answer_display(question_type, options, answer)
        if resolved_display and resolved_display.casefold() != answer.casefold():
            lines.append(f"{answer[:ans_limit]}（对应选项内容：{resolved_display[:opt_limit]}）")
        else:
            lines.append(answer[:ans_limit])
    else:
        lines.append("(空)")
    return "\n".join(lines)


def _passes_post_llm_dedupe_guard(
    item_view: dict[str, Any],
    cand_view: dict[str, Any],
) -> bool:
    """LLM 裁决返回 duplicate=true 后的客观题答案/选项兼容性硬复核，防止模型误合并冲突题目。"""
    from services.practice.question_similarity import (
        DedupeCandidate,
        are_objective_answers_compatible,
    )

    item_cand = DedupeCandidate.build(
        question_type=item_view.get("question_type"),
        question=item_view.get("question"),
        options=item_view.get("options"),
        correct_answer=item_view.get("correct_answer"),
    )
    cand_cand = DedupeCandidate.build(
        question_type=cand_view.get("question_type"),
        question=cand_view.get("question"),
        options=cand_view.get("options"),
        correct_answer=cand_view.get("correct_answer"),
    )
    return are_objective_answers_compatible(item_cand, cand_cand)


async def _llm_adjudicate_duplicates_batch(
    cases: list[tuple[int, dict[str, Any], list[dict[str, Any]]]],
    *,
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[dict[int, int | None], bool]:
    """对 >=3 道灰区题按双上限（6 题 / 10000 字符）微批裁决；批失败先释放锁再并发逐题 LLM 回退（绝不降级规则）。"""
    from libs.text_utils import parse_llm_json

    if not cases:
        return {}, True

    # 按 batch_size 和 max_batch_chars 双上限切分微批
    formatted_cases: list[tuple[int, dict[str, Any], list[dict[str, Any]], str]] = []
    for s_idx, view, cand_views in cases:
        parts = [
            f"=== CASE case_id={s_idx} ===",
            _format_dedupe_block(
                "【待导入题目】",
                question_type=view.get("question_type"),
                question=view.get("question"),
                options=view.get("options"),
                correct_answer=view.get("correct_answer"),
            ),
        ]
        for ci, cand in enumerate(cand_views, start=1):
            parts.append(
                _format_dedupe_block(
                    f"【已有题目 {ci}】",
                    question_type=cand.get("question_type"),
                    question=cand.get("question"),
                    options=cand.get("options"),
                    correct_answer=cand.get("correct_answer"),
                )
            )
        formatted_cases.append((s_idx, view, cand_views, "\n\n".join(parts)))

    batches: list[list[tuple[int, dict[str, Any], list[dict[str, Any]], str]]] = []
    cur_batch: list[tuple[int, dict[str, Any], list[dict[str, Any]], str]] = []
    cur_chars = 0
    for entry in formatted_cases:
        elen = len(entry[3])
        if cur_batch and (
            len(cur_batch) >= _LLM_DEDUPE_BATCH_SIZE
            or cur_chars + elen > _LLM_DEDUPE_BATCH_MAX_CHARS
        ):
            batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append(entry)
        cur_chars += elen
    if cur_batch:
        batches.append(cur_batch)

    async def _run_one_batch(
        batch: list[tuple[int, dict[str, Any], list[dict[str, Any]], str]],
    ) -> tuple[dict[int, int | None], bool]:
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Import job cancelled during batch dedupe")
        user_msg = "\n\n".join(x[3] for x in batch) + "\n\n请逐组判断并只输出 JSON 数组。"
        batch_ok = False
        batch_map: dict[int, int | None] = {}
        try:
            # 仅在单次 LLM 调用期间持锁，退出后再决定是否回退逐题调用以杜绝死锁
            if semaphore is not None:
                async with semaphore:
                    raw, _ = await asyncio.wait_for(
                        client.chat(_LLM_DEDUPE_BATCH_PROMPT, user_msg, temperature=0.0),
                        timeout=_LLM_DEDUPE_TIMEOUT_SECONDS * 2,
                    )
            else:
                raw, _ = await asyncio.wait_for(
                    client.chat(_LLM_DEDUPE_BATCH_PROMPT, user_msg, temperature=0.0),
                    timeout=_LLM_DEDUPE_TIMEOUT_SECONDS * 2,
                )
            parsed = parse_llm_json(raw) if isinstance(raw, str) else None
            if isinstance(parsed, list) and len(parsed) == len(batch):
                case_by_id = {x[0]: (x[1], x[2]) for x in batch}
                valid_all = True
                for entry_obj in parsed:
                    if not isinstance(entry_obj, dict) or not isinstance(entry_obj.get("duplicate"), bool):
                        valid_all = False
                        break
                    cid = entry_obj.get("case_id")
                    if not isinstance(cid, int) or isinstance(cid, bool) or cid not in case_by_id:
                        valid_all = False
                        break
                    item_view, cand_views = case_by_id[cid]
                    if not entry_obj["duplicate"]:
                        batch_map[cid] = None
                    else:
                        raw_idx = entry_obj.get("match_index")
                        if (
                            isinstance(raw_idx, bool)
                            or not isinstance(raw_idx, int)
                            or not (1 <= raw_idx <= len(cand_views))
                        ):
                            valid_all = False
                            break
                        picked_idx = raw_idx - 1
                        if not _passes_post_llm_dedupe_guard(item_view, cand_views[picked_idx]):
                            logger.warning(
                                "LLM batch dedupe rejected case_id=%s match_index=%s due to objective answer/option conflict",
                                cid,
                                raw_idx,
                            )
                            batch_map[cid] = None
                        else:
                            batch_map[cid] = picked_idx
                if valid_all and len(batch_map) == len(batch):
                    batch_ok = True
        except (ImportJobCancelledError, LLMUnavailableError):
            raise
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                logger.warning("LLM batch dedupe aborted on fatal error: %s", fatal_msg)
                raise LLMUnavailableError(fatal_msg) from exc
            logger.warning("LLM batch dedupe failed (%s), falling back to per-item LLM", type(exc).__name__)

        if batch_ok:
            return batch_map, True

        # 已退出 semaphore 锁，并发回退为逐题 LLM 裁决（仍受 semaphore 限流，绝不降级规则）
        async def _fallback_single(
            s_idx: int,
            view: dict[str, Any],
            cand_views: list[dict[str, Any]],
        ) -> tuple[int, int | None, bool]:
            if is_cancelled is not None and is_cancelled():
                raise ImportJobCancelledError("Import job cancelled during dedupe fallback")
            res_idx, ok = await _llm_adjudicate_duplicate_with_status(
                item_question_type=view.get("question_type"),
                item_question=view.get("question"),
                item_options=view.get("options"),
                item_correct_answer=view.get("correct_answer"),
                candidates=cand_views,
                semaphore=semaphore,
                client=client,
            )
            return s_idx, res_idx, ok

        single_tasks = [
            asyncio.create_task(_fallback_single(x[0], x[1], x[2]))
            for x in batch
        ]
        try:
            single_outcomes = await asyncio.gather(*single_tasks)
        except BaseException:
            for t in single_tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*single_tasks, return_exceptions=True)
            raise
        out_map: dict[int, int | None] = {}
        all_ok = True
        for s_idx, res_idx, ok in single_outcomes:
            out_map[s_idx] = res_idx
            if not ok:
                all_ok = False
        return out_map, all_ok

    batch_tasks = [asyncio.create_task(_run_one_batch(b)) for b in batches]
    try:
        batch_outcomes = await asyncio.gather(*batch_tasks)
    except BaseException:
        for t in batch_tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*batch_tasks, return_exceptions=True)
        raise

    merged: dict[int, int | None] = {}
    overall_ok = True
    for bmap, bok in batch_outcomes:
        merged.update(bmap)
        if not bok:
            overall_ok = False
    return merged, overall_ok


async def _run_step2_gray_dedupe(
    *,
    near_by_sidx: dict[int, list[tuple[int, float]]],
    get_target_view: Callable[[int], dict[str, Any]],
    get_candidate_views: Callable[[list[tuple[int, float]]], list[dict[str, Any]]],
    use_default_adjudicator: bool,
    dedupe_sem: asyncio.Semaphore,
    fast_client: Any | None,
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[dict[int, int | None], bool]:
    """公共 Step 2 灰区并发裁决：>=3 题且未 monkeypatch 时走微批，1~2 题走并发单题通道。"""
    if not near_by_sidx:
        return {}, True

    if use_default_adjudicator and len(near_by_sidx) >= _LLM_DEDUPE_BATCH_MIN_CASES:
        cases = [
            (s_idx, get_target_view(s_idx), get_candidate_views(near_list))
            for s_idx, near_list in near_by_sidx.items()
        ]
        return await _llm_adjudicate_duplicates_batch(
            cases,
            semaphore=dedupe_sem,
            client=fast_client,
            is_cancelled=is_cancelled,
        )

    async def _adjudicate_one(
        target_sidx: int,
        near_list: list[tuple[int, float]],
    ) -> tuple[int, int | None, bool]:
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Import job cancelled during gray dedupe")
        view = get_target_view(target_sidx)
        cand_views = get_candidate_views(near_list)
        if use_default_adjudicator:
            res_idx, ok = await _llm_adjudicate_duplicate_with_status(
                item_question_type=view.get("question_type"),
                item_question=view.get("question"),
                item_options=view.get("options"),
                item_correct_answer=view.get("correct_answer"),
                candidates=cand_views,
                semaphore=dedupe_sem,
                client=fast_client,
            )
            return target_sidx, res_idx, ok
        try:
            res_idx = await _llm_adjudicate_duplicate(
                item_question_type=view.get("question_type"),
                item_question=view.get("question"),
                item_options=view.get("options"),
                item_correct_answer=view.get("correct_answer"),
                candidates=cand_views,
                semaphore=dedupe_sem,
                client=fast_client,
            )
            return target_sidx, res_idx, True
        except (ImportJobCancelledError, LLMUnavailableError):
            raise
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, fast_client)
            if fatal:
                raise LLMUnavailableError(fatal_msg) from exc
            return target_sidx, None, False

    adjudicate_tasks = [
        asyncio.create_task(_adjudicate_one(s_idx, near_list))
        for s_idx, near_list in near_by_sidx.items()
    ]
    try:
        outcomes = await asyncio.gather(*adjudicate_tasks)
    except BaseException:
        for t in adjudicate_tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*adjudicate_tasks, return_exceptions=True)
        raise

    picked: dict[int, int | None] = {}
    all_ok = True
    for target_sidx, res_idx, ok in outcomes:
        picked[target_sidx] = res_idx
        if not ok:
            all_ok = False
    return picked, all_ok


async def _llm_adjudicate_duplicate_with_status(
    *,
    item_question_type: str | None,
    item_question: str | None,
    item_options: Any,
    item_correct_answer: str | None,
    candidates: list[dict[str, Any]],
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
) -> tuple[int | None, bool]:
    """带状态返回的灰区去重 LLM 裁决：严格区分「明确判定不重复 (None, True)」与「调用失败/不可用 fail-open (None, False)」。"""
    if not candidates:
        return None, True
    if client is None:
        try:
            client = get_llm_client("fast")
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc)
            if fatal:
                raise LLMUnavailableError(fatal_msg) from exc
            logger.warning("LLM dedupe adjudication unavailable (no client)")
            return None, False
    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return None, False

    from libs.text_utils import parse_llm_json

    parts = [
        _format_dedupe_block(
            "【待导入题目】",
            question_type=item_question_type,
            question=item_question,
            options=item_options,
            correct_answer=item_correct_answer,
        )
    ]
    for i, cand in enumerate(candidates, start=1):
        parts.append(
            _format_dedupe_block(
                f"【已有题目 {i}】",
                question_type=cand.get("question_type"),
                question=cand.get("question"),
                options=cand.get("options"),
                correct_answer=cand.get("correct_answer"),
            )
        )
    parts.append("请判断，并只输出 JSON。")
    user_message = "\n\n".join(parts)

    try:
        if semaphore is not None:
            async with semaphore:
                raw, _ = await asyncio.wait_for(
                    client.chat(_LLM_DEDUPE_PROMPT, user_message, temperature=0.0),
                    timeout=_LLM_DEDUPE_TIMEOUT_SECONDS,
                )
        else:
            raw, _ = await asyncio.wait_for(
                client.chat(_LLM_DEDUPE_PROMPT, user_message, temperature=0.0),
                timeout=_LLM_DEDUPE_TIMEOUT_SECONDS,
            )
    except LLMUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001 - any non-fatal failure means "cannot adjudicate"
        fatal, fatal_msg = is_fatal_llm_error(exc, client)
        if fatal:
            logger.warning("LLM dedupe adjudication aborted on fatal error: %s", fatal_msg)
            raise LLMUnavailableError(fatal_msg) from exc
        logger.warning("LLM dedupe adjudication call failed: %s", type(exc).__name__)
        return None, False

    parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("duplicate"), bool):
        return None, False
    if not parsed["duplicate"]:
        return None, True
    raw_index = parsed.get("match_index")
    try:
        match_index = int(raw_index)
    except (TypeError, ValueError):
        return None, False
    if isinstance(raw_index, bool) or not (1 <= match_index <= len(candidates)):
        return None, False
    picked_idx = match_index - 1
    item_view = {
        "question_type": item_question_type,
        "question": item_question,
        "options": item_options,
        "correct_answer": item_correct_answer,
    }
    if not _passes_post_llm_dedupe_guard(item_view, candidates[picked_idx]):
        logger.warning(
            "LLM dedupe rejected match_index=%s due to objective answer/option conflict",
            match_index,
        )
        return None, True
    return picked_idx, True


async def _llm_adjudicate_duplicate(
    *,
    item_question_type: str | None,
    item_question: str | None,
    item_options: Any,
    item_correct_answer: str | None,
    candidates: list[dict[str, Any]],
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
) -> int | None:
    """Let an LLM decide whether an unmatched item is one of the near candidates.

    ``candidates`` is a short list (already the most-similar ones) of dicts with
    ``question_type`` / ``question`` / ``options`` / ``correct_answer``.
    Returns the 0-based index of the candidate judged to be the same question,
    or None when the LLM says "different", cannot be reached, or answers
    anything unexpected (fail open towards importing the item as new).
    """
    idx, _ok = await _llm_adjudicate_duplicate_with_status(
        item_question_type=item_question_type,
        item_question=item_question,
        item_options=item_options,
        item_correct_answer=item_correct_answer,
        candidates=candidates,
        semaphore=semaphore,
        client=client,
    )
    return idx


_DEFAULT_LLM_ADJUDICATE_DUPLICATE = _llm_adjudicate_duplicate


_OBJECTIVE_REQUIRED_ANSWER_TYPES: frozenset[str] = frozenset(
    {"mc", "select_all", "tf", "fill_blank"}
)


def _normalize_single_item(
    raw: dict[str, Any],
    *,
    index: int,
    default_node_id: uuid.UUID | None,
    allow_missing_answer: bool = False,
) -> tuple[NormalizedImportItem | None, ImportParseFailure | None]:
    question = str(raw.get("question") or "").strip()
    snippet = question[:80]
    if len(question) < 2:
        return None, ImportParseFailure(index=index, reason="Question text is empty.", snippet=snippet)
    if len(question) > 5000:
        return None, ImportParseFailure(index=index, reason="Question text exceeds 5000 characters.", snippet=snippet)

    options = normalize_question_options(raw.get("options"))
    raw_answer = raw.get("correct_answer")
    answer = str(raw_answer).strip() if raw_answer is not None and str(raw_answer).strip() else None
    raw_expl = raw.get("explanation")
    explanation = str(raw_expl).strip() if raw_expl is not None and str(raw_expl).strip() else None

    qtype = _canonical_question_type(
        raw.get("question_type"),
        options=options,
        answer=answer,
        question=question,
    )

    # 容错：若 LLM 把无选项的填空题误标为 mc / select_all，自动归类为 fill_blank 避免误报错丢题；
    # 但若答案明显是选择题选项字母组合（如 "B" / "A,B,D"），严禁静默改为 fill_blank，必须显式报错暴露。
    if qtype in {"mc", "select_all"} and (not options or len(options) < 2):
        looks_like_choice_letters = bool(
            answer and re.fullmatch(r"[A-Ha-h](?:[,，/;；、\s]*[A-Ha-h])*", answer.strip())
        )
        if (
            not options
            and not looks_like_choice_letters
            and re.search(r"_{2,}|（[\s\u3000]*）|\([\s\u3000]*\)", question)
        ):
            qtype = "fill_blank"

    if qtype == "mc":
        if not options or len(options) < 2:
            return None, ImportParseFailure(index=index, reason="Single-choice (mc) question requires at least 2 options.", snippet=snippet)
        if answer is None:
            if not allow_missing_answer:
                return None, ImportParseFailure(index=index, reason="Multiple-choice correct_answer must match an option key.", snippet=snippet)
        else:
            normalized_mc = normalize_mc_answer(answer, options)
            if not normalized_mc or normalized_mc not in options:
                return None, ImportParseFailure(index=index, reason="Multiple-choice correct_answer must match an option key.", snippet=snippet)
            answer = normalized_mc
    elif qtype == "select_all":
        if not options or len(options) < 2:
            return None, ImportParseFailure(index=index, reason="Select-all question requires at least 2 options.", snippet=snippet)
        if answer is None:
            if not allow_missing_answer:
                return None, ImportParseFailure(index=index, reason="Select-all question requires correct_answer.", snippet=snippet)
        else:
            normalized_select = normalize_select_all_answer(answer, options, min_labels=1)
            if not normalized_select:
                return None, ImportParseFailure(index=index, reason=f"Invalid select_all option key in '{answer}'.", snippet=snippet)
            answer = normalized_select
            # 仅含单个正确选项的多选题自动归类为单选题
            if "," not in normalized_select and normalized_select in options:
                qtype = "mc"
    elif qtype == "tf":
        if answer is None:
            if not allow_missing_answer:
                return None, ImportParseFailure(index=index, reason="True/false question requires True or False answer.", snippet=snippet)
        else:
            normalized_tf = normalize_tf_answer(answer)
            if normalized_tf not in {"True", "False"}:
                return None, ImportParseFailure(index=index, reason="True/false question requires True or False answer.", snippet=snippet)
            answer = normalized_tf
    elif qtype == "fill_blank":
        if answer is None and not allow_missing_answer:
            return None, ImportParseFailure(index=index, reason=f"{qtype} question requires correct_answer.", snippet=snippet)
    # short_answer（解答题）/ coding 允许 correct_answer 为空，入库后支持自评或后续补录
    raw_is_code = raw.get("is_code_answer")
    explicit_is_code: bool | None = raw_is_code if isinstance(raw_is_code, bool) else None
    if qtype == "coding" and answer:
        if explicit_is_code is False:
            # 显式标注为非可执行源码（中文设计要点/分空说明），跳过正则围栏包裹
            pass
        elif explicit_is_code is True:
            answer = ensure_fenced_code_answer(answer, force=True)
        else:
            answer = ensure_fenced_code_answer(answer)

    item_node_id = default_node_id
    explicit_node = default_node_id is not None
    if raw.get("content_node_id"):
        try:
            item_node_id = uuid.UUID(str(raw["content_node_id"]))
            explicit_node = True
        except (ValueError, TypeError):
            return None, ImportParseFailure(index=index, reason="Invalid content_node_id UUID.", snippet=snippet)

    item_section_id: uuid.UUID | None = None
    if raw.get("section_id"):
        try:
            item_section_id = uuid.UUID(str(raw["section_id"]))
        except (ValueError, TypeError):
            return None, ImportParseFailure(index=index, reason="Invalid section_id UUID.", snippet=snippet)

    raw_diff = raw.get("difficulty_layer")
    difficulty_provided = raw_diff is not None and str(raw_diff).strip() != ""
    from services.practice.source_policy import normalize_source_priority

    item_priority = normalize_source_priority(raw.get("source_priority"), source=SOURCE_IMPORTED)
    raw_qno = raw.get("question_no")
    cleaned_qno = str(raw_qno).strip() if raw_qno is not None and str(raw_qno).strip() else None

    raw_chapter = raw.get("chapter_hint") or raw.get("chapter")
    cleaned_chapter: str | None = None
    if raw_chapter is not None and str(raw_chapter).strip():
        cand_ch = str(raw_chapter).strip()
        from services.import_center.chapter_alignment import is_question_type_group_heading

        if not is_question_type_group_heading(cand_ch):
            cleaned_chapter = cand_ch

    return (
        NormalizedImportItem(
            index=index,
            question_type=qtype,
            question=question,
            options=options,
            correct_answer=answer,
            explanation=explanation,
            knowledge_points=_parse_knowledge_points(raw.get("knowledge_points")),
            difficulty_layer=_parse_difficulty_layer(raw_diff),
            content_node_id=item_node_id,
            dedupe_key=_build_safe_dedupe_key(question),
            explicit_node=explicit_node,
            answer_provided=bool(answer),
            explanation_provided=bool(explanation),
            difficulty_provided=difficulty_provided,
            source_priority=item_priority,
            question_no=cleaned_qno,
            section_id=item_section_id,
            chapter_hint=cleaned_chapter,
            is_code_answer=explicit_is_code,
        ),
        None,
    )


def _build_preview_items(items: list[NormalizedImportItem]) -> list[dict[str, Any]]:
    return [
        {
            "index": item.index,
            "question_no": item.question_no,
            "question_type": item.question_type,
            "question": item.question,
            "options": item.options,
            "correct_answer": item.correct_answer,
            "explanation": item.explanation,
            "has_explanation": bool(item.explanation),
            "missing_answer": not bool(item.correct_answer),
            "knowledge_points": item.knowledge_points,
            "difficulty_layer": item.difficulty_layer,
            "chapter_hint": item.chapter_hint,
            "is_code_answer": item.is_code_answer,
        }
        for item in items
    ]


def _detect_format(raw_text: str, requested_format: str) -> str:
    if requested_format in {"json", "csv", "text"}:
        return requested_format
    stripped = raw_text.lstrip()
    if stripped.startswith("[") or stripped.startswith("{"):
        return "json"
    first_line = stripped.splitlines()[0] if stripped else ""
    if "," in first_line:
        cols = {c.strip().lower() for c in first_line.split(",")}
        known = {alias.lower() for aliases in _CSV_HEADER_ALIASES.values() for alias in aliases}
        if cols & known and len(cols) >= 2:
            return "csv"
    return "text"


@dataclass(frozen=True)
class _ExistingDedupeSnapshot:
    """课程既有未归档题目的只读去重快照，供波次并发干跑与入库复用。"""

    keys: frozenset[str]
    by_key: Mapping[str, uuid.UUID]
    similarity_ids: tuple[uuid.UUID, ...]
    similarity_candidates: tuple[Any, ...]
    similarity_raw: tuple[dict[str, Any], ...]
    content_fingerprint: str = ""


@dataclass(frozen=True)
class CandidateDedupeResult:
    """预览阶段跨文件 + 对库预去重结果（保留原始元数据并附带下标映射）。"""

    items: list[dict[str, Any]]
    skipped_duplicates: int
    llm_adjudicated: bool
    old_to_new_index: dict[int, int]
    warnings: tuple[str, ...] = ()


def empty_dedupe_snapshot() -> _ExistingDedupeSnapshot:
    """构造空去重快照（新建独立题集或无目标作用域干跑时使用，满足 db=None 契约）。"""
    return _ExistingDedupeSnapshot(
        keys=frozenset(),
        by_key={},
        similarity_ids=(),
        similarity_candidates=(),
        similarity_raw=(),
        content_fingerprint="",
    )


async def load_existing_dedupe_snapshot(
    db: AsyncSession,
    course_id: uuid.UUID | None = None,
    *,
    problem_set_id: uuid.UUID | None = None,
) -> _ExistingDedupeSnapshot:
    """在单次短只读查询中加载目标题集或课程既有题目去重快照与内容指纹。"""
    from services.practice.question_similarity import DedupeCandidate

    if problem_set_id is None and course_id is None:
        return empty_dedupe_snapshot()

    scope_cond = (
        PracticeProblem.problem_set_id == problem_set_id
        if problem_set_id is not None
        else PracticeProblem.course_id == course_id
    )
    existing_rows = (
        await db.execute(
            select(
                PracticeProblem.id,
                PracticeProblem.question_type,
                PracticeProblem.question,
                PracticeProblem.options,
                PracticeProblem.correct_answer,
            ).where(
                scope_cond,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).all()

    keys: set[str] = set()
    by_key: dict[str, uuid.UUID] = {}
    sim_ids: list[uuid.UUID] = []
    sim_cands: list[Any] = []
    sim_raw: list[dict[str, Any]] = []
    fp_rows: list[tuple[str, str, str, str, str]] = []
    for pid, q_type, q_text, q_options, q_answer in existing_rows:
        opts_canon = (
            json.dumps(q_options, sort_keys=True, ensure_ascii=False)
            if q_options is not None
            else ""
        )
        fp_rows.append(
            (
                str(pid),
                str(q_type or ""),
                str(q_text or ""),
                opts_canon,
                str(q_answer or ""),
            )
        )
        if not q_text:
            continue
        k = _build_safe_dedupe_key(q_text)
        if k:
            keys.add(k)
            by_key.setdefault(k, pid)
        sim_ids.append(pid)
        sim_cands.append(
            DedupeCandidate.build(
                question_type=q_type,
                question=q_text,
                options=q_options,
                correct_answer=q_answer,
            )
        )
        sim_raw.append(
            {
                "question_type": q_type,
                "question": q_text,
                "options": q_options,
                "correct_answer": q_answer,
            }
        )

    fp_rows.sort(key=lambda r: r[0])
    digest = hashlib.sha256()
    for row_tuple in fp_rows:
        digest.update(json.dumps(row_tuple, ensure_ascii=False).encode("utf-8"))
        digest.update(b"\n")

    return _ExistingDedupeSnapshot(
        keys=frozenset(keys),
        by_key=MappingProxyType(by_key),
        similarity_ids=tuple(sim_ids),
        similarity_candidates=tuple(sim_cands),
        similarity_raw=tuple(sim_raw),
        content_fingerprint=digest.hexdigest(),
    )


def _merge_complementary_problem_fields(
    target: dict[str, Any],
    duplicate: dict[str, Any],
) -> None:
    """将后到重复题携带的互补元数据非破坏性地补齐到保留项（绝不覆写 target 已有非空字段）。"""
    for field_name in ("chapter_hint", "sub_group", "section_type"):
        if not str(target.get(field_name) or "").strip():
            dup_val = duplicate.get(field_name)
            if dup_val is not None and str(dup_val).strip():
                target[field_name] = dup_val

    target_qno = str(target.get("question_no") or "").strip()
    dup_qno = str(duplicate.get("question_no") or "").strip()
    if (not target_qno or bool(target.get("_question_no_inferred"))) and dup_qno and not bool(
        duplicate.get("_question_no_inferred")
    ):
        target["question_no"] = dup_qno
        target.pop("_question_no_inferred", None)

    target_opts = normalize_question_options(target.get("options"))
    if not target_opts:
        dup_opts = normalize_question_options(duplicate.get("options"))
        if dup_opts:
            target["options"] = dup_opts
            target_opts = dup_opts

    target_ans = str(target.get("correct_answer") or "").strip()
    dup_ans = str(duplicate.get("correct_answer") or "").strip()
    if not target_ans and dup_ans:
        target_qtype = _canonical_question_type(
            target.get("question_type"),
            options=target_opts,
            answer=None,
            question=str(target.get("question") or ""),
        )
        can_copy_answer = True
        if target_qtype == "mc" and target_opts:
            norm_mc = normalize_mc_answer(dup_ans, target_opts)
            can_copy_answer = norm_mc is not None and norm_mc in target_opts
        elif target_qtype == "select_all" and target_opts:
            can_copy_answer = bool(normalize_select_all_answer(dup_ans, target_opts, min_labels=1))
        if can_copy_answer:
            target["correct_answer"] = dup_ans
            dup_is_code = duplicate.get("is_code_answer")
            if isinstance(dup_is_code, bool):
                target["is_code_answer"] = dup_is_code
            else:
                target.pop("is_code_answer", None)
            if not target.get("_qa_match_strategy") and duplicate.get("_qa_match_strategy"):
                target["_qa_match_strategy"] = duplicate["_qa_match_strategy"]

    if not str(target.get("explanation") or "").strip():
        dup_exp = str(duplicate.get("explanation") or "").strip()
        if dup_exp:
            target["explanation"] = dup_exp

    target_kps = target.get("knowledge_points")
    dup_kps = duplicate.get("knowledge_points")
    if (not isinstance(target_kps, list) or not target_kps) and isinstance(dup_kps, list) and dup_kps:
        target["knowledge_points"] = list(dup_kps)


async def deduplicate_candidate_problems(
    items: list[dict[str, Any]],
    *,
    existing_snapshot: _ExistingDedupeSnapshot | None = None,
    skip_llm_dedupe: bool = False,
    llm_concurrency: int | None = None,
    llm_semaphore: asyncio.Semaphore | None = None,
    raise_on_fatal_llm: bool = False,
) -> CandidateDedupeResult:
    """对多文件汇总后的候选题目字典执行跨文件 + 对库预去重，保留全部元数据并做互补字段合并。"""
    if not items:
        return CandidateDedupeResult(
            items=[],
            skipped_duplicates=0,
            llm_adjudicated=not skip_llm_dedupe,
            old_to_new_index={},
        )

    from services.practice.question_similarity import (
        DedupeCandidate,
        LLM_ADJUDICATION_FLOOR,
        LLM_ADJUDICATION_TOP_K,
        SimilarityIndex,
        is_exact_stem_duplicate_compatible,
        top_similar_candidates,
    )

    existing_keys: frozenset[str] = existing_snapshot.keys if existing_snapshot is not None else frozenset()
    existing_similarity_candidates: list[Any] = (
        list(existing_snapshot.similarity_candidates) if existing_snapshot is not None else []
    )
    existing_similarity_raw: list[dict[str, Any]] = (
        list(existing_snapshot.similarity_raw) if existing_snapshot is not None else []
    )
    existing_indices_by_key: dict[str, list[int]] = {}
    for e_idx, raw_existing in enumerate(existing_similarity_raw):
        eq_text = str(raw_existing.get("question") or "").strip()
        ek = _build_safe_dedupe_key(eq_text) if eq_text else ""
        if ek:
            existing_indices_by_key.setdefault(ek, []).append(e_idx)

    # Step 1 & Step 2 纯 CPU 预筛整块卸载至线程，避免阻塞异步事件循环；使用 SimilarityIndex 消除列表切片拷贝
    def _prescreen_cpu():
        existing_index = SimilarityIndex(existing_similarity_candidates)
        survivor_index = SimilarityIndex()
        _survivors: list[dict[str, Any]] = []
        _survivor_views: list[dict[str, Any]] = []
        _survivor_cands: list[Any] = []
        _survivor_orig_indices: list[int] = []
        _aliases_by_sidx: dict[int, list[tuple[int, dict[str, Any]]]] = {}
        _seen_survivors_by_key: dict[str, list[int]] = {}
        _skipped = 0

        for orig_idx, raw_entry in enumerate(items):
            entry = dict(raw_entry)
            q_text = str(entry.get("question") or "").strip()
            dedupe_key = _build_safe_dedupe_key(q_text) if q_text else ""
            norm_opts = normalize_question_options(entry.get("options"))
            raw_ans = entry.get("correct_answer")
            ans_str = str(raw_ans).strip() if raw_ans is not None and str(raw_ans).strip() else None
            norm_qtype = _canonical_question_type(
                entry.get("question_type"),
                options=norm_opts,
                answer=ans_str,
                question=q_text,
            )
            candidate = DedupeCandidate.build(
                question_type=norm_qtype,
                question=q_text,
                options=norm_opts,
                correct_answer=ans_str,
            )

            if dedupe_key:
                if dedupe_key in existing_keys:
                    matched_existing_indices = existing_indices_by_key.get(dedupe_key)
                    if not matched_existing_indices or any(
                        is_exact_stem_duplicate_compatible(candidate, existing_similarity_candidates[e_idx])
                        for e_idx in matched_existing_indices
                    ):
                        _skipped += 1
                        continue
                prior_same_key = _seen_survivors_by_key.get(dedupe_key)
                if prior_same_key:
                    matched_sidx = next(
                        (
                            prev_sidx
                            for prev_sidx in prior_same_key
                            if is_exact_stem_duplicate_compatible(candidate, _survivor_cands[prev_sidx])
                        ),
                        None,
                    )
                    if matched_sidx is not None:
                        _skipped += 1
                        _aliases_by_sidx.setdefault(matched_sidx, []).append((orig_idx, entry))
                        continue

            if existing_index.find_similar(candidate) is not None:
                _skipped += 1
                continue
            similar_survivor = survivor_index.find_similar(candidate)
            if similar_survivor is not None:
                _skipped += 1
                _aliases_by_sidx.setdefault(similar_survivor, []).append((orig_idx, entry))
                continue

            s_idx = len(_survivors)
            _survivors.append(entry)
            _survivor_views.append(
                {
                    "question_type": norm_qtype,
                    "question": q_text,
                    "options": norm_opts,
                    "correct_answer": ans_str,
                }
            )
            _survivor_cands.append(candidate)
            survivor_index.add(candidate)
            _survivor_orig_indices.append(orig_idx)
            if dedupe_key:
                _seen_survivors_by_key.setdefault(dedupe_key, []).append(s_idx)

        _near_by_sidx: dict[int, list[tuple[int, float]]] = {}
        if not skip_llm_dedupe and _survivors:
            combined_index = SimilarityIndex(existing_similarity_candidates)
            base_n = len(existing_similarity_candidates)
            for s_idx, cand in enumerate(_survivor_cands):
                near = combined_index.top_candidates(
                    cand,
                    limit=LLM_ADJUDICATION_TOP_K,
                    floor=LLM_ADJUDICATION_FLOOR,
                    max_index=base_n + s_idx,
                )
                if near:
                    _near_by_sidx[s_idx] = near
                combined_index.add(cand)

        return (
            _survivors,
            _survivor_views,
            _survivor_cands,
            _survivor_orig_indices,
            _aliases_by_sidx,
            _skipped,
            _near_by_sidx,
        )

    (
        survivors,
        survivor_views,
        survivor_cands,
        survivor_orig_indices,
        aliases_by_sidx,
        skipped_duplicates,
        near_by_sidx,
    ) = await asyncio.to_thread(_prescreen_cpu)

    # Step 2：并发灰区预判（严格追踪每次裁决 ok 状态，任何超时/异常/坏 JSON 均置 all_llm_calls_ok=False）
    n_existing = len(existing_similarity_candidates)
    pass2_picked: dict[int, int | None] = {}
    dedupe_sem = (
        llm_semaphore
        if llm_semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(llm_concurrency))
    )
    fast_client: Any | None = None
    can_llm_adjudicate = False
    all_llm_calls_ok = True
    dedupe_warnings: list[str] = []
    use_default_adjudicator = _llm_adjudicate_duplicate is _DEFAULT_LLM_ADJUDICATE_DUPLICATE

    async def _adjudicate_checked(
        view: dict[str, Any],
        cand_views: list[dict[str, Any]],
    ) -> tuple[int | None, bool]:
        if use_default_adjudicator:
            return await _llm_adjudicate_duplicate_with_status(
                item_question_type=view["question_type"],
                item_question=view["question"],
                item_options=view["options"],
                item_correct_answer=view["correct_answer"],
                candidates=cand_views,
                semaphore=dedupe_sem,
                client=fast_client,
            )
        try:
            res = await _llm_adjudicate_duplicate(
                item_question_type=view["question_type"],
                item_question=view["question"],
                item_options=view["options"],
                item_correct_answer=view["correct_answer"],
                candidates=cand_views,
                semaphore=dedupe_sem,
                client=fast_client,
            )
            return res, True
        except (ImportJobCancelledError, LLMUnavailableError):
            raise
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, fast_client)
            if fatal:
                raise LLMUnavailableError(fatal_msg) from exc
            return None, False

    if not skip_llm_dedupe and survivors:
        if near_by_sidx:
            if use_default_adjudicator:
                try:
                    cand_client = get_llm_client("fast")
                    if not (
                        getattr(cand_client, "provider_name", None) == "mock"
                        or cand_client.__class__.__name__.startswith("Mock")
                    ):
                        fast_client = cand_client
                        can_llm_adjudicate = True
                except Exception as exc:
                    fatal, fatal_msg = is_fatal_llm_error(exc)
                    if fatal:
                        if raise_on_fatal_llm:
                            raise LLMUnavailableError(fatal_msg) from exc
                        dedupe_warnings.append(f"llm_dedupe_fatal:{fatal_msg}")
                        all_llm_calls_ok = False
                    else:
                        logger.warning("LLM preview dedupe adjudication unavailable (no client)")
            else:
                can_llm_adjudicate = True

        if can_llm_adjudicate and near_by_sidx:
            try:
                pass2_picked, step2_ok = await _run_step2_gray_dedupe(
                    near_by_sidx=near_by_sidx,
                    get_target_view=lambda idx: survivor_views[idx],
                    get_candidate_views=lambda near_list: [
                        existing_similarity_raw[pool_index]
                        if pool_index < n_existing
                        else survivor_views[pool_index - n_existing]
                        for pool_index, _score in near_list
                    ],
                    use_default_adjudicator=use_default_adjudicator,
                    dedupe_sem=dedupe_sem,
                    fast_client=fast_client,
                )
                if not step2_ok:
                    all_llm_calls_ok = False
            except LLMUnavailableError as exc:
                if raise_on_fatal_llm:
                    raise
                can_llm_adjudicate = False
                all_llm_calls_ok = False
                dedupe_warnings.append(f"llm_dedupe_fatal:{str(exc)[:160]}")

    # Step 3：严格按序决议 + 规范身份比对复核 + 互补字段合并 + 下标映射
    accepted: list[dict[str, Any]] = []
    accepted_views: list[dict[str, Any]] = []
    accepted_cands: list[Any] = []
    accepted_by_sidx: dict[int, int] = {}
    old_to_new_index: dict[int, int] = {}

    for s_idx, entry in enumerate(survivors):
        cand = survivor_cands[s_idx]
        near = near_by_sidx.get(s_idx)
        resolved_pool_index: int | None = None
        from_fresh = False

        if near and can_llm_adjudicate:
            picked = pass2_picked.get(s_idx)
            has_discarded_in_near = any(
                pool_index >= n_existing and (pool_index - n_existing) not in accepted_by_sidx
                for pool_index, _score in near
            )
            if has_discarded_in_near:
                pass2_surviving_canon: list[tuple[str, int]] = []
                for pool_index, _score in near:
                    if pool_index < n_existing:
                        pass2_surviving_canon.append(("existing", pool_index))
                    else:
                        prev_sidx = pool_index - n_existing
                        if prev_sidx in accepted_by_sidx:
                            pass2_surviving_canon.append(("accepted", accepted_by_sidx[prev_sidx]))

                live_pool = existing_similarity_candidates + accepted_cands
                fresh_near = top_similar_candidates(
                    cand,
                    live_pool,
                    limit=LLM_ADJUDICATION_TOP_K,
                    floor=LLM_ADJUDICATION_FLOOR,
                )
                fresh_canon: list[tuple[str, int]] = [
                    ("existing", pool_index)
                    if pool_index < n_existing
                    else ("accepted", pool_index - n_existing)
                    for pool_index, _score in fresh_near
                ]

                picked_discarded = False
                if picked is not None and 0 <= picked < len(near):
                    orig_pool_index = near[picked][0]
                    if (
                        orig_pool_index >= n_existing
                        and (orig_pool_index - n_existing) not in accepted_by_sidx
                    ):
                        picked_discarded = True

                if picked_discarded or fresh_canon != pass2_surviving_canon:
                    from_fresh = True
                    if fresh_near:
                        fresh_views = [
                            existing_similarity_raw[pool_index]
                            if pool_index < n_existing
                            else accepted_views[pool_index - n_existing]
                            for pool_index, _score in fresh_near
                        ]
                        try:
                            fresh_picked, fresh_ok = await _adjudicate_checked(
                                survivor_views[s_idx],
                                fresh_views,
                            )
                        except LLMUnavailableError as exc:
                            if raise_on_fatal_llm:
                                raise
                            can_llm_adjudicate = False
                            all_llm_calls_ok = False
                            dedupe_warnings.append(f"llm_dedupe_fatal:{str(exc)[:160]}")
                            fresh_picked, fresh_ok = None, False
                        if not fresh_ok:
                            all_llm_calls_ok = False
                        if fresh_picked is not None and 0 <= fresh_picked < len(fresh_near):
                            resolved_pool_index = fresh_near[fresh_picked][0]
                else:
                    if picked is not None and 0 <= picked < len(near):
                        resolved_pool_index = near[picked][0]
            else:
                if picked is not None and 0 <= picked < len(near):
                    resolved_pool_index = near[picked][0]

        if resolved_pool_index is not None:
            skipped_duplicates += 1
            if resolved_pool_index < n_existing:
                # 命中 DB 已有题：当前 survivor 及其挂载别名均丢弃，不记入 old_to_new_index
                continue
            acc_pos = (
                resolved_pool_index - n_existing
                if from_fresh
                else accepted_by_sidx[resolved_pool_index - n_existing]
            )
            _merge_complementary_problem_fields(accepted[acc_pos], entry)
            old_to_new_index[survivor_orig_indices[s_idx]] = acc_pos
            for alias_orig_idx, alias_item in aliases_by_sidx.get(s_idx, ()):
                _merge_complementary_problem_fields(accepted[acc_pos], alias_item)
                old_to_new_index[alias_orig_idx] = acc_pos
        else:
            acc_pos = len(accepted)
            accepted.append(entry)
            accepted_views.append(survivor_views[s_idx])
            accepted_cands.append(cand)
            accepted_by_sidx[s_idx] = acc_pos
            old_to_new_index[survivor_orig_indices[s_idx]] = acc_pos
            for alias_orig_idx, alias_item in aliases_by_sidx.get(s_idx, ()):
                _merge_complementary_problem_fields(accepted[acc_pos], alias_item)
                old_to_new_index[alias_orig_idx] = acc_pos

    llm_adjudicated = (not skip_llm_dedupe) and (
        (not near_by_sidx) or (can_llm_adjudicate and all_llm_calls_ok)
    )
    return CandidateDedupeResult(
        items=accepted,
        skipped_duplicates=skipped_duplicates,
        llm_adjudicated=llm_adjudicated,
        old_to_new_index=old_to_new_index,
        warnings=tuple(dict.fromkeys(dedupe_warnings)),
    )


async def _batch_tag_import_difficulties(
    items: list[NormalizedImportItem],
    *,
    semaphore: asyncio.Semaphore | None = None,
    max_concurrency: int | None = None,
    client: Any | None = None,
) -> None:
    """D15: 并发调用轻量 LLM 为未显式标注难度的导入题标记 1/2/3 级难度（无 LLM 或单批异常时静默保留 2）。"""
    if not items:
        return
    if client is None:
        client = get_llm_client("fast")
    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return

    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )
    chunk_size = 25
    chunks = [items[start : start + chunk_size] for start in range(0, len(items), chunk_size)]

    async def _tag_chunk(chunk: list[NormalizedImportItem]) -> None:
        payload = [
            {
                "id": str(it.index),
                "type": it.question_type,
                "question": it.question[:300],
            }
            for it in chunk
        ]
        prompt = (
            "Rate each question's difficulty layer as integer 1, 2, or 3:\n"
            "- 1: basic concept recall / definition\n"
            "- 2: standard application / routine calculation\n"
            "- 3: edge case / trap / multi-step synthesis\n"
            "Output ONLY a JSON object mapping string id to integer 1, 2, or 3.\n"
            f"Questions:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            async with sem:
                raw, _ = await asyncio.wait_for(
                    client.extract(
                        "You are a concise question difficulty classifier. Output valid JSON object only.",
                        prompt,
                    ),
                    timeout=30.0,
                )
            if not isinstance(raw, str):
                return
            s = raw.find("{")
            e = raw.rfind("}") + 1
            if s < 0 or e <= s:
                return
            mapping = json.loads(raw[s:e])
            if not isinstance(mapping, dict):
                return
            for it in chunk:
                val = mapping.get(str(it.index))
                if isinstance(val, int) and not isinstance(val, bool) and val in (1, 2, 3):
                    it.difficulty_layer = val
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                logger.warning("Batch difficulty tagging aborted on fatal error: %s", fatal_msg)
                raise LLMUnavailableError(fatal_msg) from exc
            logger.warning(
                "Batch difficulty tagging chunk failed (%s), keeping default layer 2",
                type(exc).__name__,
            )

    tasks = [asyncio.create_task(_tag_chunk(ch)) for ch in chunks]
    try:
        await asyncio.gather(*tasks)
    except LLMUnavailableError:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def import_practice_problems(
    db: AsyncSession | None,
    *,
    course_id: uuid.UUID | None = None,
    problem_set_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
    ignore_item_section_id: bool = False,
    write_course_id: bool = True,
    bind_chapters_to_course_id: uuid.UUID | None = None,
    items: list[dict[str, Any]] | None = None,
    raw_text: str | None = None,
    input_format: str = "auto",
    content_node_id: uuid.UUID | None = None,
    assignment_mode: Literal["auto", "fixed"] = "auto",
    skip_duplicates: bool = True,
    dry_run: bool = False,
    check_coverage: bool = True,
    use_llm_parser: bool = True,
    auto_complete_solutions: bool = True,
    allow_missing_answer_override: bool = False,
    source_priority: str = "exercise",
    source_label: str | None = None,
    filename: str | None = None,
    image_payload: dict[str, str] | None = None,
    pre_warnings: list[str] | None = None,
    on_progress: Callable[[int, int, int, int], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    existing_dedupe_snapshot: _ExistingDedupeSnapshot | None = None,
    skip_llm_dedupe: bool = False,
    llm_concurrency: int | None = None,
    llm_semaphore: asyncio.Semaphore | None = None,
    llm_client: Any | None = None,
) -> ImportResult:
    """解析、校验、去重并可选落库原题（兼容课程默认题集与无课程独立题集，不提交事务）。"""
    if db is None:
        if not dry_run:
            raise ValidationError("db session is required when dry_run is False.")
        if content_node_id is not None:
            raise ValidationError("content_node_id validation requires a db session.")
        if skip_duplicates and existing_dedupe_snapshot is None:
            raise ValidationError(
                "existing_dedupe_snapshot is required when db is None and skip_duplicates is True."
            )

    if content_node_id is not None and db is not None:
        if course_id is None:
            raise ValidationError("content_node_id cannot be used without a course_id.")
        node_check = await db.execute(
            select(CourseContentTree.id).where(
                CourseContentTree.id == content_node_id,
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
        )
        if node_check.scalar_one_or_none() is None:
            raise ValidationError("Target content_node_id does not belong to this course.")

    raw_items: list[dict[str, Any]]
    detected_format: str
    parser_used: str
    warnings: list[str] = list(pre_warnings or [])

    def _resolve_import_llm_client(provided_client: Any | None, tier: str = "default") -> Any:
        """在 try 块内受保护地解析 LLM 客户端，避免熔断 RuntimeError 绕过暂停断点。"""
        if provided_client is not None:
            return provided_client
        try:
            return get_llm_client() if tier == "default" else get_llm_client(tier)
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc)
            raise LLMUnavailableError(fatal_msg if fatal else f"LLM client unavailable: {exc}") from exc

    def _parse_markdown_tables_offline(text: str) -> list[dict[str, Any]]:
        """仅在用户显式关闭 LLM（use_llm_parser=False）时，对 Markdown 表格做确定性解析。"""
        from services.practice.input_parsers import normalize_tabular_rows
        from services.practice.markdown_table_parser import extract_markdown_table_records

        split = extract_markdown_table_records(text)
        if not split.groups:
            return _parse_plain_text_items(text)
        out_items: list[dict[str, Any]] = []
        for grp in split.groups:
            headers_with_meta = list(grp.headers)
            if any("_section_heading" in r for r in grp.records):
                headers_with_meta.append("_section_heading")
            out_items.extend(normalize_tabular_rows(headers_with_meta, grp.records))
        if split.has_substantive_residual_text:
            out_items.extend(_parse_plain_text_items(split.residual_text))
        return out_items

    if image_payload is not None:
        if not use_llm_parser:
            raise ValidationError("Image import requires AI vision parsing to be enabled.")
        from services.practice.input_parsers import extract_problems_from_image

        if on_progress is not None:
            await on_progress(0, 1, 0, 0)
        raw_items = await extract_problems_from_image(
            image_payload,
            filename=filename,
            is_cancelled=is_cancelled,
        )
        if on_progress is not None:
            await on_progress(1, 1, len(raw_items), 0)
        detected_format = "image"
        parser_used = "vlm"
    elif input_format == "xlsx":
        detected_format = "xlsx"
        if use_llm_parser and raw_text and raw_text.strip():
            try:
                raw_items = await _parse_text_with_llm_fallback(
                    raw_text,
                    warnings=warnings,
                    on_progress=on_progress,
                    is_cancelled=is_cancelled,
                    raise_on_llm_unavailable=raise_on_llm_unavailable,
                    chunks_override=_split_json_for_llm_chunks(raw_text, max_chars=LLM_CHUNK_MAX_CHARS),
                    chunk_fallback_fn=_parse_xlsx_json_chunk_fallback,
                    max_concurrency=llm_concurrency,
                    semaphore=llm_semaphore,
                    client=llm_client,
                )
                parser_used = "llm"
            except LLMUnavailableError as exc:
                if raise_on_llm_unavailable and not getattr(exc, "is_mock_client", False):
                    raise
                warnings.append("llm_parser_unavailable_fallback_to_rules")
                if items is not None and len(items) > 0:
                    raw_items = list(items)
                    parser_used = "xlsx"
                else:
                    raise ValidationError("Excel workbook contains no recognizable question rows.") from exc
        elif items is not None and len(items) > 0:
            raw_items = list(items)
            parser_used = "xlsx"
        else:
            raise ValidationError("Excel workbook contains no recognizable question rows.")
    elif items is not None and len(items) > 0:
        raw_items = list(items)
        if input_format in {"xlsx", "apkg"}:
            detected_format = input_format
            parser_used = input_format
        else:
            detected_format = "items"
            parser_used = "items"
    elif raw_text and raw_text.strip():
        detected_format = _detect_format(raw_text, input_format)
        if detected_format == "json":
            if use_llm_parser:
                from services.practice.item_regex_parser import parse_text_with_item_regex
                from services.practice.json_spec_parser import parse_json_with_schema_spec

                try:
                    resolved_client = _resolve_import_llm_client(llm_client)
                    spec_items = await parse_json_with_schema_spec(
                        raw_text,
                        warnings=warnings,
                        on_progress=on_progress,
                        is_cancelled=is_cancelled,
                        raise_on_llm_unavailable=raise_on_llm_unavailable,
                        semaphore=llm_semaphore,
                        client=resolved_client,
                    )
                    if spec_items is not None:
                        raw_items = spec_items
                    else:
                        # 非标准 JSON 记录数组，平滑转交 Layer 3 每题建议正则解析器
                        raw_items = await parse_text_with_item_regex(
                            raw_text,
                            warnings=warnings,
                            on_progress=on_progress,
                            is_cancelled=is_cancelled,
                            raise_on_llm_unavailable=raise_on_llm_unavailable,
                            chunk_fallback_fn=_parse_json_items,
                            max_concurrency=llm_concurrency,
                            semaphore=llm_semaphore,
                            client=resolved_client,
                        )
                    parser_used = "llm"
                except LLMUnavailableError as exc:
                    if raise_on_llm_unavailable and not getattr(exc, "is_mock_client", False):
                        raise
                    warnings.append("llm_parser_unavailable_fallback_to_rules")
                    raw_items = _parse_json_items(raw_text)
                    parser_used = "json"
            else:
                raw_items = _parse_json_items(raw_text)
                parser_used = "json"
        elif detected_format == "csv":
            if use_llm_parser:
                try:
                    resolved_client = _resolve_import_llm_client(llm_client)
                    raw_items = await _parse_text_with_llm_fallback(
                        raw_text,
                        warnings=warnings,
                        on_progress=on_progress,
                        is_cancelled=is_cancelled,
                        raise_on_llm_unavailable=raise_on_llm_unavailable,
                        chunks_override=_split_csv_for_llm_chunks(raw_text, max_chars=LLM_CHUNK_MAX_CHARS),
                        chunk_fallback_fn=_parse_csv_items,
                        max_concurrency=llm_concurrency,
                        semaphore=llm_semaphore,
                        client=resolved_client,
                    )
                    parser_used = "llm"
                except LLMUnavailableError as exc:
                    if raise_on_llm_unavailable and not getattr(exc, "is_mock_client", False):
                        raise
                    warnings.append("llm_parser_unavailable_fallback_to_rules")
                    raw_items = _parse_csv_items(raw_text)
                    parser_used = "csv"
            else:
                raw_items = _parse_csv_items(raw_text)
                parser_used = "csv"
        else:
            if use_llm_parser:
                from services.practice.item_regex_parser import parse_text_with_item_regex
                from services.practice.json_spec_parser import parse_records_with_schema_spec
                from services.practice.markdown_table_parser import extract_markdown_table_records

                try:
                    resolved_client = _resolve_import_llm_client(llm_client)
                    md_split = extract_markdown_table_records(raw_text)
                    if md_split.groups:
                        warnings.extend(md_split.warnings)
                        table_items: list[dict[str, Any]] = []
                        rejected_blocks: list[str] = []
                        accepted_group_count = 0

                        for g_idx, grp in enumerate(md_split.groups, start=1):
                            grp_items = await parse_records_with_schema_spec(
                                grp.records,
                                items_path=f"$md_table[{g_idx}]",
                                source_kind="markdown_table",
                                warnings=warnings,
                                on_progress=on_progress if len(md_split.groups) == 1 and not md_split.has_substantive_residual_text else None,
                                is_cancelled=is_cancelled,
                                raise_on_llm_unavailable=raise_on_llm_unavailable,
                                semaphore=llm_semaphore,
                                client=resolved_client,
                            )
                            if grp_items is None:
                                # LLM 显式判定该组并非题库表：仅退还该组原始行，不波及其他已通过的题库表组
                                for raw_blk in grp.raw_blocks:
                                    rejected_blocks.append("\n".join(raw_blk))
                            else:
                                accepted_group_count += 1
                                table_items.extend(grp_items)

                        if accepted_group_count == 0:
                            # 全部表格组都被 LLM 显式拒绝：放弃拆表，将完整原 raw_text 交回 Layer 3，绝不挖空题干
                            raw_items = await parse_text_with_item_regex(
                                raw_text,
                                warnings=warnings,
                                on_progress=on_progress,
                                is_cancelled=is_cancelled,
                                raise_on_llm_unavailable=raise_on_llm_unavailable,
                                max_concurrency=llm_concurrency,
                                semaphore=llm_semaphore,
                                client=resolved_client,
                            )
                        else:
                            # 按原文 _row_order 还原多组表格合并顺序
                            table_items.sort(
                                key=lambda x: x.get("_row_order") if isinstance(x.get("_row_order"), int) else 10**9
                            )
                            for it in table_items:
                                it.pop("_row_order", None)

                            # 若存在需要 Layer 3 处理的实质非表格残余文本（或被拒绝组退回的内容），合并处理
                            extra_residual_parts: list[str] = []
                            if md_split.has_substantive_residual_text and md_split.residual_text.strip():
                                extra_residual_parts.append(md_split.residual_text.strip())
                            if rejected_blocks:
                                extra_residual_parts.extend(rejected_blocks)
                            combined_residual = "\n\n".join(extra_residual_parts).strip()

                            if combined_residual and (md_split.has_substantive_residual_text or len(combined_residual) >= 80):
                                residual_items = await parse_text_with_item_regex(
                                    combined_residual,
                                    warnings=warnings,
                                    on_progress=on_progress,
                                    is_cancelled=is_cancelled,
                                    raise_on_llm_unavailable=raise_on_llm_unavailable,
                                    max_concurrency=llm_concurrency,
                                    semaphore=llm_semaphore,
                                    client=resolved_client,
                                )
                                raw_items = table_items + residual_items
                            else:
                                raw_items = table_items
                    else:
                        raw_items = await parse_text_with_item_regex(
                            raw_text,
                            warnings=warnings,
                            on_progress=on_progress,
                            is_cancelled=is_cancelled,
                            raise_on_llm_unavailable=raise_on_llm_unavailable,
                            max_concurrency=llm_concurrency,
                            semaphore=llm_semaphore,
                            client=resolved_client,
                        )
                    # LLM 正常返回合法空数组 [] 表示当前区块不含真实题目（如封面/目录/导学文案），
                    # 直接信任 LLM 判断，不再降级到规则拆题器强行切碎。
                    parser_used = "llm"
                except LLMUnavailableError as exc:
                    if raise_on_llm_unavailable and not getattr(exc, "is_mock_client", False):
                        raise
                    warnings.append("llm_parser_unavailable_fallback_to_rules")
                    raw_items = _parse_markdown_tables_offline(raw_text)
                    parser_used = "rules_fallback"
            else:
                raw_items = _parse_markdown_tables_offline(raw_text)
                parser_used = "rules"
    else:
        raise ValidationError("Either 'items' or non-empty 'raw_text' must be provided.")

    if len(raw_items) > MAX_IMPORT_PROBLEMS:
        raise ValidationError(f"Too many problems in a single import (max {MAX_IMPORT_PROBLEMS}).")

    # 读取同课程未归档题目去重键集合及既有 ID 映射（用于整卷导入找回重复题并保持原卷题序）
    existing_keys: frozenset[str] = frozenset()
    existing_by_key: Mapping[str, uuid.UUID] = {}
    existing_similarity_ids: list[uuid.UUID] = []
    existing_similarity_candidates: list[Any] = []
    existing_similarity_raw: list[dict[str, Any]] = []
    if skip_duplicates:
        snapshot = (
            existing_dedupe_snapshot
            if existing_dedupe_snapshot is not None
            else await load_existing_dedupe_snapshot(
                db, course_id, problem_set_id=problem_set_id
            )  # type: ignore[arg-type]
        )
        existing_keys = snapshot.keys
        existing_by_key = snapshot.by_key
        existing_similarity_ids = list(snapshot.similarity_ids)
        existing_similarity_candidates = list(snapshot.similarity_candidates)
        existing_similarity_raw = list(snapshot.similarity_raw)

    # 校验单条自定义 content_node_id 归属本课程（无 course_id 或 db=None 时跳过）
    valid_node_ids: set[uuid.UUID] | None = None
    custom_node_ids = {
        raw.get("content_node_id")
        for raw in raw_items
        if isinstance(raw, dict) and raw.get("content_node_id")
    }
    if custom_node_ids and db is not None and course_id is not None:
        course_nodes = (
            await db.execute(
                select(CourseContentTree.id).where(
                    CourseContentTree.course_id == course_id,
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).scalars().all()
        valid_node_ids = set(course_nodes)

    accepted: list[NormalizedImportItem] = []
    failures: list[ImportParseFailure] = []
    skipped_duplicates = 0

    effective_default_node_id = content_node_id if assignment_mode == "fixed" else None
    allow_missing_answer = bool(auto_complete_solutions or allow_missing_answer_override)

    from services.practice.source_policy import normalize_source_label, normalize_source_priority

    default_import_priority = normalize_source_priority(source_priority, source=SOURCE_IMPORTED)
    cleaned_source_label = normalize_source_label(source_label)
    # 按原始输入顺序追踪有效题占位：("existing", existing_id) 或 ("new", dedupe_key)
    ordered_slots: list[tuple[str, Any]] = []

    if not skip_duplicates:
        for idx, raw_item in enumerate(raw_items, start=1):
            if not isinstance(raw_item, dict):
                failures.append(ImportParseFailure(index=idx, reason="Entry must be a JSON object."))
                continue
            if not raw_item.get("source_priority"):
                raw_item = {**raw_item, "source_priority": default_import_priority}
            norm, failure = _normalize_single_item(
                raw_item,
                index=idx,
                default_node_id=effective_default_node_id,
                allow_missing_answer=allow_missing_answer,
            )
            if failure is not None or norm is None:
                failures.append(failure or ImportParseFailure(index=idx, reason="Invalid question entry."))
                continue
            if (
                valid_node_ids is not None
                and norm.content_node_id is not None
                and norm.content_node_id not in valid_node_ids
            ):
                failures.append(
                    ImportParseFailure(
                        index=idx,
                        reason="Item content_node_id does not belong to this course.",
                        snippet=norm.question[:80],
                    )
                )
                continue
            accepted.append(norm)
            ordered_slots.append(("new_idx", norm.index))
    else:
        # 四步保序无悬空引用并发灰区去重仲裁
        from services.practice.question_similarity import (
            DedupeCandidate,
            LLM_ADJUDICATION_FLOOR,
            LLM_ADJUDICATION_TOP_K,
            SimilarityIndex,
            is_exact_stem_duplicate_compatible,
            top_similar_candidates,
        )

        existing_indices_by_key: dict[str, list[int]] = {}
        for e_idx, raw_existing in enumerate(existing_similarity_raw):
            eq_text = str(raw_existing.get("question") or "").strip()
            ek = _build_safe_dedupe_key(eq_text) if eq_text else ""
            if ek:
                existing_indices_by_key.setdefault(ek, []).append(e_idx)

        # Step 1 & Step 2 预筛卸载至线程，使用 SimilarityIndex 避免 O(N^2) 切片拷贝
        def _prescreen_import_cpu():
            existing_index = SimilarityIndex(existing_similarity_candidates)
            survivor_index = SimilarityIndex()
            _survivors: list[NormalizedImportItem] = []
            _survivor_cands: list[Any] = []
            _seen_survivors_by_key: dict[str, list[int]] = {}
            _slot_records: list[tuple[str, Any]] = []
            _failures: list[ImportParseFailure] = []
            _skipped = 0

            for idx, raw_item in enumerate(raw_items, start=1):
                if not isinstance(raw_item, dict):
                    _failures.append(ImportParseFailure(index=idx, reason="Entry must be a JSON object."))
                    continue
                if not raw_item.get("source_priority"):
                    raw_item = {**raw_item, "source_priority": default_import_priority}
                norm, failure = _normalize_single_item(
                    raw_item,
                    index=idx,
                    default_node_id=effective_default_node_id,
                    allow_missing_answer=allow_missing_answer,
                )
                if failure is not None or norm is None:
                    _failures.append(failure or ImportParseFailure(index=idx, reason="Invalid question entry."))
                    continue
                if (
                    valid_node_ids is not None
                    and norm.content_node_id is not None
                    and norm.content_node_id not in valid_node_ids
                ):
                    _failures.append(
                        ImportParseFailure(
                            index=idx,
                            reason="Item content_node_id does not belong to this course.",
                            snippet=norm.question[:80],
                        )
                    )
                    continue

                candidate = DedupeCandidate.build(
                    question_type=norm.question_type,
                    question=norm.question,
                    options=norm.options,
                    correct_answer=norm.correct_answer,
                )

                if norm.dedupe_key in existing_keys:
                    matched_existing_indices = existing_indices_by_key.get(norm.dedupe_key)
                    if not matched_existing_indices:
                        _skipped += 1
                        if norm.dedupe_key in existing_by_key:
                            _slot_records.append(("existing", existing_by_key[norm.dedupe_key]))
                        continue
                    matched_e_idx = next(
                        (
                            e_idx
                            for e_idx in matched_existing_indices
                            if is_exact_stem_duplicate_compatible(candidate, existing_similarity_candidates[e_idx])
                        ),
                        None,
                    )
                    if matched_e_idx is not None:
                        _skipped += 1
                        _slot_records.append(("existing", existing_similarity_ids[matched_e_idx]))
                        continue

                prior_same_key = _seen_survivors_by_key.get(norm.dedupe_key)
                if prior_same_key:
                    matched_sidx = next(
                        (
                            prev_sidx
                            for prev_sidx in prior_same_key
                            if is_exact_stem_duplicate_compatible(candidate, _survivor_cands[prev_sidx])
                        ),
                        None,
                    )
                    if matched_sidx is not None:
                        _skipped += 1
                        _slot_records.append(("alias_survivor", matched_sidx))
                        continue

                similar_existing = existing_index.find_similar(candidate)
                if similar_existing is not None:
                    _skipped += 1
                    _slot_records.append(("existing", existing_similarity_ids[similar_existing]))
                    continue
                similar_survivor = survivor_index.find_similar(candidate)
                if similar_survivor is not None:
                    _skipped += 1
                    _slot_records.append(("alias_survivor", similar_survivor))
                    continue

                s_idx = len(_survivors)
                _survivors.append(norm)
                _survivor_cands.append(candidate)
                survivor_index.add(candidate)
                _seen_survivors_by_key.setdefault(norm.dedupe_key, []).append(s_idx)
                _slot_records.append(("survivor", s_idx))

            _near_by_sidx: dict[int, list[tuple[int, float]]] = {}
            if not skip_llm_dedupe and _survivors:
                combined_index = SimilarityIndex(existing_similarity_candidates)
                base_n = len(existing_similarity_candidates)
                for s_idx, cand in enumerate(_survivor_cands):
                    near = combined_index.top_candidates(
                        cand,
                        limit=LLM_ADJUDICATION_TOP_K,
                        floor=LLM_ADJUDICATION_FLOOR,
                        max_index=base_n + s_idx,
                    )
                    if near:
                        _near_by_sidx[s_idx] = near
                    combined_index.add(cand)

            return _survivors, _survivor_cands, _slot_records, _failures, _skipped, _near_by_sidx

        (
            survivors,
            survivor_cands,
            slot_records,
            step1_failures,
            step1_skipped,
            near_by_sidx,
        ) = await asyncio.to_thread(_prescreen_import_cpu)
        failures.extend(step1_failures)
        skipped_duplicates += step1_skipped

        # Step 2：并发灰区预判（基于静态候选池 existing + survivor_cands[:s_idx]）
        n_existing = len(existing_similarity_candidates)
        pass2_picked: dict[int, int | None] = {}
        dedupe_sem = (
            llm_semaphore
            if llm_semaphore is not None
            else asyncio.Semaphore(resolve_import_llm_concurrency(llm_concurrency))
        )
        fast_client: Any | None = None
        can_llm_adjudicate = False

        if not skip_llm_dedupe and survivors:
            if near_by_sidx:
                if _llm_adjudicate_duplicate is _DEFAULT_LLM_ADJUDICATE_DUPLICATE:
                    try:
                        cand_client = get_llm_client("fast")
                        if not (
                            getattr(cand_client, "provider_name", None) == "mock"
                            or cand_client.__class__.__name__.startswith("Mock")
                        ):
                            fast_client = cand_client
                            can_llm_adjudicate = True
                    except Exception as exc:
                        fatal, fatal_msg = is_fatal_llm_error(exc)
                        if fatal:
                            if raise_on_llm_unavailable:
                                raise LLMUnavailableError(fatal_msg) from exc
                            warnings.append(f"llm_dedupe_fatal:{fatal_msg}")
                        else:
                            logger.warning("LLM dedupe adjudication unavailable (no client)")
                else:
                    # 兼容测试直接 monkeypatch _llm_adjudicate_duplicate
                    can_llm_adjudicate = True

            if can_llm_adjudicate and near_by_sidx:
                use_default_adj = _llm_adjudicate_duplicate is _DEFAULT_LLM_ADJUDICATE_DUPLICATE

                def _get_surv_view(idx: int) -> dict[str, Any]:
                    it = survivors[idx]
                    return {
                        "question_type": it.question_type,
                        "question": it.question,
                        "options": it.options,
                        "correct_answer": it.correct_answer,
                    }

                def _get_cand_views(near_list: list[tuple[int, float]]) -> list[dict[str, Any]]:
                    out: list[dict[str, Any]] = []
                    for pool_index, _score in near_list:
                        if pool_index < n_existing:
                            out.append(existing_similarity_raw[pool_index])
                        else:
                            out.append(_get_surv_view(pool_index - n_existing))
                    return out

                try:
                    pass2_picked, _ = await _run_step2_gray_dedupe(
                        near_by_sidx=near_by_sidx,
                        get_target_view=_get_surv_view,
                        get_candidate_views=_get_cand_views,
                        use_default_adjudicator=use_default_adj,
                        dedupe_sem=dedupe_sem,
                        fast_client=fast_client,
                        is_cancelled=is_cancelled,
                    )
                except LLMUnavailableError as exc:
                    if raise_on_llm_unavailable:
                        raise
                    can_llm_adjudicate = False
                    warnings.append(f"llm_dedupe_fatal:{str(exc)[:160]}")

        # Step 3：严格按序决议 + 规范身份比对 + Top-K 挤占/传递链全量复核
        accepted_cands: list[Any] = []
        accepted_by_sidx: dict[int, int] = {}
        survivor_resolution: dict[int, tuple[str, Any]] = {}

        for s_idx, norm in enumerate(survivors):
            cand = survivor_cands[s_idx]
            near = near_by_sidx.get(s_idx)
            resolved_pool_index: int | None = None
            from_fresh = False

            if near and can_llm_adjudicate:
                picked = pass2_picked.get(s_idx)
                has_discarded_in_near = any(
                    pool_index >= n_existing and (pool_index - n_existing) not in accepted_by_sidx
                    for pool_index, _score in near
                )
                if has_discarded_in_near:
                    pass2_surviving_canon: list[tuple[str, int]] = []
                    for pool_index, _score in near:
                        if pool_index < n_existing:
                            pass2_surviving_canon.append(("existing", pool_index))
                        else:
                            prev_sidx = pool_index - n_existing
                            if prev_sidx in accepted_by_sidx:
                                pass2_surviving_canon.append(("accepted", accepted_by_sidx[prev_sidx]))

                    live_pool = existing_similarity_candidates + accepted_cands
                    fresh_near = top_similar_candidates(
                        cand,
                        live_pool,
                        limit=LLM_ADJUDICATION_TOP_K,
                        floor=LLM_ADJUDICATION_FLOOR,
                    )
                    fresh_canon: list[tuple[str, int]] = [
                        ("existing", pool_index)
                        if pool_index < n_existing
                        else ("accepted", pool_index - n_existing)
                        for pool_index, _score in fresh_near
                    ]

                    picked_discarded = False
                    if picked is not None and 0 <= picked < len(near):
                        orig_pool_index = near[picked][0]
                        if (
                            orig_pool_index >= n_existing
                            and (orig_pool_index - n_existing) not in accepted_by_sidx
                        ):
                            picked_discarded = True

                    if picked_discarded or fresh_canon != pass2_surviving_canon:
                        from_fresh = True
                        if fresh_near:
                            fresh_views: list[dict[str, Any]] = []
                            for pool_index, _score in fresh_near:
                                if pool_index < n_existing:
                                    fresh_views.append(existing_similarity_raw[pool_index])
                                else:
                                    acc_item = accepted[pool_index - n_existing]
                                    fresh_views.append(
                                        {
                                            "question_type": acc_item.question_type,
                                            "question": acc_item.question,
                                            "options": acc_item.options,
                                            "correct_answer": acc_item.correct_answer,
                                        }
                                    )
                            try:
                                fresh_picked = await _llm_adjudicate_duplicate(
                                    item_question_type=norm.question_type,
                                    item_question=norm.question,
                                    item_options=norm.options,
                                    item_correct_answer=norm.correct_answer,
                                    candidates=fresh_views,
                                    semaphore=dedupe_sem,
                                    client=fast_client,
                                )
                            except LLMUnavailableError as exc:
                                if raise_on_llm_unavailable:
                                    raise
                                can_llm_adjudicate = False
                                warnings.append(f"llm_dedupe_fatal:{str(exc)[:160]}")
                                fresh_picked = None
                            if fresh_picked is not None and 0 <= fresh_picked < len(fresh_near):
                                resolved_pool_index = fresh_near[fresh_picked][0]
                    else:
                        if picked is not None and 0 <= picked < len(near):
                            resolved_pool_index = near[picked][0]
                else:
                    if picked is not None and 0 <= picked < len(near):
                        resolved_pool_index = near[picked][0]

            if resolved_pool_index is not None:
                skipped_duplicates += 1
                if resolved_pool_index < n_existing:
                    survivor_resolution[s_idx] = ("existing", existing_similarity_ids[resolved_pool_index])
                else:
                    acc_pos = (
                        resolved_pool_index - n_existing
                        if from_fresh
                        else accepted_by_sidx[resolved_pool_index - n_existing]
                    )
                    survivor_resolution[s_idx] = ("new_idx", accepted[acc_pos].index)
            else:
                acc_pos = len(accepted)
                accepted.append(norm)
                accepted_cands.append(cand)
                accepted_by_sidx[s_idx] = acc_pos
                survivor_resolution[s_idx] = ("new_idx", norm.index)

        # Step 4：按原始输入顺序展开 ordered_slots，杜绝批内别名悬空引用
        for kind, ref in slot_records:
            if kind == "existing":
                ordered_slots.append(("existing", ref))
            else:
                ordered_slots.append(survivor_resolution[int(ref)])

    if dry_run:
        return ImportResult(
            dry_run=True,
            detected_format=detected_format,
            parser_used=parser_used,
            parsed_count=len(raw_items),
            created_count=0,
            skipped_duplicates=skipped_duplicates,
            failed_items=failures,
            preview_items=_build_preview_items(accepted),
            created_problems=[],
            coverage_summary={},
            solutions_completed={},
            warnings=warnings,
        )

    from services.problem_sets.access import ensure_course_default_problem_set_id

    resolved_ps_id = problem_set_id or (
        await ensure_course_default_problem_set_id(db, course_id) if course_id is not None else None
    )
    if resolved_ps_id is None:
        raise ValidationError("Target problem_set_id is required to persist imported problems.")

    if problem_set_id is not None or not write_course_id:
        order_scope_cond = PracticeProblem.problem_set_id == resolved_ps_id
    else:
        order_scope_cond = PracticeProblem.course_id == course_id

    max_order = (
        await db.execute(
            select(func.max(PracticeProblem.order_index)).where(
                order_scope_cond,
                PracticeProblem.is_diagnostic.is_(False),
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).scalar() or 0

    now_iso = datetime.now(timezone.utc).isoformat()
    batch_id = uuid.uuid4()
    effective_check_coverage = bool(check_coverage and course_id is not None and write_course_id)
    knowledge_nodes = (
        await load_course_knowledge_nodes(db, course_id)
        if (
            course_id is not None
            and (
                effective_check_coverage
                or (assignment_mode == "auto" and (write_course_id or bind_chapters_to_course_id is not None))
                or auto_complete_solutions
            )
        )
        else []
    )

    # 正式导入无写锁阶段：先一次性按批补全缺失答案与解析，并顺带标定缺失难度，绝不覆写原文自带字段
    if auto_complete_solutions and accepted:
        targets = [
            SolutionTarget(
                item_id=str(item.index),
                question_type=item.question_type,
                question=item.question,
                options=item.options,
                correct_answer=item.correct_answer,
                explanation=item.explanation,
                knowledge_points=item.knowledge_points,
                need_answer=not item.answer_provided,
                need_explanation=not item.explanation_provided,
                need_difficulty=not item.difficulty_provided,
            )
            for item in accepted
            if (not item.answer_provided) or (not item.explanation_provided)
        ]
        if targets:
            course_context = (
                "Course outline: "
                + " | ".join(str(n.title).strip() for n in knowledge_nodes[:40] if n.title and str(n.title).strip())
                if knowledge_nodes
                else None
            )
            batch_outcome = await batch_complete_solutions(
                targets,
                course_context=course_context,
                raise_on_unavailable=False,
            )
            warnings.extend(batch_outcome.warnings)
            for item in accepted:
                patch = batch_outcome.patches.get(str(item.index))
                if patch is None:
                    continue
                if not item.answer_provided and patch.correct_answer is not None:
                    item.correct_answer = patch.correct_answer
                if not item.explanation_provided and patch.explanation is not None:
                    item.explanation = patch.explanation
                if not item.difficulty_provided and patch.difficulty_layer in (1, 2, 3):
                    item.difficulty_layer = patch.difficulty_layer
                    item.difficulty_provided = True

    # D15: 对导入时未显式标定难度的题目批量交由轻量 LLM 标记 1/2/3 级（失败静默保留默认 2）
    unlabeled_diff_items = [item for item in accepted if not item.difficulty_provided]
    if unlabeled_diff_items:
        try:
            await _batch_tag_import_difficulties(
                unlabeled_diff_items,
                semaphore=llm_semaphore,
                max_concurrency=llm_concurrency,
            )
        except Exception:
            logger.debug("Batch difficulty tagging skipped/fallback to default layer 2")

    # 最终客观题完整性复检：仍缺答案的客观题移入 failed_items，绝不落库不可判分脏题
    final_accepted: list[NormalizedImportItem] = []
    filled_answers_count = 0
    filled_explanations_count = 0
    for item in accepted:
        if (
            not allow_missing_answer_override
            and item.question_type in _OBJECTIVE_REQUIRED_ANSWER_TYPES
            and not (item.correct_answer or "").strip()
        ):
            failures.append(
                ImportParseFailure(
                    index=item.index,
                    reason=f"{item.question_type} question is missing correct_answer and could not be auto-completed.",
                    snippet=item.question[:80],
                )
            )
            continue
        if not item.answer_provided and (item.correct_answer or "").strip():
            filled_answers_count += 1
        if not item.explanation_provided and (item.explanation or "").strip():
            filled_explanations_count += 1
        final_accepted.append(item)

    solutions_completed = {
        "answers": filled_answers_count,
        "explanations": filled_explanations_count,
    }
    final_preview_items = _build_preview_items(final_accepted)

    created_problems: list[PracticeProblem] = []
    auto_assign_problem_ids: set[uuid.UUID] = set()
    pending_course_bindings: dict[uuid.UUID, uuid.UUID] = {}
    coverage_summary = {"covered": 0, "uncovered": 0}

    # 清洗 JSON 条目透传的 section_id，防止伪造或跨题集外键触发 IntegrityError(500)
    valid_item_section_ids: set[uuid.UUID] = set()
    if not ignore_item_section_id and final_accepted:
        candidate_sec_ids = {
            it.section_id
            for it in final_accepted
            if it.section_id is not None and it.section_id != section_id
        }
        if candidate_sec_ids:
            from models.problem_set import ProblemSetSection

            valid_item_section_ids = set(
                (
                    await db.execute(
                        select(ProblemSetSection.id).where(
                            ProblemSetSection.problem_set_id == resolved_ps_id,
                            ProblemSetSection.id.in_(list(candidate_sec_ids)),
                        )
                    )
                )
                .scalars()
                .all()
            )
        if section_id is not None:
            valid_item_section_ids.add(section_id)

    for offset, item in enumerate(final_accepted, start=1):
        meta: dict[str, Any] = {
            "question_type": item.question_type,
            "chapter_assignment_source": "manual" if (item.explicit_node and write_course_id) else "auto",
            "source_priority": item.source_priority,
            "bank_status": "in_bank",
            "import_meta": {
                "format": detected_format,
                "filename": filename,
                "imported_at": now_iso,
            },
        }
        if cleaned_source_label:
            meta["source_label"] = cleaned_source_label
        if item.knowledge_points:
            meta["core_concept"] = item.knowledge_points[0]
        if item.correct_answer:
            meta["answer_source"] = "provided" if item.answer_provided else "ai_generated"
        elif allow_missing_answer_override:
            meta["answer_source"] = "pending"
        if item.explanation:
            meta["explanation_source"] = "provided" if item.explanation_provided else "ai_cached"

        if ignore_item_section_id:
            eff_section_id = section_id
        elif item.section_id is not None and item.section_id in valid_item_section_ids:
            eff_section_id = item.section_id
        else:
            eff_section_id = section_id
        persisted_course_id = course_id if write_course_id else None
        persisted_node_id = item.content_node_id if write_course_id else None

        problem = PracticeProblem(
            id=uuid.uuid4(),
            course_id=persisted_course_id,
            problem_set_id=resolved_ps_id,
            section_id=eff_section_id,
            content_node_id=persisted_node_id,
            question_type=item.question_type,
            question=item.question,
            options=item.options,
            correct_answer=item.correct_answer,
            explanation=item.explanation,
            order_index=max_order + offset,
            knowledge_points=item.knowledge_points or None,
            source=SOURCE_IMPORTED,
            difficulty_layer=item.difficulty_layer,
            problem_metadata=meta,
            source_batch_id=batch_id,
            source_version=1,
            is_archived=False,
            source_owner="user",
            locked=True,
        )
        if not write_course_id and bind_chapters_to_course_id is not None and item.content_node_id is not None:
            pending_course_bindings[problem.id] = item.content_node_id
        if assignment_mode == "auto" and not item.explicit_node and (write_course_id or bind_chapters_to_course_id is not None):
            auto_assign_problem_ids.add(problem.id)

        created_problems.append(problem)

    has_note_body = any(bool((node.content or "").strip()) for node in knowledge_nodes)
    if effective_check_coverage and created_problems:
        coverage_map = await evaluate_problems_note_coverage(
            created_problems,
            knowledge_nodes,
            use_llm=True,
            checked_at=now_iso,
            max_concurrency=llm_concurrency,
            semaphore=llm_semaphore,
        )
        for problem in created_problems:
            cov = coverage_map[problem.id]
            apply_note_coverage(problem, cov)
            if cov["status"] == "covered":
                coverage_summary["covered"] += 1
                # 零额外 LLM 调用：复用覆盖核对命中的节点，选最具体的知识叶子节点
                if problem.id in auto_assign_problem_ids and cov.get("matched_node_ids"):
                    problem.content_node_id = pick_most_specific_node(
                        cov["matched_node_ids"],
                        knowledge_nodes,
                    )
            else:
                coverage_summary["uncovered"] += 1
                if problem.id in auto_assign_problem_ids:
                    problem.content_node_id = None

    # 当关闭覆盖核对，或课程仅有无正文的空章节目录（覆盖核对已短路跳过 LLM）时，仍对未归章题目按目录自动分章
    need_chapter_auto_assign = (
        assignment_mode == "auto"
        and bool(auto_assign_problem_ids)
        and bool(knowledge_nodes)
        and ((not effective_check_coverage) or (not has_note_body))
    )
    if need_chapter_auto_assign:
        unassigned_for_match = [
            p
            for p in created_problems
            if p.id in auto_assign_problem_ids
            and p.content_node_id is None
            and p.id not in pending_course_bindings
        ]
        if unassigned_for_match:
            assignable = [
                AssignableItem(
                    item_id=str(p.id),
                    kind="problem",
                    text=p.question or "",
                    answer=p.correct_answer,
                    knowledge_points=list(p.knowledge_points or []),
                )
                for p in unassigned_for_match
            ]
            matched_map = await match_items_to_chapters(
                assignable,
                knowledge_nodes,
                use_llm=True,
                max_concurrency=llm_concurrency,
                semaphore=llm_semaphore,
            )
            for problem in unassigned_for_match:
                matched_nid = matched_map.get(str(problem.id))
                if matched_nid is None:
                    continue
                if write_course_id:
                    problem.content_node_id = matched_nid
                elif bind_chapters_to_course_id is not None:
                    pending_course_bindings[problem.id] = matched_nid

    for problem in created_problems:
        db.add(problem)

    if created_problems:
        await db.flush()

    if pending_course_bindings and bind_chapters_to_course_id is not None:
        from services.practice.problem_repo import upsert_course_problem_binding

        for pid, nid in pending_course_bindings.items():
            await upsert_course_problem_binding(
                db,
                course_id=bind_chapters_to_course_id,
                problem_id=pid,
                set_chapter=True,
                content_node_id=nid,
            )

    created_by_item_index: dict[int, uuid.UUID] = {
        item.index: p.id
        for item, p in zip(final_accepted, created_problems)
    }
    ordered_problem_ids: list[uuid.UUID] = []
    seen_ordered: set[uuid.UUID] = set()
    for kind, ref in ordered_slots:
        pid = ref if kind == "existing" else created_by_item_index.get(ref)
        if pid is not None and pid not in seen_ordered:
            seen_ordered.add(pid)
            ordered_problem_ids.append(pid)

    return ImportResult(
        dry_run=False,
        detected_format=detected_format,
        parser_used=parser_used,
        parsed_count=len(raw_items),
        created_count=len(created_problems),
        skipped_duplicates=skipped_duplicates,
        failed_items=failures,
        preview_items=final_preview_items,
        created_problems=created_problems,
        ordered_problem_ids=ordered_problem_ids,
        coverage_summary=coverage_summary if check_coverage else {},
        solutions_completed=solutions_completed,
        warnings=warnings,
    )
