"""共享文件上传有界读取与基础文档（PDF / DOCX）文本提取工具。

v0.28.0 架构收敛（P1-1）：
- 统一替换全站多处重复或无界的 ``UploadFile.read()``，避免大文件直接撑爆内存；
- 统一大小上限默认与 ``settings.max_upload_size_mb`` 对齐；
- 抽离共享的 PDF / DOCX 安全校验与文本提取函数，供题库导入与资料处理复用。
"""

from __future__ import annotations

import io
import zipfile

from fastapi import UploadFile

from config import settings
from libs.exceptions import ValidationError

DEFAULT_UPLOAD_CHUNK_BYTES = 256 * 1024  # 256 KB
DEFAULT_MAX_PDF_PAGES = 1000
DEFAULT_MAX_DOCX_ENTRIES = 500
DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB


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
    lines: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            lines.append(text)
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)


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
