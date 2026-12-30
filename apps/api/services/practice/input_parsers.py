"""v0.24.0 P6 扩展输入解析器：Excel (.xlsx)、Anki (.apkg 手写) 与图片 VLM 直读。

严格遵守许可证约束（零 GPL / AGPL 依赖）：
- Excel (.xlsx): 使用 openpyxl (MIT) 内存流式读取 + zip-bomb 防护；
- Anki (.apkg): 100% 手写（Python 标准库 zipfile + sqlite3 + zstandard BSD-3-Clause）；
- 图片 (.png/.jpg/.jpeg/.webp): Pillow 安全校验与缩放 + 复用多模态 LLM 视觉通道。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from dataclasses import dataclass, field
import html
import io
import json
import logging
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Callable
import uuid
import zipfile

from libs.exceptions import LLMUnavailableError, ValidationError
from services.llm.router import get_llm_client
from services.practice.annotation import normalize_question_options

logger = logging.getLogger(__name__)

# 安全上限常量
MAX_XLSX_ENTRIES = 500
MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_XLSX_ROWS = 3000

MAX_APKG_DB_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_APKG_CARDS = 3000
_APKG_SYSTEM_TAGS = frozenset({"marked", "leech"})

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMAGE_LONG_EDGE = 2048
MAX_IMAGE_PIXELS = 40_000_000  # ~40MP 防像素炸弹

_TABLE_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "question": ("question", "stem", "prompt", "题干", "题目", "问题"),
    "question_type": ("question_type", "type", "qtype", "题型", "类型", "题目类型"),
    "options": ("options", "choices", "选项"),
    "correct_answer": ("correct_answer", "answer", "key", "答案", "参考答案", "标准答案"),
    "explanation": ("explanation", "analysis", "solution", "解析", "答案解析", "详解"),
    "knowledge_points": ("knowledge_points", "concepts", "tags", "kp", "知识点", "考点"),
    "difficulty_layer": ("difficulty_layer", "difficulty", "level", "难度", "难度层级"),
    "chapter": ("chapter", "chapter_hint", "section", "章节", "所属章节", "_section_heading"),
    "question_requirements": ("题目要求", "要求", "requirements"),
    "runtime_requirements": ("运行要求", "环境要求", "runtime"),
    "grading_rubric": ("评分要点", "评分标准", "rubric"),
}
_TABULAR_PLACEHOLDERS = frozenset({"", "-", "--", "—", "——", "无", "无。", "暂无", "n/a", "na", "none", "null"})

_SOUND_TAG_RE = re.compile(r"\[sound:[^\]]+\]", flags=re.IGNORECASE)
_HTML_BLOCK_BREAK_RE = re.compile(r"<\s*(?:br\s*/?|/p|/div|/li|/tr)\s*>", flags=re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CLOZE_RE = re.compile(r"\{\{c\d+::(.*?)\}\}", flags=re.DOTALL)

_VLM_EXTRACT_PROMPT = """You are a precise question-bank extractor reading an exam/exercise image.

Strict rules:
1. Extract EVERY visible complete question in the image faithfully without inventing or hallucinating missing stems.
   - If the page contains ONLY an answer key / solutions without original question stems, or ONLY a table of contents / cover / preface, return [].
2. Math & LaTeX formatting (CRITICAL):
   - Wrap EVERY inline mathematical expression in `$...$` (e.g. `$\\int \\cot x\\,dx$`, `$x^2 + 1$`) and display equations in `$$...$$`.
   - NEVER output raw bare LaTeX commands like `\\int \\cot x\\,dx` outside `$...$`.
   - Preserve code blocks cleanly with fenced markdown.
3. Separate options, correct_answer, and explanation out of "question" if visible in the image.
   - For objective questions (`mc`, `select_all`, `tf`, `fill_blank`), keep `correct_answer` concise (e.g. "B", "A,C", "True", or exact blank text) and put analysis in `explanation`.
   - For `short_answer` (calculation, derivation, proof, open-ended written problems), `correct_answer` MUST contain the COMPLETE reference solution (formula + key intermediate steps + final value & unit; merge any separate "公式"/"解答"/"答案" blocks into `correct_answer` rather than keeping only the final number); put only extra concept takeaways/pitfalls in `explanation` (or null if none).
   - If the image has no answer or explanation for a question, set "correct_answer": null and/or "explanation": null.
