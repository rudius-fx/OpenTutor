"""v0.23.1 题库导入异步解析任务管理服务。

复用 ``GeneratedAsset(asset_type="quiz_import_job")`` 实现零 schema 变更的持久化进度追踪：
- 创建任务时先落库并 ``commit()``，再启动后台 ``asyncio.Task``（消除新会话读不到未提交行的竞态）；
- 任务内通过 ``asyncio.Lock`` 串行化短事务进度写库，等待 LLM 时绝不持有 SQLite 写锁；
- 自动适配 pytest 内存测试库（检测 ``db.get_bind()``），无需修改全局 ``database.async_session``；
- 支持取消、24h 旧终态任务清理、以及服务重启后的孤儿任务检测。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Literal
import uuid

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import database
from libs.datetime_utils import as_utc
from libs.exceptions import AppError, NotFoundError, ValidationError
from models.generated_asset import GeneratedAsset
from schemas.quiz import (
    ImportFailureResponse,
    ImportJobStatusResponse,
    ImportPreviewItem,
    ImportProblemsResponse,
    ProblemResponse,
)
from services.practice.importer import (
    ImportJobCancelledError,
    ImportResult,
    import_practice_problems,
)

logger = logging.getLogger(__name__)

IMPORT_JOB_ASSET_TYPE = "quiz_import_job"
ORPHAN_TIMEOUT_SECONDS = 30
CLEANUP_RETENTION_HOURS = 24
TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})

# 模块级强引用集合，防止 asyncio.Task 在运行期间被 GC 提前销毁
_ACTIVE_TASKS: dict[uuid.UUID, asyncio.Task[None]] = {}
_CANCELLED_JOB_IDS: set[uuid.UUID] = set()


def _resolve_session_factory(
    db: AsyncSession,
    explicit_factory: async_sessionmaker[AsyncSession] | None = None,
) -> async_sessionmaker[AsyncSession]:
    """返回供后台协程使用的 session_factory；在 pytest override 场景下自动绑定测试引擎。"""
    if explicit_factory is not None:
        return explicit_factory
    bind = getattr(db, "bind", None)
    if isinstance(bind, AsyncEngine) and bind is not database.engine:
        return async_sessionmaker(bind, class_=AsyncSession, expire_on_commit=False)
    return database.async_session


def serialize_import_result(res: ImportResult) -> ImportProblemsResponse:
    return ImportProblemsResponse(
        dry_run=res.dry_run,
        detected_format=res.detected_format,
        parser_used=res.parser_used,
        parsed_count=res.parsed_count,
        created_count=res.created_count,
        skipped_duplicates=res.skipped_duplicates,
        failed_items=[
            ImportFailureResponse(index=f.index, reason=f.reason, snippet=f.snippet)
            for f in res.failed_items
        ],
        preview_items=[ImportPreviewItem(**item) for item in res.preview_items],
        problems=[ProblemResponse.model_validate(p) for p in res.created_problems],
        coverage_summary=res.coverage_summary,
        solutions_completed=res.solutions_completed,
        warnings=res.warnings,
    )


def _asset_to_job_response(asset: GeneratedAsset) -> ImportJobStatusResponse:
    content = asset.content if isinstance(asset.content, dict) else {}
    raw_result = content.get("result")
    result_obj = (
        ImportProblemsResponse.model_validate(raw_result)
        if isinstance(raw_result, dict)
        else None
    )
    status = str(content.get("status") or "queued")
    if status not in {"queued", "running", "completed", "failed", "cancelled"}:
        status = "failed"
    return ImportJobStatusResponse(
        job_id=asset.id,
        course_id=asset.course_id,
        status=status,  # type: ignore[arg-type]
        total_chunks=int(content.get("total_chunks") or 0),
        completed_chunks=int(content.get("completed_chunks") or 0),
        failed_chunks=int(content.get("failed_chunks") or 0),
        parsed_count=int(content.get("parsed_count") or 0),
        parser_used=content.get("parser_used"),
        error=content.get("error"),
        result=result_obj,
        created_at=asset.created_at,
        updated_at=asset.updated_at,
    )


async def _cleanup_stale_jobs(db: AsyncSession, *, user_id: uuid.UUID) -> None:
    """清理当前用户超过 24 小时的终态导入任务（仅按 user_id + asset_type 过滤）。"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=CLEANUP_RETENTION_HOURS)
    rows = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == IMPORT_JOB_ASSET_TYPE,
                GeneratedAsset.updated_at < cutoff,
            )
        )
    ).scalars().all()
    stale_ids = [
        row.id
        for row in rows
        if isinstance(row.content, dict) and row.content.get("status") in TERMINAL_JOB_STATUSES
    ]
    if stale_ids:
        await db.execute(sa_delete(GeneratedAsset).where(GeneratedAsset.id.in_(stale_ids)))


