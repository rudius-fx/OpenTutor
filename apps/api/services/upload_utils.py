"""共享文件上传有界读取与基础文档（PDF / DOCX）文本提取工具。

v0.28.0 架构收敛（P1-1）：
- 统一替换全站多处重复或无界的 ``UploadFile.read()``，避免大文件直接撑爆内存；
- 统一大小上限默认与 ``settings.max_upload_size_mb`` 对齐；
- 抽离共享的 PDF / DOCX 安全校验与文本提取函数，供题库导入与资料处理复用。
"""

from __future__ import annotations

import io
from pathlib import Path
import threading
import zipfile

from fastapi import UploadFile

from config import settings
from libs.exceptions import ValidationError

DEFAULT_UPLOAD_CHUNK_BYTES = 256 * 1024  # 256 KB
DEFAULT_MAX_PDF_PAGES = 1000
DEFAULT_MAX_DOCX_ENTRIES = 500
DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB
# PDFium C 扩展非线程安全，必须通过模块级锁串行化渲染调用以杜绝多线程 SIGSEGV
_PDFIUM_RENDER_LOCK = threading.Lock()


def get_default_max_upload_bytes() -> int:
    """返回全局默认上传字节上限（与 settings.max_upload_size_mb 对齐，至少 50MB）。"""
    return max(50, int(getattr(settings, "max_upload_size_mb", 50) or 50)) * 1024 * 1024


async def read_upload_bounded(
    file: UploadFile,
    *,
    max_bytes: int | None = None,
    chunk_bytes: int = DEFAULT_UPLOAD_CHUNK_BYTES,
    too_large_message: str | None = None,
) -> bytes:
    """分块流式读取上传文件，超过上限时立即中止并抛出 ValidationError（HTTP 422）。"""
    limit = max_bytes if max_bytes is not None else get_default_max_upload_bytes()
    buffer = bytearray()
    while True:
        chunk = await file.read(chunk_bytes)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            msg = too_large_message or (
                f"Uploaded file exceeds size limit ({max(1, limit // (1024 * 1024))}MB)."
            )
            raise ValidationError(msg)
    return bytes(buffer)