4. Allowed question_type (ONLY these 6 canonical values): mc, select_all, tf, fill_blank, short_answer, coding.
   - For math/physics/engineering computation, proof, derivation, and open-ended written problems WITHOUT multiple-choice options, use `short_answer`.
   - For mc/select_all, provide "options" as {"A": "...", "B": "...", ...}.
   - For tf, set "correct_answer" to "True" or "False" (or null if not shown).
5. Extract "question_no" (e.g. "1", "2", "1.1") and "chapter_hint" (the visible chapter/section title on the page, or null) for cross-file answer matching.
6. Provide 1-3 concise canonical concepts in "knowledge_points" and difficulty_layer (1|2|3).
7. Preserve the original language of the image. Output ONLY a valid JSON array of objects with keys:
   question_no, chapter_hint, question_type, question, options, correct_answer, explanation, knowledge_points, difficulty_layer."""

_VLM_MARKDOWN_PROMPT = """You are a high-precision OCR-to-Markdown transcriber reading a scanned study/workbook page.

Strict rules:
1. Transcribe the visible main content faithfully into clean Markdown in reading order.
2. Remove running page headers, page numbers, watermarks, and footers.
3. Math & LaTeX formatting (CRITICAL):
   - Wrap EVERY inline mathematical expression in `$...$` (e.g. `$\\int \\cot x\\,dx$`) and display equations in `$$...$$`.
   - NEVER output raw bare LaTeX commands outside `$...$`.
4. Preserve visible chapter headings (`#` / `##`), question section headings (e.g. `一、单项选择题`), question numbers, options (`A.`, `B.`, ...), and answers/solutions verbatim.
5. Do NOT invent missing content or convert into JSON. Output ONLY clean Markdown text."""

_VLM_ANSWER_EXTRACT_PROMPT = """You are a precise answer-key extractor reading a scanned answer/solution page.

Strict rules:
1. Extract EVERY visible numbered answer and its explanation/solution steps faithfully.
   - Do NOT invent question stems. If the page is a cover/TOC/blank page with no answers, return [].
2. Math & LaTeX formatting (CRITICAL):
   - Wrap EVERY inline mathematical expression in `$...$` (e.g. `$\\ln|\\sin x| + C$`) and display equations in `$$...$$`.
   - NEVER output raw bare LaTeX commands outside `$...$`.
3. For each entry, return:
   - "chapter_hint": visible chapter/section heading on this page (or null)
   - "question_no": the question number string (e.g. "1", "2", "15")
   - "answer": for objective questions (choice/TF/fill-blank), the concise final answer (e.g. "B", "$\\ln|\\sin x| + C$", "True"); for calculation/derivation/proof/written questions, the COMPLETE reference solution (formula + key steps + final conclusion & unit, NOT just the final number)
   - "explanation": additional analysis, concept summary, or pitfall notes if shown (or null)
