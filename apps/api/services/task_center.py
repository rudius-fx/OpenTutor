"""v0.29.0 全局任务中心服务（复用 AgentTask + Notification，零数据库 schema 变更）。

核心约束：
- 外部受管后台任务固定 ``source="task_center"`` 且初始 ``status="running"``，
  绝不置为 ``queued``，避免被 ``activity_engine`` 误捞并抛 ``Unsupported task_type``；
- 所有后台短事务支持透传 ``session_factory``（默认回退 ``database.async_session``），
  确保在 pytest 内存 SQLite 隔离夹具下也能准确落库；
- 写入 ``Notification`` 时保证 ``body`` 非空且 ``title`` 截断至 200 字符。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import database
from libs.datetime_utils import utcnow as _utcnow
from models.agent_task import AgentTask
from models.notification import Notification

logger = logging.getLogger(__name__)

TASK_CENTER_SOURCE = "task_center"
MANAGED_TASK_TYPES = frozenset({"quiz_import", "quiz_extract", "content_ingest", "unified_import"})


def resolve_task_session_factory(
    db: AsyncSession,
    explicit: async_sessionmaker[AsyncSession] | None = None,
) -> async_sessionmaker[AsyncSession]:
    """为后台协程解析正确的 session_factory，兼容 pytest 内存测试库。"""
    if explicit is not None:
        return explicit
    bind = db.bind
    if bind is not None and bind is not database.engine:
        return async_sessionmaker(bind, class_=AsyncSession, expire_on_commit=False)
    return database.async_session


async def create_center_task(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None,
    task_type: str,
    title: str,
    summary: str | None = None,
    metadata_json: dict[str, Any] | None = None,
    input_json: dict[str, Any] | None = None,
) -> AgentTask:
    """创建一条外部受管的任务中心记录（初始状态恒为 running）。"""
    now = _utcnow()
    task = AgentTask(
        user_id=user_id,
        course_id=course_id,
        task_type=task_type[:50],
        status="running",
        title=(title or task_type)[:200],
        summary=summary,
        source=TASK_CENTER_SOURCE,
        input_json=input_json,
        metadata_json=dict(metadata_json or {}),
        attempts=1,
        max_attempts=1,
        requires_approval=False,
        task_kind="background",
        risk_level="low",
        approval_status="not_required",
        started_at=now,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


async def update_center_task_progress(
    task_id: uuid.UUID,
    *,
    summary: str | None = None,
    metadata_patch: dict[str, Any] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    """在独立短事务中更新任务进度摘要与 metadata（best-effort）。"""
    factory = session_factory or database.async_session
    try:
        async with factory() as db:
            row = (
                await db.execute(select(AgentTask).where(AgentTask.id == task_id))
            ).scalar_one_or_none()
            if row is None or row.status in {"completed", "failed", "cancelled"}:
                return
            if summary is not None:
                row.summary = summary
            if metadata_patch:
                merged = dict(row.metadata_json or {})
                merged.update(metadata_patch)
                row.metadata_json = merged
            await db.commit()
    except Exception:
        logger.warning("Failed to update center task progress for %s", task_id, exc_info=True)


async def reopen_center_task(
    task_id: uuid.UUID,
    *,
    summary: str | None = None,
    metadata_patch: dict[str, Any] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    """将待处理/暂停的任务中心记录重新恢复为 running（用于断点续跑）。"""
    factory = session_factory or database.async_session
    try:
        async with factory() as db:
            row = (
                await db.execute(select(AgentTask).where(AgentTask.id == task_id))
            ).scalar_one_or_none()
            if row is None:
                return
            row.status = "running"
            row.requires_approval = False
            row.approval_status = "not_required"
            row.completed_at = None
            row.error_message = None
            if summary is not None:
                row.summary = summary
            if metadata_patch:
                merged = dict(row.metadata_json or {})
                merged.update(metadata_patch)
                row.metadata_json = merged
            await db.commit()
    except Exception:
        logger.warning("Failed to reopen center task %s", task_id, exc_info=True)


async def finish_center_task(
    task_id: uuid.UUID,
    *,
    status: Literal["completed", "failed", "pending_approval", "cancelled"],
    summary: str | None = None,
    result_json: dict[str, Any] | None = None,
    error_message: str | None = None,
    metadata_patch: dict[str, Any] | None = None,
    action_url: str | None = None,
    action_label: str | None = None,
    notify: bool = True,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    """收敛任务中心任务终态（或待用户决策态），并按需推送站内通知。"""
    factory = session_factory or database.async_session
    try:
        async with factory() as db:
            row = (
                await db.execute(select(AgentTask).where(AgentTask.id == task_id))
            ).scalar_one_or_none()
            if row is None:
                return
            row.status = status
            if summary is not None:
                row.summary = summary
            if result_json is not None:
                row.result_json = result_json
            if error_message is not None:
                row.error_message = error_message[:1000]
            if metadata_patch:
                merged = dict(row.metadata_json or {})
                merged.update(metadata_patch)
                row.metadata_json = merged
            if status in {"completed", "failed", "cancelled"}:
                row.completed_at = _utcnow()
            if status == "pending_approval":
                row.requires_approval = True
                row.approval_status = "pending"

            if notify and status in {"completed", "failed", "pending_approval"}:
                notif_title = row.title[:200]
                notif_body = (summary or error_message or row.title or "Task updated").strip()
                if not notif_body:
                    notif_body = "Task updated"
                meta = row.metadata_json or {}
                resolved_url = action_url or (meta.get("action_url") if isinstance(meta, dict) else None)
                notif = Notification(
                    user_id=row.user_id,
                    course_id=row.course_id,
                    title=notif_title,
                    body=notif_body[:2000],
                    category="task_center",
                    action_url=str(resolved_url)[:500] if resolved_url else None,
                    action_label=action_label[:100] if action_label else None,
                    metadata_json={
                        "task_id": str(row.id),
                        "task_type": row.task_type,
                        "status": status,
                    },
                )
                db.add(notif)

            await db.commit()
    except Exception:
        logger.warning("Failed to finish center task %s -> %s", task_id, status, exc_info=True)


async def recover_orphaned_center_tasks(
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """服务启动时将上次进程重启遗留的全部 running/cancel_requested 任务收敛，避免普通后台任务永久卡死。"""
    factory = session_factory or database.async_session
    try:
        async with factory() as db:
            rows = (
                await db.execute(
                    select(AgentTask).where(
                        AgentTask.status.in_(("running", "cancel_requested")),
                    )
                )
            ).scalars().all()
            if not rows:
                return 0
            now = _utcnow()
            for row in rows:
                if row.source == TASK_CENTER_SOURCE:
                    row.status = "failed"
                    row.completed_at = now
                    row.error_message = "Background task was interrupted by a server restart. Please retry."
                    row.summary = "任务因服务重启中断，请重新发起"
                elif row.status == "cancel_requested":
                    row.status = "cancelled"
                    row.completed_at = now
                    row.error_message = "Task cancellation completed on startup recovery."
                elif (row.attempts or 0) < (row.max_attempts or 1):
                    row.status = "queued"
                    row.error_message = "Task requeued after server restart."
                else:
                    row.status = "failed"
                    row.completed_at = now
                    row.error_message = "Background task was interrupted by a server restart."
            await db.commit()
            logger.warning("Recovered %d orphaned background task(s) on startup", len(rows))
            return len(rows)
    except Exception:
        logger.warning("Failed to recover orphaned background tasks on startup", exc_info=True)
        return 0