async def _update_job_content(
    session_factory: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    updates: dict[str, Any],
) -> None:
    """以极短事务整体替换 GeneratedAsset.content 并显式刷新 UTC updated_at。"""
    async with session_factory() as job_db:
        asset = (
            await job_db.execute(
                select(GeneratedAsset).where(
                    GeneratedAsset.id == job_id,
                    GeneratedAsset.asset_type == IMPORT_JOB_ASSET_TYPE,
                )
            )
        ).scalar_one_or_none()
        if asset is None:
            return
        existing = asset.content if isinstance(asset.content, dict) else {}
        asset.content = {**existing, **updates}
        asset.updated_at = datetime.now(timezone.utc)
        await job_db.commit()


async def _run_import_job(
    job_id: uuid.UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    course_id: uuid.UUID,
    items: list[dict[str, Any]] | None,
    raw_text: str | None,
    input_format: str,
    content_node_id: uuid.UUID | None,
    assignment_mode: Literal["auto", "fixed"],
    skip_duplicates: bool,
    check_coverage: bool,
    use_llm_parser: bool,
    auto_complete_solutions: bool,
    source_priority: str,
    source_label: str | None,
    filename: str | None,
    image_payload: dict[str, str] | None = None,
    pre_warnings: list[str] | None = None,
) -> None:
    write_lock = asyncio.Lock()

    def _is_cancelled() -> bool:
        return job_id in _CANCELLED_JOB_IDS

    async def _on_progress(
        completed_chunks: int,
        total_chunks: int,
        parsed_count: int,
        failed_chunks: int,
    ) -> None:
        if _is_cancelled():
            return
        async with write_lock:
            await _update_job_content(
                session_factory,
                job_id,
                {
                    "status": "running",
                    "total_chunks": total_chunks,
                    "completed_chunks": completed_chunks,
                    "failed_chunks": failed_chunks,
                    "parsed_count": parsed_count,
                },
            )

    try:
        if _is_cancelled():
            await _update_job_content(session_factory, job_id, {"status": "cancelled"})
            return

        async with write_lock:
            await _update_job_content(session_factory, job_id, {"status": "running"})

        async with session_factory() as parse_db:
            result = await import_practice_problems(
                parse_db,
                course_id=course_id,
                items=items,
                raw_text=raw_text,
                input_format=input_format,
                content_node_id=content_node_id,
                assignment_mode=assignment_mode,
                skip_duplicates=skip_duplicates,
                dry_run=True,
                check_coverage=check_coverage,
                use_llm_parser=use_llm_parser,
                auto_complete_solutions=auto_complete_solutions,
                source_priority=source_priority,
                source_label=source_label,
                filename=filename,
                image_payload=image_payload,
                pre_warnings=pre_warnings,
                on_progress=_on_progress,
                is_cancelled=_is_cancelled,
            )

        if _is_cancelled():
            async with write_lock:
                await _update_job_content(session_factory, job_id, {"status": "cancelled"})
            return

        serialized = serialize_import_result(result)
        async with write_lock:
            await _update_job_content(
                session_factory,
                job_id,
                {
                    "status": "completed",
                    "parsed_count": serialized.parsed_count,
                    "parser_used": serialized.parser_used,
                    "error": None,
                    "result": serialized.model_dump(mode="json"),
                },
            )
    except (ImportJobCancelledError, asyncio.CancelledError):
        async with write_lock:
            await _update_job_content(session_factory, job_id, {"status": "cancelled"})
    except AppError as exc:
        async with write_lock:
            await _update_job_content(
                session_factory,
                job_id,
                {"status": "failed", "error": exc.message},
            )
    except Exception as exc:
        logger.exception("Async quiz import job %s failed", job_id)
        async with write_lock:
            await _update_job_content(
                session_factory,
                job_id,
                {
                    "status": "failed",
                    "error": f"Import parsing failed ({type(exc).__name__}).",
                },
            )
    finally:
        _ACTIVE_TASKS.pop(job_id, None)
        _CANCELLED_JOB_IDS.discard(job_id)


