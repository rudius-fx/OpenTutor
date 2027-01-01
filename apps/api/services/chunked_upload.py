"""v0.29.0 4MB 分片上传与课程已上传源文件管理服务。

特性：
- 彻底规避 Nginx client_max_body_size 413 限制，支持 200MB+ 大文件；
- 流式 1MB 块合并落盘到仓库外 ``settings.upload_dir``，绝不整文件常驻内存；
- 复用 ``GeneratedAsset(asset_type="upload_session" | "uploaded_source")``，零 SQLite schema 变更；
- 24h 超时废弃分片目录惰性清理 + 严格路径穿越校验 + ``user_id`` 归属隔离。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import math
from pathlib import Path
import re
import shutil
import uuid
import weakref
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.exceptions import NotFoundError, ValidationError
from models.generated_asset import GeneratedAsset
from services.course_access import get_course_or_404
from services.upload_utils import inspect_pdf_file, read_upload_bounded

logger = logging.getLogger(__name__)

CHUNK_SIZE_BYTES = 4 * 1024 * 1024  # 4 MB
MAX_CHUNKED_FILE_BYTES = 200 * 1024 * 1024  # 200 MB
UPLOAD_SESSION_TTL_HOURS = 24
_MERGE_COPY_BYTES = 1024 * 1024  # 1 MB

ALLOWED_CHUNKED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".csv",
    ".xlsx",
    ".apkg",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
}

ASSET_TYPE_UPLOAD_SESSION = "upload_session"
ASSET_TYPE_UPLOADED_SOURCE = "uploaded_source"

_UPLOAD_SESSION_LOCKS: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


def _get_session_lock(session_id: uuid.UUID) -> asyncio.Lock:
    lock = _UPLOAD_SESSION_LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _UPLOAD_SESSION_LOCKS[session_id] = lock
    return lock


def _upload_root() -> Path:
    root = Path(settings.upload_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_filename(filename: str) -> str:
    base = Path(filename or "upload.bin").name
    cleaned = re.sub(r"[^\w.\-]", "_", base).strip("._")
    if not cleaned:
        cleaned = "upload.bin"
    return cleaned[:120]


def _chunk_dir(session_id: uuid.UUID) -> Path:
    root = _upload_root()
    target = (root / "_chunks" / str(session_id)).resolve()
    if not target.is_relative_to(root):
        raise ValidationError("Invalid upload session path.")
    return target


def _source_path(
    course_id: uuid.UUID | None,
    source_id: uuid.UUID,
    safe_name: str,
    *,
    user_id: uuid.UUID | None = None,
) -> Path:
    root = _upload_root()
    if course_id is not None:
        target = (root / "sources" / str(course_id) / f"{source_id}_{safe_name}").resolve()
    else:
        owner_bucket = str(user_id) if user_id is not None else "shared"
        target = (root / "sources" / "_user" / owner_bucket / f"{source_id}_{safe_name}").resolve()
    if not target.is_relative_to(root):
        raise ValidationError("Invalid upload target path.")
    return target


async def cleanup_stale_upload_sessions(db: AsyncSession, *, ttl_hours: int = UPLOAD_SESSION_TTL_HOURS) -> int:
    """惰性清理超过 TTL 的未完成分片会话记录与磁盘临时分片目录。"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=ttl_hours)
    rows = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.asset_type == ASSET_TYPE_UPLOAD_SESSION,
                GeneratedAsset.created_at < cutoff,
            )
        )
    ).scalars().all()
    cleaned = 0
    for row in rows:
        try:
            cdir = _chunk_dir(row.id)
            if cdir.exists():
                await asyncio.to_thread(shutil.rmtree, cdir, True)
            await db.delete(row)
            cleaned += 1
        except Exception:
            logger.warning("Failed to cleanup stale upload session %s", row.id, exc_info=True)
    if cleaned:
        await db.commit()
    return cleaned