4. Preserve the original language of the image. Output ONLY a valid JSON array of objects."""


@dataclass
class ApkgCard:
    front: str
    back: str
    is_cloze: bool = False
    tags: list[str] = field(default_factory=list)
    extra: str | None = None


def normalize_tabular_rows(
    headers: list[str],
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """共享表格行标准化逻辑（供 CSV 与 Excel .xlsx 复用）。"""
    normalized_headers = {h.strip().lower(): h for h in headers if h and h.strip()}
    if not normalized_headers:
        return []

    def _pick(row: dict[str, Any], canonical: str) -> str | None:
        for alias in _TABLE_HEADER_ALIASES[canonical]:
            orig = normalized_headers.get(alias.lower())
            if orig is not None:
                val = row.get(orig)
                if val is not None and str(val).strip():
                    return str(val).strip()
        return None

    from services.import_center.chapter_alignment import is_question_type_group_heading
    from services.practice.json_spec_parser import _parse_delimited_options_string

    items: list[dict[str, Any]] = []
    for row in rows:
        if not any(val is not None and str(val).strip() for val in row.values()):
            continue
        options_raw = _pick(row, "options")
        options_map: dict[str, str] | None = None
        if options_raw:
            options_map = _parse_delimited_options_string(options_raw)
            if options_map is None:
                if options_raw.startswith("{") or options_raw.startswith("["):
                    try:
                        options_map = normalize_question_options(json.loads(options_raw))
                    except json.JSONDecodeError:
                        options_map = None
                if options_map is None:
                    parts = re.split(r"\s*[|\n;；]\s*", options_raw)
                    parsed_opts: dict[str, str] = {}
                    for part in parts:
                        m = re.match(r"^([A-Ha-h])[.、:：)\]]\s*(.+)$", part.strip())
                        if m:
                            parsed_opts[m.group(1).upper()] = m.group(2).strip()
                    options_map = parsed_opts or None
        else:
            col_opts: dict[str, str] = {}
            for letter in ("A", "B", "C", "D", "E", "F"):
                for alias in (letter, f"option_{letter}", f"option {letter}", f"选项{letter}"):
                    orig = normalized_headers.get(alias.lower())
                    if orig is not None and row.get(orig) is not None and str(row.get(orig)).strip():
                        col_opts[letter] = str(row.get(orig)).strip()
                        break
            options_map = col_opts or None

        q_text = _pick(row, "question") or ""
        q_extras: list[str] = []
        for field_key, label in (("question_requirements", "题目要求"), ("runtime_requirements", "运行要求")):
            val = _pick(row, field_key)
            if val and val.strip().lower() not in _TABULAR_PLACEHOLDERS:
                q_extras.append(f"**{label}**：{val}")
        if q_text and q_extras:
            q_text = q_text + "\n\n" + "\n".join(q_extras)

        exp_parts: list[str] = []
        raw_exp = _pick(row, "explanation")
        if raw_exp and raw_exp.strip().lower() not in _TABULAR_PLACEHOLDERS:
            exp_parts.append(raw_exp)
        rubric = _pick(row, "grading_rubric")
        if rubric and rubric.strip().lower() not in _TABULAR_PLACEHOLDERS:
            exp_parts.append(f"评分要点：{rubric}")
        final_exp = "\n".join(exp_parts) if exp_parts else None

        raw_ch = _pick(row, "chapter")
        chapter_hint = (
            raw_ch
            if raw_ch
            and raw_ch.strip().lower() not in _TABULAR_PLACEHOLDERS
            and not is_question_type_group_heading(raw_ch)
            else None
        )

        item_dict: dict[str, Any] = {
            "question": q_text,
            "question_type": _pick(row, "question_type"),
            "options": options_map,
            "correct_answer": _pick(row, "correct_answer"),
            "explanation": final_exp,
            "knowledge_points": _pick(row, "knowledge_points"),
            "difficulty_layer": _pick(row, "difficulty_layer"),
        }
        if chapter_hint:
            item_dict["chapter_hint"] = chapter_hint
        items.append(item_dict)
    return items


def _read_xlsx_sheets(
    data: bytes,
) -> list[tuple[str, list[str], list[dict[str, Any]]]]:
    """单次安全解包并读取 .xlsx 所有非空工作表（含 zip-bomb 与行数上限校验）。"""
    if not data.startswith(b"PK"):
        raise ValidationError("Invalid .xlsx file signature.")

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_XLSX_ENTRIES:
                raise ValidationError("Excel archive contains too many entries.")
            total_uncompressed = sum(info.file_size for info in infos)
            if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise ValidationError("Excel uncompressed content exceeds 50MB limit.")
    except zipfile.BadZipFile as exc:
        raise ValidationError("Invalid or corrupted .xlsx archive.") from exc

    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("openpyxl is not installed on the server.") from exc

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ValidationError("Failed to read .xlsx workbook.") from exc

    sheets: list[tuple[str, list[str], list[dict[str, Any]]]] = []
    remaining_rows = MAX_XLSX_ROWS
    try:
        for ws in wb.worksheets:
            if remaining_rows <= 0:
                break
            row_iter = ws.iter_rows(values_only=True)
            headers: list[str] | None = None
            sheet_rows: list[dict[str, Any]] = []
            for raw_row in row_iter:
                if raw_row is None:
                    continue
                if headers is None:
                    candidate = [str(cell).strip() if cell is not None else "" for cell in raw_row]
                    if any(candidate):
                        headers = candidate
                    continue
                if len(sheet_rows) >= remaining_rows:
                    break
                row_dict = {
                    headers[idx]: raw_row[idx]
                    for idx in range(min(len(headers), len(raw_row)))
                    if headers[idx]
                }
                if any(v is not None and str(v).strip() for v in row_dict.values()):
                    sheet_rows.append(row_dict)
            if headers and sheet_rows:
                sheets.append((str(ws.title or ""), headers, sheet_rows))
                remaining_rows -= len(sheet_rows)
    finally:
        wb.close()

    return sheets


def extract_xlsx_payload_sync(data: bytes) -> tuple[str, list[dict[str, Any]] | None]:
    """单次读取 .xlsx，同时产出供 LLM 消费的原始行 JSON 与可选的规则降级 items。

    规则降级 items 仅在至少识别出一条非空 question 题干时才保留；若表格使用非标准列名
    导致规则列映射全部产出空题干，则返回 items=None（允许 LLM 路径正常解析，而
    use_llm_parser=False 路径会明确抛出 422）。
    """
    sheets = _read_xlsx_sheets(data)
    raw_rows: list[dict[str, Any]] = []
    rule_items: list[dict[str, Any]] = []
    for sheet_name, headers, sheet_rows in sheets:
        for row in sheet_rows:
            cleaned_row = {
                k: v for k, v in row.items() if v is not None and str(v).strip()
            }
            if sheet_name and len(sheets) > 1:
                cleaned_row.setdefault("_sheet", sheet_name)
            if cleaned_row:
                raw_rows.append(cleaned_row)
        rule_items.extend(normalize_tabular_rows(headers, sheet_rows))

    if not raw_rows:
        raise ValidationError("Excel workbook contains no recognizable question rows.")

    raw_rows_json = json.dumps(raw_rows, ensure_ascii=False, default=str)
    valid_rule_items = (
        rule_items
        if any(str(it.get("question") or "").strip() for it in rule_items)
        else None
    )
    return raw_rows_json, valid_rule_items


def extract_xlsx_rows_as_json(data: bytes) -> str:
    """将 .xlsx 原始工作表数据行序列化为 JSON 数组字符串供 LLM 统一解析。"""
    raw_rows_json, _ = extract_xlsx_payload_sync(data)
    return raw_rows_json


def parse_xlsx_bytes(data: bytes) -> list[dict[str, Any]]:
    """安全解析 Excel .xlsx 文件字节为标准化题目字典列表（零 LLM）。"""
    sheets = _read_xlsx_sheets(data)
    all_items: list[dict[str, Any]] = []
    for _sheet_name, headers, sheet_rows in sheets:
        all_items.extend(normalize_tabular_rows(headers, sheet_rows))

    if not all_items:
        raise ValidationError("Excel workbook contains no recognizable question rows.")
    return all_items


def _clean_anki_html(raw: str) -> str:
    """将 Anki 字段中的 HTML、媒体占位符安全清洗为纯文本。"""
    text = _SOUND_TAG_RE.sub("", raw or "")
    text = _HTML_BLOCK_BREAK_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in text.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    return cleaned.strip()


def _split_cloze_body(body: str) -> tuple[str, str | None]:
    """拆分 Cloze 槽位内容为 (answer, optional_hint)，保护类似 std::vector 的代码双冒号。"""
    if "::" not in body:
        return body.strip(), None
    idx = body.rfind("::")
    left = body[:idx].strip()
    right = body[idx + 2 :].strip()
    # 若右侧明显像代码符号（无空格且左侧末尾是 C++/Rust 标识符前缀如 std/fmt/self），不视为 hint
    if left and right and re.search(r"[A-Za-z_]\w*$", left) and re.match(r"^[A-Za-z_]\w*$", right):
        if left.split()[-1].lower() in {"std", "fmt", "core", "alloc", "self", "super", "crate"}:
            return body.strip(), None
    return (left or body.strip()), (right or None)


def _extract_cloze(text: str) -> tuple[str, list[str]]:
    """将文本中的 {{c1::answer::hint}} 替换为填空槽并按序提取答案列表。"""
    answers: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        ans, hint = _split_cloze_body(match.group(1))
        if ans:
            answers.append(ans)
        return f"_____（{hint}）" if hint else "_____"

    replaced = _CLOZE_RE.sub(_replace, text)
    return replaced.strip(), answers


def _read_bounded_stream(stream: Any, max_bytes: int, *, label: str) -> bytes:
    """流式读取文件流，超限时立即中止防止内存炸弹。"""
    buf = bytearray()
    while True:
        chunk = stream.read(64 * 1024)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ValidationError(f"{label} exceeds size limit ({max_bytes // (1024 * 1024)}MB).")
    return bytes(buf)


def _extract_apkg_sqlite_bytes(data: bytes) -> bytes:
    """从 .apkg ZIP 中提取 SQLite 数据库字节。

    严格规则：若存在 collection.anki21b，必须用 zstandard 流式解压；
    解压失败或缺少 zstandard 时直接报错，绝不静默回退到占位 collection.anki2。
    """
    if not data.startswith(b"PK"):
        raise ValidationError("Invalid .apkg file signature.")

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            if "collection.anki21b" in names:
                try:
                    import zstandard as zstd  # type: ignore[import-untyped]
                except ImportError as exc:
                    raise ValidationError(
                        "Anki 23.10+ (.anki21b) archive requires 'zstandard' package on the server."
                    ) from exc
                try:
                    dctx = zstd.ZstdDecompressor()
                    with zf.open("collection.anki21b", "r") as raw_fp:
                        with dctx.stream_reader(raw_fp) as reader:
                            return _read_bounded_stream(
                                reader, MAX_APKG_DB_BYTES, label="Anki database"
                            )
                except ValidationError:
                    raise
                except Exception as exc:
                    raise ValidationError("Failed to decompress Anki collection.anki21b database.") from exc

            for candidate in ("collection.anki21", "collection.anki2"):
                if candidate in names:
                    with zf.open(candidate, "r") as fp:
                        return _read_bounded_stream(fp, MAX_APKG_DB_BYTES, label="Anki database")
    except zipfile.BadZipFile as exc:
        raise ValidationError("Invalid or corrupted .apkg archive.") from exc

    raise ValidationError("No Anki collection database found inside .apkg archive.")


def parse_apkg_bytes(data: bytes) -> tuple[list[ApkgCard], list[str]]:
    """纯手写解析 Anki .apkg（zipfile + sqlite3 + 可选 zstandard），返回 (cards, warnings)。"""
    db_bytes = _extract_apkg_sqlite_bytes(data)
    if not db_bytes.startswith(b"SQLite format 3\x00"):
        raise ValidationError("Extracted Anki collection is not a valid SQLite database.")

    cards: list[ApkgCard] = []
    skipped_incomplete = 0
    warnings: list[str] = []

    with tempfile.TemporaryDirectory(prefix="opentutor_apkg_") as tmpdir:
        db_path = Path(tmpdir) / "collection.sqlite"
        db_path.write_bytes(db_bytes)
        try:
            with closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)) as conn:
                cursor = conn.execute("SELECT flds, tags FROM notes LIMIT ?", (MAX_APKG_CARDS + 1,))
                rows = cursor.fetchall()
        except sqlite3.Error as exc:
            raise ValidationError("Failed to read notes from Anki SQLite database.") from exc

    if len(rows) > MAX_APKG_CARDS:
        warnings.append(f"apkg_truncated_at:{MAX_APKG_CARDS}")
        rows = rows[:MAX_APKG_CARDS]

    for raw_flds, raw_tags in rows:
        parts = str(raw_flds or "").split("\x1f")
        cleaned_fields = [_clean_anki_html(part) for part in parts]
        tags = [
            tag.strip()[:80]
            for tag in str(raw_tags or "").strip().split()
            if tag.strip() and tag.strip().lower() not in _APKG_SYSTEM_TAGS
        ][:10]

        if not cleaned_fields or not cleaned_fields[0]:
            skipped_incomplete += 1
            continue

        first_field = cleaned_fields[0]
        is_cloze = bool(_CLOZE_RE.search(first_field))
        extra_fields = [f for f in cleaned_fields[2:] if f]
        extra_text = "\n".join(extra_fields).strip() or None

        if is_cloze:
            front_cloze, cloze_answers = _extract_cloze(first_field)
            second_field = cleaned_fields[1] if len(cleaned_fields) > 1 else ""
            back_text = "；".join(cloze_answers).strip() if cloze_answers else second_field
            if not front_cloze or not back_text:
                skipped_incomplete += 1
                continue
            combined_extra = "\n".join(x for x in (second_field if cloze_answers else "", extra_text or "") if x).strip() or None
            cards.append(
                ApkgCard(
                    front=front_cloze,
                    back=back_text,
                    is_cloze=True,
                    tags=tags,
                    extra=combined_extra,
                )
            )
        else:
            if len(cleaned_fields) < 2 or not cleaned_fields[1]:
                skipped_incomplete += 1
                continue
            cards.append(
                ApkgCard(
                    front=first_field,
                    back=cleaned_fields[1],
                    is_cloze=False,
                    tags=tags,
                    extra=extra_text,
                )
            )

    if skipped_incomplete > 0:
        warnings.append(f"apkg_skipped_incomplete:{skipped_incomplete}")
    if not cards:
        raise ValidationError("No valid cards found inside .apkg archive.")
    return cards, warnings


def apkg_cards_to_problem_items(cards: list[ApkgCard]) -> list[dict[str, Any]]:
    """将解析出的 Anki 卡片转换为题库导入标准条目。"""
    items: list[dict[str, Any]] = []
    for card in cards:
        items.append(
            {
                "question": card.front,
                "question_type": "fill_blank" if card.is_cloze else "short_answer",
                "options": None,
                "correct_answer": card.back,
                "explanation": card.extra,
                "knowledge_points": card.tags,
                "difficulty_layer": 2,
            }
        )
    return items


def apkg_cards_to_flashcards(
    cards: list[ApkgCard],
    *,
    course_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """将解析出的 Anki 卡片转换为与 flashcard_store / queue_builder 完全对齐的闪卡字典。"""
    cid_str = str(course_id)
    out: list[dict[str, Any]] = []
    for card in cards:
        back = f"{card.back}\n\n{card.extra}".strip() if card.extra else card.back
        out.append(
            {
                "id": str(uuid.uuid4()),
                "course_id": cid_str,
                "front": card.front,
                "back": back,
                "difficulty": "medium",
                "knowledge_points": list(card.tags),
                "fsrs": {
                    "difficulty": 5.0,
                    "stability": 0.0,
                    "reps": 0,
                    "lapses": 0,
                    "state": "new",
                    "due": None,
                },
            }
        )
    return out


def _detect_image_magic(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def prepare_image_for_vlm(filename: str | None, data: bytes) -> dict[str, str]:
    """校验图片大小/magic bytes，并用 Pillow 纠正旋转、限尺寸后统一导出 JPEG/PNG base64。"""
    if not data:
        raise ValidationError("Uploaded image is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationError(f"Image exceeds size limit ({MAX_IMAGE_BYTES // (1024 * 1024)}MB).")
    if _detect_image_magic(data) is None:
        raise ValidationError(
            f"Invalid image file signature for '{filename or 'image'}'. Supported: PNG, JPEG, WebP."
        )

    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValidationError("Pillow is not installed on the server.") from exc

    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            w, h = img.size
            if max(w, h) > MAX_IMAGE_LONG_EDGE:
                scale = MAX_IMAGE_LONG_EDGE / float(max(w, h))
                img = img.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.Resampling.LANCZOS,
                )
            has_alpha = img.mode in {"RGBA", "LA"} or (
                img.mode == "P" and "transparency" in img.info
            )
            out = io.BytesIO()
            if has_alpha:
                img.convert("RGBA").save(out, format="PNG", optimize=True)
                media_type = "image/png"
            else:
                img.convert("RGB").save(out, format="JPEG", quality=88, optimize=True)
                media_type = "image/jpeg"
            b64 = base64.b64encode(out.getvalue()).decode("ascii")
            return {"data": b64, "media_type": media_type}
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("Failed to decode or process uploaded image.") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


def _is_vision_unsupported_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    msg = str(exc).lower()
    vision_keywords = (
        "image_url",
        "vision",
        "multimodal",
        "does not support image",
        "images are not supported",
        "unknown variant `image_url`",
        "invalid content type",
        "expected a string",
    )
    if any(kw in msg for kw in vision_keywords):
        return True
    if status == 400 and ("image" in msg or "content" in msg):
        return True
    return False


async def extract_problems_from_image(
    image_payload: dict[str, str],
    *,
    filename: str | None = None,
    timeout_seconds: float = 120.0,
    is_cancelled: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """通过多模态 VLM 从图片中直接提取结构化题目列表；不支持视觉时恢复主模型健康态。"""
    try:
        client = get_llm_client()
    except Exception as exc:
        raise LLMUnavailableError("Image question extraction requires a configured vision LLM provider.") from exc
    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError("Image question extraction requires a real vision LLM provider.")

    if is_cancelled is not None and is_cancelled():
        from services.practice.importer import ImportJobCancelledError

        raise ImportJobCancelledError("Import parsing job was cancelled.")

    user_msg = (
        f"Extract all exam/practice questions from the attached image"
        f"{f' ({filename})' if filename else ''} into the required JSON array."
    )

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(
                _VLM_EXTRACT_PROMPT,
                user_msg,
                images=[image_payload],
                temperature=0.0,
            ),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Vision LLM question extraction timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        if _is_vision_unsupported_error(exc):
            # 显式恢复主模型健康态，避免非视觉模型返回 400 误触发全局熔断
            if hasattr(client, "mark_healthy"):
                client.mark_healthy()
            raise ValidationError(
                "Current LLM provider/model does not support image vision input. "
                "Please switch to a vision-capable model (e.g. Gemini, GPT-4o, Claude, Qwen-VL) in Settings."
            ) from exc
        logger.warning("VLM image extraction failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Vision LLM question extraction is temporarily unavailable.") from exc

    from libs.text_utils import parse_llm_json

    parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    if isinstance(parsed, dict):
        for key in ("items", "questions", "problems"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


async def extract_answers_from_image(
    image_payload: dict[str, str],
    *,
    filename: str | None = None,
    timeout_seconds: float = 120.0,
    is_cancelled: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """通过多模态 VLM 从扫描件答案页中提取结构化 (chapter_hint, question_no, answer, explanation) 列表。"""
    try:
        client = get_llm_client()
    except Exception as exc:
        raise LLMUnavailableError("Image answer extraction requires a configured vision LLM provider.") from exc
    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError("Image answer extraction requires a real vision LLM provider.")

    if is_cancelled is not None and is_cancelled():
        from services.practice.importer import ImportJobCancelledError

        raise ImportJobCancelledError("Import parsing job was cancelled.")

    user_msg = (
        f"Extract all numbered answers and solutions from the attached answer-key image"
        f"{f' ({filename})' if filename else ''} into the required JSON array."
    )

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(
                _VLM_ANSWER_EXTRACT_PROMPT,
                user_msg,
                images=[image_payload],
                temperature=0.0,
            ),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Vision LLM answer extraction timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        if _is_vision_unsupported_error(exc):
            if hasattr(client, "mark_healthy"):
                client.mark_healthy()
            raise ValidationError(
                "Current LLM provider/model does not support image vision input. "
                "Please switch to a vision-capable model (e.g. Gemini, GPT-4o, Claude, Qwen-VL) in Settings."
            ) from exc
        logger.warning("VLM image answer extraction failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Vision LLM answer extraction is temporarily unavailable.") from exc

    from libs.text_utils import parse_llm_json

    parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    if isinstance(parsed, dict):
        for key in ("items", "answers", "solutions"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


async def extract_markdown_from_image(
    image_payload: dict[str, str],
    *,
    filename: str | None = None,
    timeout_seconds: float = 120.0,
    is_cancelled: Callable[[], bool] | None = None,
) -> str:
    """通过多模态 VLM 将单页扫描件高保真转写为干净 Markdown + 标准 LaTeX（未配置 MinerU 时的兜底通道）。"""
    try:
        client = get_llm_client()
    except Exception as exc:
        raise LLMUnavailableError("Image OCR requires a configured vision LLM provider.") from exc
    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError("Image OCR requires a real vision LLM provider.")

    if is_cancelled is not None and is_cancelled():
        from services.practice.importer import ImportJobCancelledError

        raise ImportJobCancelledError("Import parsing job was cancelled.")

    user_msg = (
        f"Transcribe the attached scanned page"
        f"{f' ({filename})' if filename else ''} into clean Markdown with standard LaTeX math."
    )

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(
                _VLM_MARKDOWN_PROMPT,
                user_msg,
                images=[image_payload],
                temperature=0.0,
            ),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Vision LLM OCR timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        if _is_vision_unsupported_error(exc):
            if hasattr(client, "mark_healthy"):
                client.mark_healthy()
            raise ValidationError(
                "Current LLM provider/model does not support image vision input. "
                "Please configure a MinerU API Token or switch to a vision-capable model in Settings."
            ) from exc
        logger.warning("VLM markdown OCR failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Vision LLM OCR is temporarily unavailable.") from exc

    return (raw or "").strip() if isinstance(raw, str) else ""