async def create_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    items: list[dict[str, Any]] | None = None,
    raw_text: str | None = None,
    input_format: str = "auto",
    content_node_id: uuid.UUID | None = None,
    assignment_mode: Literal["auto", "fixed"] = "auto",
    skip_duplicates: bool = True,
    check_coverage: bool = True,
    use_llm_parser: bool = True,
    auto_complete_solutions: bool = True,
    source_priority: str = "exercise",
    source_label: str | None = None,
    filename: str | None = None,
    image_payload: dict[str, str] | None = None,
    pre_warnings: list[str] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ImportJobStatusResponse:
    """创建异步题库解析预览任务：先落库提交，再启动后台解析协程。"""
    has_items = items is not None and len(items) > 0
    has_text = bool(raw_text and raw_text.strip())
    has_image = image_payload is not None
    if not has_items and not has_text and not has_image:
        raise ValidationError("Either 'items', non-empty 'raw_text', or an image must be provided.")

    await _cleanup_stale_jobs(db, user_id=user_id)

    now = datetime.now(timezone.utc)
    job_id = uuid.uuid4()
    asset = GeneratedAsset(
        id=job_id,
        user_id=user_id,
        course_id=course_id,
        asset_type=IMPORT_JOB_ASSET_TYPE,
        title=filename or "quiz_import_preview",
        content={
            "status": "queued",
            "total_chunks": 0,
            "completed_chunks": 0,
            "failed_chunks": 0,
            "parsed_count": 0,
            "parser_used": None,
            "error": None,
            "cancel_requested": False,
            "result": None,
        },
        created_at=now,
        updated_at=now,
    )
    db.add(asset)
    # 必须先 commit() 再 create_task()，防止后台新会话读不到未提交行
    await db.commit()
    await db.refresh(asset)

    from services.agent.background_runtime import track_background_task

    factory = _resolve_session_factory(db, session_factory)
    task = track_background_task(
        asyncio.create_task(
            _run_import_job(
                job_id,
                session_factory=factory,
                course_id=course_id,
                items=items,
                raw_text=raw_text,
                input_format=input_format,
                content_node_id=content_node_id,
                assignment_mode=assignment_mode,
                skip_duplicates=skip_duplicates,
                check_coverage=check_coverage,
                use_llm_parser=use_llm_parser,
                auto_complete_solutions=auto_complete_solutions,
                source_priority=source_priority,
                source_label=source_label,
                filename=filename,
                image_payload=image_payload,
                pre_warnings=pre_warnings,
            )
        )
    )
    _ACTIVE_TASKS[job_id] = task
    return _asset_to_job_response(asset)


async def get_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
) -> ImportJobStatusResponse:
    """查询异步导入任务状态；若检测到服务重启遗留孤儿任务则自动收敛为 failed。"""
    asset = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == job_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == IMPORT_JOB_ASSET_TYPE,
            )
        )
    ).scalar_one_or_none()
    if asset is None:
        raise NotFoundError(resource="import_job", resource_id=str(job_id))

    content = asset.content if isinstance(asset.content, dict) else {}
    status = str(content.get("status") or "queued")
    if status in {"queued", "running"} and job_id not in _ACTIVE_TASKS:
        now = datetime.now(timezone.utc)
        ref_time = as_utc(asset.updated_at or asset.created_at or now)
        if (now - ref_time).total_seconds() >= ORPHAN_TIMEOUT_SECONDS:
            asset.content = {
                **content,
                "status": "failed",
                "error": "Import parsing was interrupted by a server restart. Please retry.",
            }
            asset.updated_at = now
            await db.commit()
            await db.refresh(asset)

    return _asset_to_job_response(asset)


async def cancel_import_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
) -> ImportJobStatusResponse:
    """取消进行中的异步导入任务（幂等）。"""
    asset = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == job_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == IMPORT_JOB_ASSET_TYPE,
            )
        )
    ).scalar_one_or_none()
    if asset is None:
        raise NotFoundError(resource="import_job", resource_id=str(job_id))

    content = asset.content if isinstance(asset.content, dict) else {}
    status = str(content.get("status") or "queued")
    if status not in TERMINAL_JOB_STATUSES:
        _CANCELLED_JOB_IDS.add(job_id)
        now = datetime.now(timezone.utc)
        next_status = "cancelled" if job_id not in _ACTIVE_TASKS or status == "queued" else status
        asset.content = {
            **content,
            "status": next_status,
            "cancel_requested": True,
        }
        asset.updated_at = now
        await db.commit()
        await db.refresh(asset)

    return _asset_to_job_response(asset)


async def wait_for_import_job(job_id: uuid.UUID, *, timeout: float = 10.0) -> None:
    """测试辅助：等待指定后台任务完成。"""
    task = _ACTIVE_TASKS.get(job_id)
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)


async def cancel_all_import_jobs() -> None:
    """测试辅助：取消并等待当前进程所有活跃后台任务，防止 engine.dispose 泄漏。"""
    tasks = list(_ACTIVE_TASKS.values())
    for jid in list(_ACTIVE_TASKS.keys()):
        _CANCELLED_JOB_IDS.add(jid)
    for t in tasks:
        if not t.done():
            t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _ACTIVE_TASKS.clear()
    _CANCELLED_JOB_IDS.clear()