async def create_upload_session(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
    filename: str,
    total_size: int,
    content_type: str | None = None,
) -> dict[str, Any]:
    if course_id is not None:
        await get_course_or_404(db, course_id, user_id=user_id)
    await cleanup_stale_upload_sessions(db)

    if total_size <= 0:
        raise ValidationError("File size must be positive.")
    if total_size > MAX_CHUNKED_FILE_BYTES:
        raise ValidationError(
            f"File exceeds maximum chunked upload limit ({MAX_CHUNKED_FILE_BYTES // (1024 * 1024)}MB)."
        )

    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_CHUNKED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file extension '{ext or '(none)'}'. Supported: {', '.join(sorted(ALLOWED_CHUNKED_EXTENSIONS))}."
        )

    safe_name = _safe_filename(filename)
    total_chunks = max(1, math.ceil(total_size / CHUNK_SIZE_BYTES))
    session_id = uuid.uuid4()
    cdir = _chunk_dir(session_id)
    await asyncio.to_thread(cdir.mkdir, parents=True, exist_ok=True)

    asset = GeneratedAsset(
        id=session_id,
        user_id=user_id,
        course_id=course_id,
        asset_type=ASSET_TYPE_UPLOAD_SESSION,
        title=f"upload:{safe_name}"[:200],
        content={
            "status": "uploading",
            "filename": filename[:200],
            "safe_name": safe_name,
            "ext": ext,
            "content_type": content_type or "",
            "total_size": int(total_size),
            "chunk_size": CHUNK_SIZE_BYTES,
            "total_chunks": total_chunks,
            "received_chunks": [],
        },
    )
    db.add(asset)
    await db.commit()
    return {
        "session_id": str(session_id),
        "chunk_size": CHUNK_SIZE_BYTES,
        "total_chunks": total_chunks,
        "max_file_bytes": MAX_CHUNKED_FILE_BYTES,
    }


async def _get_owned_session_or_404(
    db: AsyncSession, session_id: uuid.UUID, user_id: uuid.UUID
) -> GeneratedAsset:
    row = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == session_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == ASSET_TYPE_UPLOAD_SESSION,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(resource="upload_session", resource_id=str(session_id))
    return row


async def save_upload_chunk(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    chunk_index: int,
    file: UploadFile,
) -> dict[str, Any]:
    session_row = await _get_owned_session_or_404(db, session_id, user_id)
    meta = dict(session_row.content or {})
    if meta.get("status") != "uploading":
        raise ValidationError("Upload session is already completed or closed.")
    total_chunks = int(meta.get("total_chunks") or 0)
    if chunk_index < 0 or chunk_index >= total_chunks:
        raise ValidationError(f"Invalid chunk index {chunk_index} (expected 0..{total_chunks - 1}).")

    data = await read_upload_bounded(
        file,
        max_bytes=CHUNK_SIZE_BYTES + 64 * 1024,
        too_large_message=f"Chunk exceeds limit ({CHUNK_SIZE_BYTES // (1024 * 1024)}MB).",
    )
    if not data:
        raise ValidationError("Uploaded chunk is empty.")

    cdir = _chunk_dir(session_id)
    await asyncio.to_thread(cdir.mkdir, parents=True, exist_ok=True)
    part_path = cdir / f"part_{chunk_index:06d}.bin"
    await asyncio.to_thread(part_path.write_bytes, data)

    received = set(int(i) for i in (meta.get("received_chunks") or []))
    received.add(chunk_index)
    meta["received_chunks"] = sorted(received)
    session_row.content = meta
    await db.commit()
    return {
        "session_id": str(session_id),
        "chunk_index": chunk_index,
        "received_count": len(received),
        "total_chunks": total_chunks,
    }


