"""File upload, URL scraping, and ingestion pipeline endpoints."""

import asyncio
import hashlib
import logging
import mimetypes
import os
import re
import uuid
import weakref
from pathlib import Path

from fastapi import APIRouter, Depends, UploadFile, File, Form, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.exceptions import AppError, ConflictError, PermissionDeniedError, ValidationError, NotFoundError
from database import get_db, async_session
from models.ingestion import IngestionJob
from models.user import User
from services.ingestion.pipeline import run_ingestion_pipeline
from services.agent.background_runtime import track_background_task
from services.auth.dependency import get_current_user
from services.course_access import get_course_or_404

import socket  # noqa: F401 — re-exported for test monkeypatching compatibility

from routers.upload_processing import (  # noqa: F401 — re-exported for consumers
    _safe_filename,
    _validate_url,
    _validate_url_dns,
    _normalize_scrape_url,
    _load_scrape_fixture_html,
    _derive_filename,
    _fetch_canvas_with_auth,
    _background_auto_generate,
    _background_import_canvas_quizzes,
    _background_embed,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_reconcile_course_locks: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = weakref.WeakValueDictionary()
_markdown_sync_locks: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = weakref.WeakValueDictionary()


def _get_reconcile_lock(course_id: uuid.UUID) -> asyncio.Lock:
    """按课程维度懒初始化串行锁，防止批量同步笔记并发触发 SQLite 写锁冲突或重复 LLM 调用。"""
    lock = _reconcile_course_locks.get(course_id)
    if lock is None:
        lock = asyncio.Lock()
        _reconcile_course_locks[course_id] = lock
    return lock


def _get_markdown_sync_lock(course_id: uuid.UUID) -> asyncio.Lock:
    """按课程维度串行化 Markdown 推送写库，防止并发推送触发 TOCTOU 重复插入。"""
    lock = _markdown_sync_locks.get(course_id)
    if lock is None:
        lock = asyncio.Lock()
        _markdown_sync_locks[course_id] = lock
    return lock


async def _reconcile_unassigned_chapters_bg(course_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """内容树变动后后台增量协调：仅对未归属或失效孤儿题目/闪卡寻找合适新章节，原有有效归属绝不动。"""
    lock = _get_reconcile_lock(course_id)
    async with lock:
        try:
            import database
            from services.content.chapter_assignment import reconcile_course_chapters

            async with database.async_session() as bg_db:
                report = await reconcile_course_chapters(
                    bg_db,
                    course_id,
                    user_id=user_id,
                    mode="unassigned_only",
                    use_llm=True,
                )
                await bg_db.commit()
                if report["problems_assigned"] > 0 or report["flashcards_assigned"] > 0:
                    logger.info(
                        "Background chapter reconciliation for course %s assigned %d problem(s), %d flashcard(s)",
                        course_id,
                        report["problems_assigned"],
                        report["flashcards_assigned"],
                    )
        except Exception:
            logger.exception("Background chapter reconciliation failed for course %s", course_id)


@router.post("/upload", summary="Upload a file", description="Upload a document and run the 7-step ingestion pipeline.")
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    course_id: str = Form(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload any file -> 7-step ingestion pipeline -> content tree."""
    try:
        cid = uuid.UUID(course_id)
    except ValueError as e:
        raise ValidationError("Invalid course_id") from e

    await get_course_or_404(db, cid, user_id=user.id)

    if not file.filename:
        raise ValidationError("No filename provided")

    supported_exts = {".pdf", ".pptx", ".ppt", ".docx", ".doc", ".html", ".htm", ".txt", ".md"}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in supported_exts:
        raise ValidationError(f"Unsupported file type: {ext}. Supported: {', '.join(supported_exts)}")

    from services.upload_utils import read_upload_bounded

    file_bytes = await read_upload_bounded(
        file,
        max_bytes=settings.max_upload_size_mb * 1024 * 1024,
        too_large_message="File too large",
    )

    # Validate magic bytes match declared extension for binary formats
    import filetype as ft
    detected = ft.guess(file_bytes)
    _MAGIC_EXT_MAP = {
        "application/pdf": {".pdf"},
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": {".pptx"},
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {".docx"},
        "application/zip": {".pptx", ".docx"},  # Office files are ZIP-based
    }
    if detected and detected.mime in _MAGIC_EXT_MAP:
        allowed_exts = _MAGIC_EXT_MAP[detected.mime]
        if ext not in allowed_exts:
            logger.warning(
                "SECURITY | MIME_MISMATCH | declared_ext=%s | detected_mime=%s | filename=%s",
                ext, detected.mime, file.filename,
            )
            raise ValidationError(
                f"File content ({detected.mime}) does not match extension ({ext})"
            )

    os.makedirs(settings.upload_dir, exist_ok=True)
    safe_name = re.sub(r"[^\w.\-]", "_", os.path.basename(file.filename)) or "unnamed"
    # Each attempt owns its source file, even when another course uploaded the
    # same bytes. Content deduplication belongs to the ingestion pipeline.
    safe_name = safe_name.encode("utf-8")[:200].decode("utf-8", errors="ignore")
    save_path = os.path.join(settings.upload_dir, f"{uuid.uuid4().hex}_{safe_name}")
    await asyncio.to_thread(Path(save_path).write_bytes, file_bytes)

    try:
        job = await run_ingestion_pipeline(
            db=db,
            user_id=user.id,
            file_path=save_path,
            filename=file.filename,
            course_id=cid,
            file_bytes=file_bytes,
        )
        await db.commit()
    except Exception:  # noqa: BLE001 — cleanup must run for every failure, then re-raise
        # Any ingestion failure must delete this attempt's file, then the
        # original error is re-raised so it is not swallowed.
        logger.exception("Ingestion failed; removing the saved upload")
        try:
            os.remove(save_path)
        except OSError:
            logger.warning("Failed to clean up uploaded file: %s", save_path)
        raise

    if job.status == "failed":
        # Clean up on logical failure too
        try:
            os.remove(save_path)
        except OSError:
            pass
        raise AppError(job.error_message or "Ingestion failed")

    if job.file_path != save_path:
        # A completed duplicate retains its original source. Remove only this
        # attempt's unused copy after the transaction has succeeded.
        Path(save_path).unlink(missing_ok=True)

    is_test_request = request is not None and hasattr(request.app.state, "test_session_factory")
    if (job.nodes_created or 0) > 0 and not is_test_request:
        track_background_task(asyncio.create_task(_background_embed(cid, job.id, user_id=user.id)))
        track_background_task(asyncio.create_task(_reconcile_unassigned_chapters_bg(cid, user.id)))

    return {
        "status": "ok",
        "file": file.filename,
        "job_id": str(job.id),
        "category": job.content_category,
        "dispatched_to": job.dispatched_to,
        "nodes_created": job.nodes_created or 0,
        "course_id": str(cid),
    }


@router.post("/url", summary="Scrape a URL", description="Fetch content from a URL and run it through the ingestion pipeline.")
async def scrape_url(
    request: Request,
    url: str = Form(...),
    course_id: str = Form(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Scrape a URL -> ingestion pipeline -> content tree."""
    from libs.url_validation import validate_url, validate_url_dns

    url = _normalize_scrape_url(url)
    fixture_html = _load_scrape_fixture_html(url)
    if fixture_html is not None:
        logger.info("Using local scrape fixture for %s", url)
    if fixture_html is None:
        validate_url(url)
        await validate_url_dns(url)
    try:
        cid = uuid.UUID(course_id)
    except ValueError as e:
        raise ValidationError("Invalid course_id") from e

    await get_course_or_404(db, cid, user_id=user.id)

    from services.scraper.canvas_detector import detect_canvas_url

    canvas_info = detect_canvas_url(url)
    pre_fetched = fixture_html
    requires_auth = False

    if canvas_info.is_canvas and fixture_html is None:
        requires_auth = True
        logger.info("Canvas URL detected: %s (course_id=%s, page=%s)",
                     canvas_info.domain, canvas_info.course_id, canvas_info.page_type)

    filename = _derive_filename(url)

    # Pass session_name for authenticated Canvas API access
    from routers.scrape import _default_session_name as _dsn
    scrape_session_name = None
    if canvas_info.is_canvas:
        scrape_session_name = _dsn(user.id, canvas_info.domain)

    job = await run_ingestion_pipeline(
        db=db,
        user_id=user.id,
        url=url,
        filename=filename,
        course_id=cid,
        pre_fetched_html=pre_fetched,
        session_name=scrape_session_name,
    )
    await db.commit()

    if job.status == "failed":
        error_msg = job.error_message or "Scrape failed"
        if requires_auth and not pre_fetched:
            error_msg = (
                f"Canvas URL requires authentication. "
                f"Please login to {canvas_info.domain} first via Settings -> Canvas Login, "
                f"then retry. Original error: {error_msg}"
            )
        raise AppError(error_msg)

    is_test_request = request is not None and hasattr(request.app.state, "test_session_factory")
    if (job.nodes_created or 0) > 0 and not is_test_request:
        track_background_task(asyncio.create_task(_background_embed(cid, job.id, user_id=user.id)))
        track_background_task(asyncio.create_task(_reconcile_unassigned_chapters_bg(cid, user.id)))

    # Auto-ingest discovered Canvas files (PDFs, docs) in background,
    # then link PDFs to topics, summarize titles, and auto-generate notes.
    canvas_file_urls = getattr(job, "_canvas_file_urls", [])
    files_discovered = len(canvas_file_urls)
    if canvas_file_urls and canvas_info.is_canvas and scrape_session_name and not is_test_request:
        from routers.upload_processing import start_background_canvas_pipeline
        start_background_canvas_pipeline(
            user_id=user.id, course_id=cid,
            canvas_file_urls=canvas_file_urls,
            scrape_session_name=scrape_session_name,
            canvas_domain=canvas_info.domain,
        )
        logger.info("Queued %d Canvas files for background ingestion + auto-processing", files_discovered)

    # Auto-import Canvas quiz questions as PracticeProblem records
    canvas_quiz_questions = getattr(job, "_canvas_quiz_questions", [])
    if canvas_quiz_questions and not is_test_request:
        track_background_task(asyncio.create_task(
            _background_import_canvas_quizzes(
                course_id=cid,
                quiz_questions=canvas_quiz_questions,
            )
        ))
        logger.info("Queued %d Canvas quiz questions for import", len(canvas_quiz_questions))

    return {
        "status": "ok",
        "url": url,
        "job_id": str(job.id),
        "category": job.content_category,
        "nodes_created": job.nodes_created or 0,
        "course_id": str(cid),
        "is_canvas": canvas_info.is_canvas,
        "canvas_auth_used": requires_auth and pre_fetched is not None,
        "files_discovered": files_discovered,
        "quiz_questions_queued": len(canvas_quiz_questions),
    }


@router.get("/jobs/{course_id}", summary="List ingestion jobs", description="Return all ingestion jobs for a course with status and progress.")
async def list_ingestion_jobs(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List ingestion jobs for a course."""
    await get_course_or_404(db, course_id, user_id=user.id)
    result = await db.execute(
        select(IngestionJob)
        .where(IngestionJob.course_id == course_id)
        .order_by(IngestionJob.created_at.desc())
    )
    jobs = result.scalars().all()
    return [
        {
            "id": str(j.id),
            "filename": j.original_filename,
            "source_type": j.source_type,
            "category": j.content_category,
            "status": j.status,
            "phase_label": j.phase_label,
            "progress_percent": j.progress_percent,
            "embedding_status": j.embedding_status,
            "nodes_created": j.nodes_created,
            "error_message": j.error_message,
            "dispatched_to": j.dispatched_to,
            "created_at": j.created_at.isoformat(),
            "updated_at": j.updated_at.isoformat() if j.updated_at else None,
        }
        for j in jobs
    ]


@router.get("/files/by-course/{course_id}", summary="List course files", description="Return uploaded files for a course that completed ingestion.")
async def list_course_files(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List uploaded files for a course."""
    await get_course_or_404(db, course_id, user_id=user.id)

    result = await db.execute(
        select(IngestionJob)
        .where(
            IngestionJob.course_id == course_id,
            IngestionJob.user_id == user.id,
            IngestionJob.status == "completed",
            IngestionJob.file_path.isnot(None),
        )
        .order_by(IngestionJob.created_at.desc())
    )
    jobs = result.scalars().all()
    return [
        {
            "id": str(job.id),
            "job_id": str(job.id),
            "filename": job.original_filename,
            "file_name": job.original_filename,
            "mime_type": job.mime_type,
            "created_at": job.created_at.isoformat() if job.created_at else None,
        }
        for job in jobs
    ]


@router.post("/image", summary="Upload an image", description="Upload an image for chat context such as a math problem photo.")
async def upload_image(
    file: UploadFile = File(...),
    course_id: str = Form(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload an image for chat context (e.g., math problem photo)."""
    import base64

    try:
        cid = uuid.UUID(course_id)
    except ValueError as e:
        raise ValidationError("Invalid course_id") from e

    await get_course_or_404(db, cid, user_id=user.id)

    if not file.filename:
        raise ValidationError("No filename provided")

    supported_types = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    content_type = file.content_type or ""
    if content_type not in supported_types:
        ext = os.path.splitext(file.filename)[1].lower()
        ext_to_mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
        content_type = ext_to_mime.get(ext, "")
        if content_type not in supported_types:
            raise ValidationError("Unsupported image type. Supported: JPEG, PNG, WebP, GIF")

    from services.upload_utils import read_upload_bounded

    max_image_size = 10 * 1024 * 1024  # 10MB
    file_bytes = await read_upload_bounded(
        file,
        max_bytes=max_image_size,
        too_large_message="Image too large (max 10MB)",
    )

    file_hash = hashlib.sha256(file_bytes).hexdigest()[:16]
    os.makedirs(settings.upload_dir, exist_ok=True)
    safe_name = re.sub(r"[^\w.\-]", "_", os.path.basename(file.filename)) or "unnamed"
    safe_name = safe_name[:255]
    save_path = os.path.join(settings.upload_dir, f"img_{file_hash}_{safe_name}")
    await asyncio.to_thread(Path(save_path).write_bytes, file_bytes)

    b64_data = base64.b64encode(file_bytes).decode("utf-8")

    return {
        "status": "ok",
        "filename": file.filename,
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "base64": b64_data,
        "media_type": content_type,
        "course_id": str(cid),
    }


@router.get("/files/{job_id}", summary="Download an uploaded file", description="Serve an uploaded file by ingestion job ID for preview.")
async def get_uploaded_file(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Serve an uploaded file for preview (e.g., PDF viewer)."""
    result = await db.execute(
        select(IngestionJob).where(
            IngestionJob.id == job_id,
            IngestionJob.user_id == user.id,
        )
    )
    job = result.scalar_one_or_none()
    if not job or not job.file_path:
        raise NotFoundError("File")

    file_path = Path(job.file_path).resolve()
    upload_dir = Path(settings.upload_dir).resolve()
    if not file_path.is_relative_to(upload_dir):
        raise PermissionDeniedError("Access denied")

    if not file_path.exists():
        raise NotFoundError("File on disk")

    media_type = mimetypes.guess_type(job.original_filename or "")[0] or "application/octet-stream"

    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        filename=job.original_filename,
    )


class MarkdownPushRequest(BaseModel):
    course_id: str
    path: str = Field(..., min_length=1, max_length=500)
    content: str = Field(..., min_length=1)
    replace: bool = True
    archive_old_problems: bool = False
    auto_generate: bool = False
    dry_run: bool = False
    force: bool = False


def _normalize_markdown_path(raw_path: str) -> str:
    """规范化逻辑路径并拦截路径穿越或绝对盘符路径。"""
    normalized = raw_path.strip().replace("\\", "/")
    if re.match(r"^[a-zA-Z]:/", normalized):
        raise ValidationError("Invalid path: drive-prefixed absolute paths are not allowed")
    normalized = normalized.lstrip("/")
    if not normalized or len(normalized) > 500:
        raise ValidationError("Invalid path: must be non-empty and at most 500 characters")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise ValidationError("Invalid path: relative traversal segments are not allowed")
    return "/".join(parts)


@router.post(
    "/markdown",
    summary="Push markdown content as JSON",
    description="Ingest or update a Markdown note for a course by logical path without triggering LLM auto-generation by default.",
)
async def push_markdown(
    body: MarkdownPushRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """以 JSON 推送单篇 Markdown 笔记，默认只更新内容树、保留既有题目与学习进度。"""
    from models.content import CourseContentTree
    from services.embedding.registry import is_noop_provider
    from services.ingestion.dispatch import (
        SyncGateBlockedError,
        replace_markdown_content_nodes,
    )
    from services.ingestion.sync_gate import (
        record_sync_run,
        strip_internal_report_fields,
        supersede_pending_blocked_runs,
    )

    try:
        cid = uuid.UUID(body.course_id)
    except ValueError as exc:
        raise ValidationError("Invalid course_id") from exc

    await get_course_or_404(db, cid, user_id=user.id)

    norm_path = _normalize_markdown_path(body.path)
    normalized_content = body.content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized_content.strip():
        raise ValidationError("Markdown content cannot be empty")

    max_bytes = min(settings.max_upload_size_mb, 5) * 1024 * 1024
    content_bytes = normalized_content.encode("utf-8")
    if len(content_bytes) > max_bytes:
        raise ValidationError(f"Markdown content too large (max {max_bytes // (1024 * 1024)}MB)")

    content_hash = hashlib.sha256(content_bytes).hexdigest()

    async with _get_markdown_sync_lock(cid):
        existing_node_id = (
            await db.execute(
                select(CourseContentTree.id)
                .where(
                    CourseContentTree.course_id == cid,
                    CourseContentTree.source_file == norm_path,
                    CourseContentTree.retired_at.is_(None),
                )
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing_node_id is not None and not body.replace:
            raise ConflictError(f"Markdown path already exists: {norm_path}")

        # 内容哈希幂等短路：内容未变且不要求预检/强制/归档旧题/重新生成时，零副作用直接返回
        if (
            existing_node_id is not None
            and not body.dry_run
            and not body.force
            and not body.archive_old_problems
            and not body.auto_generate
        ):
            latest_job = (
                await db.execute(
                    select(IngestionJob)
                    .where(
                        IngestionJob.user_id == user.id,
                        IngestionJob.course_id == cid,
                        IngestionJob.original_filename == norm_path,
                        IngestionJob.source_type == "markdown",
                        IngestionJob.status == "completed",
                    )
                    .order_by(IngestionJob.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_job is not None and latest_job.content_hash == content_hash:
                superseded_cnt = await supersede_pending_blocked_runs(
                    db,
                    course_id=cid,
                    source_file=norm_path,
                )
                if superseded_cnt > 0:
                    await db.commit()
                return {
                    "status": "unchanged",
                    "course_id": str(cid),
                    "path": norm_path,
                    "job_id": str(latest_job.id),
                    "nodes_created": 0,
                    "nodes_inserted": 0,
                    "nodes_updated": 0,
                    "nodes_retired": 0,
                    "nodes_replaced": 0,
                    "archived_problems": 0,
                    "relinked_problems": 0,
                    "relinked_progress": 0,
                }

        try:
            replace_res = await replace_markdown_content_nodes(
                db,
                course_id=cid,
                source_file=norm_path,
                normalized_content=normalized_content,
                archive_old_problems=body.archive_old_problems,
                dry_run=body.dry_run,
                force=body.force,
            )
        except SyncGateBlockedError as blocked_exc:
            blocked_run = await record_sync_run(
                db,
                course_id=cid,
                source_file=norm_path,
                status="blocked",
                force=body.force,
                verdict=blocked_exc.verdict,
                pending_payload={
                    "normalized_content": normalized_content,
                    "content_hash": content_hash,
                    "file_size": len(content_bytes),
                    "archive_old_problems": bool(body.archive_old_problems),
                    "auto_generate": bool(body.auto_generate),
                },
                supersede_previous_blocked=True,
            )
            await db.commit()
            report = strip_internal_report_fields(blocked_exc.verdict.report())
            return JSONResponse(
                status_code=409,
                content={
                    "code": "sync_blocked",
                    "status": 409,
                    "message": (
                        f"Sync blocked for '{norm_path}': {len(report.get('blockers', []))} "
                        f"referenced section(s) would lose bindings or have low match confidence. "
                        f"Review and approve in the OpenTutor course page, or retry with force=true."
                    ),
                    "sync_run_id": str(blocked_run.id),
                    "report": report,
                },
            )

        if body.dry_run:
            await db.commit()
            return {
                "status": "dry_run",
                "course_id": str(cid),
                "path": norm_path,
                "sync_run_id": replace_res["sync_run_id"],
                "report": strip_internal_report_fields(replace_res["verdict"].report()),
            }

        noop_embed = is_noop_provider()
        job = await _record_markdown_ingestion_job(
            db,
            user_id=user.id,
            course_id=cid,
            norm_path=norm_path,
            normalized_content=normalized_content,
            content_size=len(content_bytes),
            content_hash=content_hash,
            replace_res=replace_res,
            noop_embed=noop_embed,
        )
        await db.commit()
        await db.refresh(job)

    _schedule_markdown_post_tasks(
        request,
        cid=cid,
        user_id=user.id,
        job_id=job.id,
        replace_res=replace_res,
        noop_embed=noop_embed,
        auto_generate=body.auto_generate,
    )

    return {
        "status": "ok",
        "course_id": str(cid),
        "path": norm_path,
        "job_id": str(job.id),
        "sync_run_id": replace_res["sync_run_id"],
        "needs_review": bool(replace_res["verdict"].report()["needs_review"]),
        "nodes_created": replace_res["nodes_created"],
        "nodes_inserted": replace_res["nodes_inserted"],
        "nodes_updated": replace_res["nodes_updated"],
        "nodes_retired": replace_res["nodes_retired"],
        "nodes_replaced": replace_res["nodes_replaced"],
        "archived_problems": replace_res["archived_problems"],
        "relinked_problems": replace_res["relinked_problems"],
        "relinked_progress": replace_res["relinked_progress"],
    }


async def _record_markdown_ingestion_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    norm_path: str,
    normalized_content: str,
    content_size: int,
    content_hash: str,
    replace_res: dict,
    noop_embed: bool,
) -> IngestionJob:
    """在当前事务内写入 Markdown 同步的 IngestionJob（仅 flush，不私自 commit）。"""
    # A1：写入新 IngestionJob 前清理同 (user_id, course_id, content_hash) 的旧 hash，
    # 保留历史记录并兼容上游 uq_ingestion_job_user_course_hash 唯一约束（支持笔记回退/force 重推）
    await db.execute(
        IngestionJob.__table__.update()
        .where(
            IngestionJob.user_id == user_id,
            IngestionJob.course_id == course_id,
            IngestionJob.content_hash == content_hash,
        )
        .values(content_hash=None)
    )
    job = IngestionJob(
        user_id=user_id,
        source_type="markdown",
        original_filename=norm_path,
        mime_type="text/markdown",
        file_size=content_size,
        content_hash=content_hash,
        course_id=course_id,
        course_preset=True,
        content_category="notes",
        classification_method="markdown_push",
        status="completed" if noop_embed else "embedding",
        progress_percent=100 if noop_embed else 90,
        phase_label="Ready" if noop_embed else "Building semantic index",
        embedding_status="skipped" if noop_embed else "pending",
        nodes_created=replace_res["nodes_created"],
        dispatched=True,
        dispatched_to={"content_tree": replace_res["nodes_created"]},
        extracted_markdown=normalized_content,
    )
    db.add(job)
    await db.flush()
    return job


def _schedule_markdown_post_tasks(
    request: Request | None,
    *,
    cid: uuid.UUID,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    replace_res: dict,
    noop_embed: bool,
    auto_generate: bool,
) -> None:
    """事务提交并释放课程锁后，派发嵌入、未归属章节重排与可选自动生成后台任务。"""
    is_test_request = request is not None and hasattr(request.app.state, "test_session_factory")
    if is_test_request:
        return
    if not noop_embed and replace_res["nodes_created"] > 0:
        track_background_task(asyncio.create_task(_background_embed(cid, job_id, user_id=user_id)))
    if replace_res["nodes_created"] > 0:
        track_background_task(asyncio.create_task(_reconcile_unassigned_chapters_bg(cid, user_id)))
    if auto_generate and replace_res["nodes"]:
        from services.ingestion.auto_generation import _auto_generate_learning_content

        nodes_snapshot = list(replace_res["nodes"])

        async def _run_auto_gen() -> None:
            await asyncio.sleep(1)
            try:
                async with async_session() as bg_db:
                    await _auto_generate_learning_content(bg_db, cid, user_id, nodes_snapshot)
                    await bg_db.commit()
            except Exception:
                logger.exception("Markdown push background auto-generation failed")

        track_background_task(asyncio.create_task(_run_auto_gen()))


# ── D7 高风险同步待审卡片与右侧抽屉接口 ──


from schemas.sync_review import (
    ApplySyncRunResponse,
    DismissSyncRunResponse,
    PendingSyncRunDetail,
    PendingSyncRunListResponse,
)

@router.get(
    "/sync-runs/{course_id}",
    response_model=PendingSyncRunListResponse,
    summary="List pending high-risk sync runs for a course (D7)",
)
async def list_course_pending_sync_runs(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.ingestion.sync_review import list_pending_sync_runs

    await get_course_or_404(db, course_id, user_id=user.id)
    data = await list_pending_sync_runs(db, course_id=course_id)
    return PendingSyncRunListResponse(**data)


@router.get(
    "/sync-runs/{course_id}/{run_id}",
    response_model=PendingSyncRunDetail,
    summary="Get structured diff detail for a pending sync run (D7)",
)
async def get_course_pending_sync_run_detail(
    course_id: uuid.UUID,
    run_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.ingestion.sync_review import get_sync_run_detail

    await get_course_or_404(db, course_id, user_id=user.id)
    data = await get_sync_run_detail(db, course_id=course_id, run_id=run_id)
    return PendingSyncRunDetail(**data)


@router.post(
    "/sync-runs/{course_id}/{run_id}/apply",
    response_model=ApplySyncRunResponse,
    summary="Approve and apply a blocked sync run with force=true (D7)",
)
async def apply_course_pending_sync_run(
    course_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.embedding.registry import is_noop_provider
    from services.ingestion.dispatch import replace_markdown_content_nodes
    from services.ingestion.sync_review import mark_sync_run_approved, prepare_apply_sync_run

    await get_course_or_404(db, course_id, user_id=user.id)

    async with _get_markdown_sync_lock(course_id):
        run, payload = await prepare_apply_sync_run(db, course_id=course_id, run_id=run_id)
        normalized_content = payload["normalized_content"]
        content_bytes = normalized_content.encode("utf-8")
        content_hash = payload.get("content_hash") or hashlib.sha256(content_bytes).hexdigest()
        archive_old_problems = bool(payload.get("archive_old_problems", False))
        auto_generate = bool(payload.get("auto_generate", False))

        replace_res = await replace_markdown_content_nodes(
            db,
            course_id=course_id,
            source_file=run.source_file,
            normalized_content=normalized_content,
            archive_old_problems=archive_old_problems,
            dry_run=False,
            force=True,
            exclude_run_id=run.id,
        )
        noop_embed = is_noop_provider()
        job = await _record_markdown_ingestion_job(
            db,
            user_id=user.id,
            course_id=course_id,
            norm_path=run.source_file,
            normalized_content=normalized_content,
            content_size=int(payload.get("file_size") or len(content_bytes)),
            content_hash=content_hash,
            replace_res=replace_res,
            noop_embed=noop_embed,
        )
        mark_sync_run_approved(run, applied_run_id=replace_res["sync_run_id"])
        await db.commit()
        await db.refresh(job)

    _schedule_markdown_post_tasks(
        request,
        cid=course_id,
        user_id=user.id,
        job_id=job.id,
        replace_res=replace_res,
        noop_embed=noop_embed,
        auto_generate=auto_generate,
    )

    return ApplySyncRunResponse(
        status="approved",
        run_id=str(run.id),
        applied_run_id=replace_res["sync_run_id"],
        course_id=str(course_id),
        source_file=run.source_file,
        job_id=str(job.id),
        nodes_created=replace_res["nodes_created"],
        nodes_inserted=replace_res["nodes_inserted"],
        nodes_updated=replace_res["nodes_updated"],
        nodes_retired=replace_res["nodes_retired"],
        archived_problems=replace_res["archived_problems"],
    )


@router.post(
    "/sync-runs/{course_id}/{run_id}/dismiss",
    response_model=DismissSyncRunResponse,
    summary="Dismiss a blocked sync run without applying changes (D7)",
)
async def dismiss_course_pending_sync_run(
    course_id: uuid.UUID,
    run_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.ingestion.sync_review import dismiss_sync_run

    await get_course_or_404(db, course_id, user_id=user.id)
    async with _get_markdown_sync_lock(course_id):
        data = await dismiss_sync_run(db, course_id=course_id, run_id=run_id)
        await db.commit()
    return DismissSyncRunResponse(**data)
