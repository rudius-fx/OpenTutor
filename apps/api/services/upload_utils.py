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
    return "\n".join(_docx_block_lines(doc.element.body, doc))


def _docx_block_lines(parent_elm, parent_obj) -> list[str]:
    """按文档原始顺序提取段落与表格文本（表格不再被甩到文末）。

    - 题库类 Word 常把选项代码、输入输出样例、提交代码放在表格单元格内，
      必须与前后段落按原顺序交错，否则题干/选项/答案会彻底脱节；
    - 合并单元格按底层 ``w:tc`` 去重；单元格内嵌套表格递归展开；
    - 单行多列的数据表仍以 `` | `` 连接，含多行内容的单元格逐行输出。
    """
    from docx.oxml.ns import qn  # type: ignore[import-untyped]
    from docx.table import Table  # type: ignore[import-untyped]
    from docx.text.paragraph import Paragraph  # type: ignore[import-untyped]

    lines: list[str] = []
    for child in parent_elm.iterchildren():
        if child.tag == qn("w:p"):
            text = Paragraph(child, parent_obj).text.strip()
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
                    cell_lines = _docx_block_lines(cell._tc, cell)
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