def _merge_chunks_streaming(
    cdir: Path,
    total_chunks: int,
    dest_path: Path,
    *,
    expected_size: int,
    max_bytes: int,
    expected_sha256: str | None = None,
) -> tuple[int, str]:
    """流式 1MB 块合并分片并校验总字节数与 SHA-256，防止内存暴涨或体积篡改。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".merging")
    hasher = hashlib.sha256()
    written = 0
    try:
        with open(tmp_path, "wb") as out_f:
            for idx in range(total_chunks):
                part_path = cdir / f"part_{idx:06d}.bin"
                if not part_path.exists():
                    raise ValidationError(f"Missing chunk {idx} of {total_chunks}.")
                with open(part_path, "rb") as in_f:
                    while True:
                        block = in_f.read(_MERGE_COPY_BYTES)
                        if not block:
                            break
                        written += len(block)
                        if written > max_bytes:
                            raise ValidationError(
                                f"Merged file exceeds safety limit ({max_bytes // (1024 * 1024)}MB)."
                            )
                        hasher.update(block)
                        out_f.write(block)
        if written != expected_size:
            raise ValidationError(
                f"Merged file size ({written} bytes) does not match declared total_size ({expected_size} bytes)."
            )
        digest = hasher.hexdigest()
        if expected_sha256 and digest != expected_sha256.strip().lower():
            raise ValidationError("Merged file SHA-256 checksum mismatch.")
        tmp_path.replace(dest_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return written, digest


async def complete_upload_session(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    lock = _get_session_lock(session_id)
    async with lock:
        session_row = await _get_owned_session_or_404(db, session_id, user_id)
        meta = dict(session_row.content or {})
        if meta.get("status") != "uploading":
            raise ValidationError("Upload session has already been completed or cancelled.")

        total_chunks = int(meta.get("total_chunks") or 0)
        expected_size = int(meta.get("total_size") or 0)
        safe_name = str(meta.get("safe_name") or "upload.bin")
        filename = str(meta.get("filename") or safe_name)
        ext = str(meta.get("ext") or Path(safe_name).suffix.lower())
        course_id = session_row.course_id

        # 先落库抢占 completing 状态，杜绝并发完成/取消引发的 TOCTOU
        claiming_meta = dict(meta)
        claiming_meta["status"] = "completing"
        session_row.content = claiming_meta
        await db.commit()

        source_id = uuid.uuid4()
        cdir = _chunk_dir(session_id)
        dest_path = _source_path(course_id, source_id, safe_name, user_id=user_id)

        try:
            size_bytes, sha256_hex = await asyncio.to_thread(
                _merge_chunks_streaming,
                cdir,
                total_chunks,
                dest_path,
                expected_size=expected_size,
                max_bytes=MAX_CHUNKED_FILE_BYTES,
                expected_sha256=expected_sha256,
            )

            pdf_info: dict[str, Any] | None = None
            if ext == ".pdf":
                pdf_info = await asyncio.to_thread(inspect_pdf_file, dest_path)

            completed_meta = dict(claiming_meta)
            completed_meta["status"] = "completed"
            completed_meta["source_id"] = str(source_id)
            session_row.content = completed_meta

            source_asset = GeneratedAsset(
                id=source_id,
                user_id=user_id,
                course_id=course_id,
                asset_type=ASSET_TYPE_UPLOADED_SOURCE,
                title=filename[:200],
                content={
                    "filename": filename[:200],
                    "safe_name": safe_name,
                    "ext": ext,
                    "size_bytes": size_bytes,
                    "sha256": sha256_hex,
                    "disk_path": str(dest_path),
                    "pdf_info": pdf_info,
                },
            )
            db.add(source_asset)
            await db.commit()
            await db.refresh(source_asset)
        except Exception:
            # 异常时先清理已落盘的孤儿目标文件，再回滚并恢复会话状态为 uploading，保留分片供重试
            if dest_path.exists():
                try:
                    await asyncio.to_thread(dest_path.unlink)
                except OSError:
                    logger.warning("Failed to remove orphan merged upload %s", dest_path, exc_info=True)
            await db.rollback()
            try:
                fresh_row = (
                    await db.execute(
                        select(GeneratedAsset).where(
                            GeneratedAsset.id == session_id,
                            GeneratedAsset.user_id == user_id,
                            GeneratedAsset.asset_type == ASSET_TYPE_UPLOAD_SESSION,
                        )
                    )
                ).scalar_one_or_none()
                if fresh_row is not None and isinstance(fresh_row.content, dict):
                    if fresh_row.content.get("status") == "completing":
                        restored_meta = dict(fresh_row.content)
                        restored_meta["status"] = "uploading"
                        fresh_row.content = restored_meta
                        await db.commit()
            except Exception:
                logger.warning("Failed to restore upload session %s to uploading", session_id, exc_info=True)
                await db.rollback()
            raise

        # 仅在 DB commit 成功后清理临时分片目录，避免 DB 提交失败导致分片永久丢失
        try:
            await asyncio.to_thread(shutil.rmtree, cdir, True)
        except Exception:
            logger.warning("Post-commit cleanup failed for chunk dir %s", cdir, exc_info=True)

        return _serialize_uploaded_source(source_asset)


async def abort_upload_session(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
) -> dict[str, Any]:
    lock = _get_session_lock(session_id)
    async with lock:
        session_row = await _get_owned_session_or_404(db, session_id, user_id)
        cdir = _chunk_dir(session_id)
        if cdir.exists():
            await asyncio.to_thread(shutil.rmtree, cdir, True)
        await db.delete(session_row)
        await db.commit()
        return {"session_id": str(session_id), "aborted": True}


def _serialize_uploaded_source(asset: GeneratedAsset) -> dict[str, Any]:
    c = asset.content if isinstance(asset.content, dict) else {}
    return {
        "source_id": str(asset.id),
        "course_id": str(asset.course_id) if asset.course_id is not None else None,
        "filename": str(c.get("filename") or asset.title or "upload.bin"),
        "ext": str(c.get("ext") or ""),
        "size_bytes": int(c.get("size_bytes") or 0),
        "sha256": str(c.get("sha256") or ""),
        "pdf_info": c.get("pdf_info"),
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
    }


async def create_inline_text_source(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
    title: str,
    content: str,
) -> GeneratedAsset:
    """将用户粘贴的纯文本落盘为标准 uploaded_source 资产，完全复用断点续跑与导入管道。"""
    cleaned_title = (title or "pasted_text").strip()[:180] or "pasted_text"
    filename = cleaned_title if cleaned_title.lower().endswith(".txt") else f"{cleaned_title}.txt"
    safe_name = _safe_filename(filename)
    if not safe_name.lower().endswith(".txt"):
        safe_name = f"{safe_name}.txt"
    source_id = uuid.uuid4()
    dest_path = _source_path(course_id, source_id, safe_name, user_id=user_id)
    raw_bytes = (content or "").encode("utf-8")
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    def _write_disk() -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw_bytes)

    await asyncio.to_thread(_write_disk)

    source_asset = GeneratedAsset(
        id=source_id,
        user_id=user_id,
        course_id=course_id,
        asset_type=ASSET_TYPE_UPLOADED_SOURCE,
        title=filename[:200],
        content={
            "filename": filename[:200],
            "safe_name": safe_name,
            "ext": ".txt",
            "size_bytes": len(raw_bytes),
            "sha256": sha256_hex,
            "disk_path": str(dest_path),
            "mime_type": "text/plain",
            "pdf_info": None,
            "is_inline_text": True,
        },
    )
    db.add(source_asset)
    await db.flush()
    return source_asset


async def list_uploaded_sources(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    if course_id is not None:
        await get_course_or_404(db, course_id, user_id=user_id)
        scope_cond = GeneratedAsset.course_id == course_id
    else:
        scope_cond = GeneratedAsset.course_id.is_(None)
    # 扩大 SQL 查询窗口以跳过临时粘贴文本源，防止挤占真实已上传文件列表
    fetch_limit = max(limit * 4, limit)
    rows = (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                scope_cond,
                GeneratedAsset.asset_type == ASSET_TYPE_UPLOADED_SOURCE,
            )
            .order_by(GeneratedAsset.created_at.desc())
            .limit(fetch_limit)
        )
    ).scalars().all()
    items: list[dict[str, Any]] = []
    for row in rows:
        content_dict = row.content if isinstance(row.content, dict) else {}
        if content_dict.get("is_inline_text") is True:
            continue
        disk_path = content_dict.get("disk_path")
        if disk_path and Path(disk_path).exists():
            items.append(_serialize_uploaded_source(row))
            if len(items) >= limit:
                break
    return items


async def get_owned_uploaded_source_or_404(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
    source_id: uuid.UUID,
) -> tuple[GeneratedAsset, Path]:
    scope_cond = (
        GeneratedAsset.course_id == course_id
        if course_id is not None
        else GeneratedAsset.course_id.is_(None)
    )
    row = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == source_id,
                GeneratedAsset.user_id == user_id,
                scope_cond,
                GeneratedAsset.asset_type == ASSET_TYPE_UPLOADED_SOURCE,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(resource="uploaded_source", resource_id=str(source_id))
    disk_path_raw = (row.content or {}).get("disk_path") if isinstance(row.content, dict) else None
    if not disk_path_raw:
        raise NotFoundError(resource="uploaded_source_file", resource_id=str(source_id))
    file_path = Path(str(disk_path_raw)).resolve()
    if not file_path.is_relative_to(_upload_root()) or not file_path.exists():
        raise NotFoundError(resource="uploaded_source_file", resource_id=str(source_id))
    return row, file_path