def extract_docx_text_from_bytes(
    data: bytes,
    *,
    max_entries: int = DEFAULT_MAX_DOCX_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES,
) -> str:
    """带 zip-bomb 安全校验的 .docx 字节流文本提取。"""
    if not data.startswith(b"PK"):
        raise ValidationError("Invalid .docx file signature.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise ValidationError(f".docx archive contains too many entries (max {max_entries}).")
            total_uncompressed = sum(info.file_size for info in infos)
            if total_uncompressed > max_uncompressed_bytes:
                limit_mb = max(1, max_uncompressed_bytes // (1024 * 1024))
                raise ValidationError(f".docx uncompressed size exceeds safety limit ({limit_mb}MB).")
            if not any(info.filename.startswith("word/") for info in infos):
                raise ValidationError("Invalid .docx structure: missing word/ directory.")
    except zipfile.BadZipFile as exc:
        raise ValidationError("Corrupted .docx archive.") from exc

    try:
        from docx import Document  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("python-docx is not installed on the server.") from exc

    doc = Document(io.BytesIO(data))
    dominant_color = _detect_docx_dominant_color(doc.element.body)
    return "\n".join(_docx_block_lines(doc.element.body, doc, dominant_color=dominant_color))


_OMML_LATEX_SYMBOLS = {
    "−": "-",
    "×": r"\times ",
    "÷": r"\div ",
    "⋅": r"\cdot ",
    "·": r"\cdot ",
    "±": r"\pm ",
    "≤": r"\le ",
    "≥": r"\ge ",
    "≠": r"\ne ",
    "≈": r"\approx ",
    "∞": r"\infty ",
    "∑": r"\sum ",
    "∏": r"\prod ",
    "∫": r"\int ",
    "→": r"\to ",
    "∈": r"\in ",
    "%": r"\%",
    "\u00a0": " ",
}

_OMML_LATEX_FUNCS = frozenset(
    {
        "log",
        "ln",
        "lg",
        "sin",
        "cos",
        "tan",
        "cot",
        "sec",
        "csc",
        "lim",
        "max",
        "min",
        "exp",
        "det",
        "gcd",
        "arg",
        "sup",
        "inf",
    }
)


def _omml_format_base(base: str) -> str:
    """将常见函数名底数（如 log/lim/sin）规范为 LaTeX 正体命令（\\log），其余保持花括号包裹。"""
    stripped = base.strip()
    if stripped in _OMML_LATEX_FUNCS:
        return rf"\{stripped}"
    return f"{{{base}}}"


def _omml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _omml_children(el) -> list:
    return [c for c in el if isinstance(c.tag, str)]


def _omml_child(children: list, name: str):
    return next((c for c in children if _omml_local_name(c.tag) == name), None)


def _omml_run_text(run_elm) -> str:
    text = "".join(t.text or "" for t in run_elm.iter() if _omml_local_name(t.tag) == "t")
    return "".join(_OMML_LATEX_SYMBOLS.get(ch, ch) for ch in text)


def _omml_to_latex(el) -> str:
    """Best-effort OMML (Office Math) → LaTeX.

    Handles the constructs that show up in question-bank docs: runs, sub/sup,
    fractions, radicals, delimiters, bars, and simple n-ary operators. Anything
    else falls back to concatenating its children so text is never lost.
    """
    name = _omml_local_name(el.tag)
    if name == "t":
        return el.text or ""
    if name == "r":
        return _omml_run_text(el)

    children = _omml_children(el)

    def _part(child_name: str) -> str:
        child = _omml_child(children, child_name)
        return _omml_to_latex(child) if child is not None else ""

    if name == "sSub":
        return f"{_omml_format_base(_part('e'))}_{{{_part('sub')}}}"
    if name == "sSup":
        return f"{_omml_format_base(_part('e'))}^{{{_part('sup')}}}"
    if name == "sSubSup":
        return f"{_omml_format_base(_part('e'))}_{{{_part('sub')}}}^{{{_part('sup')}}}"
    if name == "f":
        return rf"\frac{{{_part('num')}}}{{{_part('den')}}}"
    if name == "rad":
        degree = _part("deg")
        body = _part("e")
        return rf"\sqrt[{degree}]{{{body}}}" if degree.strip() else rf"\sqrt{{{body}}}"
    if name == "bar":
        return rf"\overline{{{_part('e')}}}"
    if name == "d":
        beg, end = "(", ")"
        dpr = _omml_child(children, "dPr")
        if dpr is not None:
            for c in dpr.iter():
                local = _omml_local_name(c.tag)
                if local == "begChr":
                    beg = c.get(_omml_val_attr(c)) or beg
                elif local == "endChr":
                    end = c.get(_omml_val_attr(c)) or end
        inner = "".join(_omml_to_latex(c) for c in children if _omml_local_name(c.tag) == "e")
        return rf"\left{beg} {inner} \right{end}"
    if name == "nary":
        symbol = "\\sum"
        nary_pr = _omml_child(children, "naryPr")
        if nary_pr is not None:
            for c in nary_pr.iter():
                if _omml_local_name(c.tag) == "chr":
                    ch = c.get(_omml_val_attr(c)) or ""
                    symbol = _OMML_LATEX_SYMBOLS.get(ch, "\\sum").strip() or "\\sum"
        sub = _part("sub")
        sup = _part("sup")
        body = _part("e")
        return f"{symbol}_{{{sub}}}^{{{sup}}}{{{body}}}"
    if name == "func":
        fname = _part("fName").strip()
        prefix = rf"\{fname}" if fname in _OMML_LATEX_FUNCS else fname
        return f"{prefix}{{{_part('e')}}}"

    return "".join(_omml_to_latex(c) for c in children)


def _omml_val_attr(el) -> str:
    """The ``m:val`` attribute name on an OMML property element."""
    return next((a for a in el.attrib if _omml_local_name(a) == "val"), "val")


def _parse_hex_rgb(val: str | None) -> tuple[int, int, int] | None:
    s = str(val or "").strip().lstrip("#").upper()
    if len(s) != 6:
        return None
    try:
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return None


def _is_accent_hex_color(val: str | None) -> bool:
    """判断 6 位十六进制颜色是否为显著强调色（排除黑/白/中性灰与接近纯白的浅色）。"""
    rgb = _parse_hex_rgb(val)
    if rgb is None:
        return False
    r, g, b = rgb
    spread = max(r, g, b) - min(r, g, b)
    # 饱和度差值 >= 45 且非极浅近白（避免误标正文黑/深灰/浅灰水印）
    return spread >= 45 and not (r > 235 and g > 235 and b > 235)


def _is_non_white_shading(val: str | None) -> bool:
    s = str(val or "").strip().lstrip("#").upper()
    if not s or s in {"AUTO", "NONE", "CLEAR", "FFFFFF"}:
        return False
    rgb = _parse_hex_rgb(s)
    if rgb is None:
        return False
    r, g, b = rgb
    return not (r > 242 and g > 242 and b > 242)


def _detect_docx_dominant_color(body_elm) -> str | None:
    """统计文档正文最常见的显式字体颜色（若某彩色占全部非空 run 超过 50%，则视为主体色而非强调色）。"""
    from collections import Counter
    from docx.oxml.ns import qn  # type: ignore[import-untyped]

    counts: Counter[str] = Counter()
    total = 0
    for run_elm in body_elm.iter(qn("w:r")):
        txt = (run_elm.text or "").strip()
        if not txt:
            continue
        total += 1
        rpr = run_elm.find(qn("w:rPr"))
        col_val = "AUTO"
        if rpr is not None:
            col_elm = rpr.find(qn("w:color"))
            if col_elm is not None:
                raw_v = str(col_elm.get(qn("w:val")) or "").strip().upper()
                if raw_v:
                    col_val = raw_v
        counts[col_val] += 1
    if total == 0:
        return None
    top_color, top_cnt = counts.most_common(1)[0]
    if top_cnt / total > 0.50:
        return top_color
    return None


def _is_docx_run_emphasized(run_elm, *, dominant_color: str | None = None) -> bool:
    """判断单个 w:r 是否带有彩色字体或高亮/底纹强调（常用于 Word 题库标答）。"""
    from docx.oxml.ns import qn  # type: ignore[import-untyped]

    rpr = run_elm.find(qn("w:rPr"))
    if rpr is None:
        return False

    hi_elm = rpr.find(qn("w:highlight"))
    if hi_elm is not None:
        hi_val = str(hi_elm.get(qn("w:val")) or "").strip().lower()
        if hi_val and hi_val not in {"none", "white"}:
            return True

    shd_elm = rpr.find(qn("w:shd"))
    if shd_elm is not None:
        if _is_non_white_shading(shd_elm.get(qn("w:fill"))):
            return True

    col_elm = rpr.find(qn("w:color"))
    if col_elm is not None:
        col_val = str(col_elm.get(qn("w:val")) or "").strip().upper()
        if col_val and col_val != "AUTO" and col_val != dominant_color:
            if _is_accent_hex_color(col_val):
                return True

    return False


def _wrap_mark_preserving_spaces(text: str) -> str:
    if not text or not text.strip():
        return text
    leading = len(text) - len(text.lstrip())
    trailing = len(text) - len(text.rstrip())
    core = text[leading : len(text) - trailing if trailing else len(text)]
    return f"{text[:leading]}<mark>{core}</mark>{text[len(text) - trailing:] if trailing else ''}"


def _docx_paragraph_text_with_math(p_elm, *, dominant_color: str | None = None) -> str:
    """Paragraph text in document order, with ``m:oMath`` inlined as ``$…$`` and visual emphasis wrapped in ``<mark>…</mark>``."""
    from docx.oxml.ns import qn  # type: ignore[import-untyped]

    segments: list[tuple[str, bool]] = []
    for child in p_elm.iterchildren():
        tag = child.tag
        if tag == qn("w:r"):
            txt = child.text or ""
            if txt:
                is_em = _is_docx_run_emphasized(child, dominant_color=dominant_color)
                if segments and segments[-1][1] == is_em:
                    segments[-1] = (segments[-1][0] + txt, is_em)
                else:
                    segments.append((txt, is_em))
        elif tag == qn("w:hyperlink"):
            txt = child.text or ""
            if txt:
                if segments and not segments[-1][1]:
                    segments[-1] = (segments[-1][0] + txt, False)
                else:
                    segments.append((txt, False))
        elif tag in (qn("m:oMath"), qn("m:oMathPara")):
            latex = _omml_to_latex(child).strip()
            if latex:
                seg = f"${latex}$"
                if segments and not segments[-1][1]:
                    segments[-1] = (segments[-1][0] + seg, False)
                else:
                    segments.append((seg, False))

    parts: list[str] = []
    for txt, is_em in segments:
        parts.append(_wrap_mark_preserving_spaces(txt) if is_em else txt)
    return "".join(parts)


def _docx_block_lines(parent_elm, parent_obj, *, dominant_color: str | None = None) -> list[str]:
    """按文档原始顺序提取段落与表格文本（表格不再被甩到文末）。

    - 题库类 Word 常把选项代码、输入输出样例、提交代码放在表格单元格内，
      必须与前后段落按原顺序交错，否则题干/选项/答案会彻底脱节；
    - 合并单元格按底层 ``w:tc`` 去重；单元格内嵌套表格递归展开；
    - 单行多列的数据表仍以 `` | `` 连接，含多行内容的单元格逐行输出；
    - 段落里的 OMML 公式（``m:oMath``）转成 ``$...$`` LaTeX 内联文本；
    - 段落里的彩色字体/背景高亮（如标红答案选项）统一以 ``<mark>...</mark>`` 保留，
      供拆题 LLM 识别标准答案，避免 Word 视觉标答丢失。
    """
    from docx.oxml.ns import qn  # type: ignore[import-untyped]
    from docx.table import Table  # type: ignore[import-untyped]

    lines: list[str] = []
    for child in parent_elm.iterchildren():
        if child.tag == qn("w:p"):
            text = _docx_paragraph_text_with_math(child, dominant_color=dominant_color).strip()
            if text:
                lines.append(text)
        elif child.tag == qn("w:tbl"):
            table = Table(child, parent_obj)
            for row in table.rows:
                seen_cells: list[object] = []
                cell_texts: list[str] = []
                for cell in row.cells:
                    if any(cell._tc is s for s in seen_cells):
                        continue
                    seen_cells.append(cell._tc)
                    cell_lines = _docx_block_lines(cell._tc, cell, dominant_color=dominant_color)
                    if cell_lines:
                        cell_texts.append("\n".join(cell_lines))
                if not cell_texts:
                    continue
                if len(cell_texts) > 1 and all("\n" not in c for c in cell_texts):
                    lines.append(" | ".join(cell_texts))
                else:
                    lines.extend(cell_texts)
    return lines


def extract_pdf_text_from_bytes(
    data: bytes,
    *,
    max_pages: int = DEFAULT_MAX_PDF_PAGES,
) -> str:
    """带文件头与页数上限保护的 .pdf 字节流文本提取。"""
    if not data.startswith(b"%PDF"):
        raise ValidationError("Invalid .pdf file signature.")
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("pypdf is not installed on the server.") from exc

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise ValidationError("Failed to read .pdf file.") from exc

    if len(reader.pages) > max_pages:
        raise ValidationError(f"PDF exceeds page limit (max {max_pages} pages).")

    chunks: list[str] = []
    for page in reader.pages:
        page_text = (page.extract_text() or "").strip()
        if page_text:
            chunks.append(page_text)
    return "\n\n".join(chunks)


def inspect_pdf_file(file_path: Path, *, sample_pages: int = 5) -> dict:
    """快速检测 PDF 页数与是否为纯图片扫描件（抽样前 N 页平均去空白字数 < 20 判定为扫描件）。"""
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("pypdf is not installed on the server.") from exc

    try:
        reader = PdfReader(str(file_path))
    except Exception as exc:
        raise ValidationError("Failed to inspect .pdf file.") from exc

    page_count = len(reader.pages)
    if page_count == 0:
        return {"page_count": 0, "is_scanned": False, "sample_chars_per_page": 0.0}

    checked = min(page_count, max(1, sample_pages))
    total_chars = 0
    for idx in range(checked):
        text = reader.pages[idx].extract_text() or ""
        total_chars += len("".join(text.split()))
    avg_chars = round(total_chars / checked, 1)
    return {
        "page_count": page_count,
        "is_scanned": avg_chars < 20.0,
        "sample_chars_per_page": avg_chars,
    }


def extract_pdf_pages_text(
    file_path: Path,
    page_start: int | None = None,
    page_end: int | None = None,
    *,
    max_pages: int | None = None,
) -> str:
    """从落盘 PDF 文件中按 1-based 页码范围抽取文本。"""
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("pypdf is not installed on the server.") from exc

    try:
        reader = PdfReader(str(file_path))
    except Exception as exc:
        raise ValidationError("Failed to read .pdf file.") from exc

    total_pages = len(reader.pages)
    if total_pages == 0:
        return ""
    start = 1 if page_start is None else int(page_start)
    end = total_pages if page_end is None else int(page_end)
    if start < 1 or end < start or end > total_pages:
        raise ValidationError(f"Invalid PDF page range: {start}-{end} (total {total_pages} pages).")
    if max_pages is not None and (end - start + 1) > max_pages:
        raise ValidationError(f"Selected PDF range exceeds page limit (max {max_pages} pages).")

    chunks: list[str] = []
    for idx in range(start - 1, end):
        page_text = (reader.pages[idx].extract_text() or "").strip()
        if page_text:
            chunks.append(page_text)
    return "\n\n".join(chunks)


def render_pdf_single_page_to_jpeg(
    file_path: Path,
    page_num: int,
    *,
    scale: float = 1.5,
    max_edge_px: int = 1600,
) -> bytes:
    """按需流式渲染单个 PDF 页面（1-based）为归一化 JPEG 字节，用完即释放显存/内存。"""
    if page_num < 1:
        raise ValidationError(f"Invalid PDF page number: {page_num}.")
    try:
        import pypdfium2 as pdfium  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("Server PDF renderer (pypdfium2) is not installed.") from exc

    try:
        from PIL import Image
    except ImportError as exc:
        raise ValidationError("Pillow is not installed on the server.") from exc

    with _PDFIUM_RENDER_LOCK:
        pdf = pdfium.PdfDocument(str(file_path))
        try:
            total_pages = len(pdf)
            if page_num > total_pages:
                raise ValidationError(f"Invalid PDF page number: {page_num} (total {total_pages} pages).")
            page = pdf[page_num - 1]
            bitmap = None
            try:
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil()
                if pil_img.mode != "RGB":
                    pil_img = pil_img.convert("RGB")
                w, h = pil_img.size
                longest = max(w, h)
                if longest > max_edge_px:
                    ratio = max_edge_px / float(longest)
                    pil_img = pil_img.resize(
                        (max(1, int(w * ratio)), max(1, int(h * ratio))),
                        Image.Resampling.LANCZOS,
                    )
                buf = io.BytesIO()
                pil_img.save(buf, format="JPEG", quality=85, optimize=True)
                pil_img.close()
                return buf.getvalue()
            finally:
                if bitmap is not None:
                    bitmap.close()
                page.close()
        finally:
            pdf.close()


def render_pdf_pages_to_jpeg(
    file_path: Path,
    page_start: int,
    page_end: int,
    *,
    max_pages: int | None = None,
    scale: float = 1.5,
    max_edge_px: int = 1600,
) -> list[tuple[int, bytes]]:
    """使用 pypdfium2（Apache-2.0）将指定页码范围渲染为归一化 JPEG 字节列表。"""
    if page_start < 1 or page_end < page_start:
        raise ValidationError(f"Invalid PDF page range: {page_start}-{page_end}.")
    if max_pages is not None and (page_end - page_start + 1) > max(1, int(max_pages)):
        raise ValidationError(
            f"Vision OCR range exceeds per-batch limit ({int(max_pages)} pages). Please import in batches."
        )

    try:
        import pypdfium2 as pdfium  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValidationError("Server PDF renderer (pypdfium2) is not installed.") from exc

    try:
        from PIL import Image
    except ImportError as exc:
        raise ValidationError("Pillow is not installed on the server.") from exc

    with _PDFIUM_RENDER_LOCK:
        pdf = pdfium.PdfDocument(str(file_path))
        results: list[tuple[int, bytes]] = []
        try:
            total_pages = len(pdf)
            if page_end > total_pages:
                raise ValidationError(
                    f"Invalid PDF page range: {page_start}-{page_end} (total {total_pages} pages)."
                )
            for page_num in range(page_start, page_end + 1):
                page = pdf[page_num - 1]
                bitmap = None
                try:
                    bitmap = page.render(scale=scale)
                    pil_img = bitmap.to_pil()
                    if pil_img.mode not in ("RGB", "L"):
                        pil_img = pil_img.convert("RGB")
                    elif pil_img.mode == "L":
                        pil_img = pil_img.convert("RGB")
                    w, h = pil_img.size
                    longest = max(w, h)
                    if longest > max_edge_px:
                        ratio = max_edge_px / float(longest)
                        pil_img = pil_img.resize(
                            (max(1, int(w * ratio)), max(1, int(h * ratio))),
                            Image.Resampling.LANCZOS,
                        )
                    buf = io.BytesIO()
                    pil_img.save(buf, format="JPEG", quality=85, optimize=True)
                    pil_img.close()
                    results.append((page_num, buf.getvalue()))
                finally:
                    if bitmap is not None:
                        bitmap.close()
                    page.close()
        finally:
            pdf.close()
        return results
