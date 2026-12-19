"""v0.29.0 全局任务中心、4MB 分片上传与扫描件 PDF 分页识图后端测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
import uuid

from httpx import ASGITransport, AsyncClient
from pypdf import PdfWriter
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from libs.exceptions import ValidationError
from main import app
from models.agent_task import AgentTask
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.notification import Notification
from routers import auth as auth_routes
from services import chunked_upload
from services.auth import dependency, jwt as token_service
from services.practice import import_jobs
from services.sqlite_migrations import upgrade_sqlite
from services.upload_utils import inspect_pdf_file, render_pdf_pages_to_jpeg

SECRET = "opentutor-v0290-task-center-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "v0290_owner@example.com"
PASSWORD = "correct horse battery"  # pragma: allowlist secret


def _make_blank_pdf_bytes(num_pages: int = 3) -> bytes:
    """生成真实的多页无文本层 PDF（模拟纯图片扫描件）。"""
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=200, height=300)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0290.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    auth_settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        guest_access_enabled=True,
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", auth_settings)
    monkeypatch.setattr(dependency, "settings", auth_settings)
    monkeypatch.setattr(token_service, "settings", auth_settings)
    monkeypatch.setattr(chunked_upload.settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(chunked_upload, "CHUNK_SIZE_BYTES", 1024)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory, upload_dir=upload_dir)
    finally:
        await import_jobs.cancel_all_import_jobs()
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _register_owner_and_course(api) -> tuple[uuid.UUID, uuid.UUID, dict[str, str]]:
    reg = await api.client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": PASSWORD, "name": "Owner"},
    )
    assert reg.status_code == 201, reg.text
    login = await api.client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await api.client.get("/api/auth/me", headers=headers)
    user_id = uuid.UUID(me.json()["id"])

    course_id = uuid.uuid4()
    async with api.factory() as db:
        db.add(Course(id=course_id, user_id=user_id, name="计算机网络"))
        await db.commit()
    return user_id, course_id, headers


async def _upload_via_chunks(
    client: AsyncClient,
    headers: dict[str, str],
    course_id: uuid.UUID,
    filename: str,
    payload: bytes,
    *,
    chunk_size: int = 1024,
) -> dict:
    sha = hashlib.sha256(payload).hexdigest()
    init_resp = await client.post(
        "/api/uploads/sessions",
        headers=headers,
        json={
            "course_id": str(course_id),
            "filename": filename,
            "total_size": len(payload),
            "chunk_size": chunk_size,
            "sha256": sha,
        },
    )
    assert init_resp.status_code == 201, init_resp.text
    sess = init_resp.json()
    session_id = sess["session_id"]
    total_chunks = sess["total_chunks"]
    eff_chunk = sess["chunk_size"]
    for idx in range(total_chunks):
        part = payload[idx * eff_chunk : (idx + 1) * eff_chunk]
        put_resp = await client.put(
            f"/api/uploads/sessions/{session_id}/chunks/{idx}",
            headers=headers,
            files={"file": (f"part_{idx}", part, "application/octet-stream")},
        )
        assert put_resp.status_code == 200, put_resp.text
    done = await client.post(
        f"/api/uploads/sessions/{session_id}/complete",
        headers=headers,
        json={"sha256": sha},
    )
    assert done.status_code == 200, done.text
    return done.json()


@pytest.mark.asyncio
async def test_chunked_upload_merge_verify_reuse_and_stale_cleanup(api):
    user_id, course_id, headers = await _register_owner_and_course(api)
    raw = ("1. TCP 是面向连接的协议吗？\nA. 是\nB. 否\n【答案】A\n" * 60).encode("utf-8")

    # 1. 正常分片上传 + 幂等重传第 0 片 + 合并 + SHA-256 校验
    sha = hashlib.sha256(raw).hexdigest()
    init = await api.client.post(
        "/api/uploads/sessions",
        headers=headers,
        json={
            "course_id": str(course_id),
            "filename": "net_bank.txt",
            "total_size": len(raw),
            "chunk_size": 1024,
            "sha256": sha,
        },
    )
    assert init.status_code == 201, init.text
    sid = init.json()["session_id"]
    total_chunks = init.json()["total_chunks"]
    assert total_chunks >= 2

    # 幂等重传 chunk 0
    for _ in range(2):
        r0 = await api.client.put(
            f"/api/uploads/sessions/{sid}/chunks/0",
            headers=headers,
            files={"file": ("p0", raw[:1024], "application/octet-stream")},
        )
        assert r0.status_code == 200
    for idx in range(1, total_chunks):
        part = raw[idx * 1024 : (idx + 1) * 1024]
        ri = await api.client.put(
            f"/api/uploads/sessions/{sid}/chunks/{idx}",
            headers=headers,
            files={"file": (f"p{idx}", part, "application/octet-stream")},
        )
        assert ri.status_code == 200

    # 错误 SHA-256 必须返回 422
    bad_sha = await api.client.post(
        f"/api/uploads/sessions/{sid}/complete",
        headers=headers,
        json={"sha256": "0" * 64},
    )
    assert bad_sha.status_code == 422

    # 正确 SHA-256 合并成功
    ok = await api.client.post(
        f"/api/uploads/sessions/{sid}/complete",
        headers=headers,
        json={"sha256": sha},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["size_bytes"] == len(raw)
    assert body["sha256"] == sha

    # 源文件列表可见且可复用
    sources = await api.client.get(f"/api/uploads/sources?course_id={course_id}", headers=headers)
    assert sources.status_code == 200
    assert len(sources.json()) == 1
    assert sources.json()[0]["source_id"] == body["source_id"]

    # 2. 24h 超时废弃分片会话惰性清理
    stale_id = uuid.uuid4()
    stale_dir = api.upload_dir / "_chunks" / str(stale_id)
    stale_dir.mkdir(parents=True, exist_ok=True)
    (stale_dir / "0.part").write_bytes(b"stale")
    async with api.factory() as db:
        db.add(
            GeneratedAsset(
                id=stale_id,
                user_id=user_id,
                course_id=course_id,
                asset_type=chunked_upload.ASSET_TYPE_UPLOAD_SESSION,
                title="stale.pdf",
                content={"filename": "stale.pdf"},
                created_at=datetime.now(timezone.utc) - timedelta(hours=25),
                updated_at=datetime.now(timezone.utc) - timedelta(hours=25),
            )
        )
        await db.commit()

    # 下一次创建会话触发惰性清理
    abort_init = await api.client.post(
        "/api/uploads/sessions",
        headers=headers,
        json={"course_id": str(course_id), "filename": "tmp.txt", "total_size": 10, "chunk_size": 1024},
    )
    assert abort_init.status_code == 201
    assert not stale_dir.exists()

    # 3. 主动中止会话会清理会话记录
    abort_resp = await api.client.delete(
        f"/api/uploads/sessions/{abort_init.json()['session_id']}",
        headers=headers,
    )
    assert abort_resp.status_code == 200
    assert abort_resp.json()["aborted"] is True


@pytest.mark.asyncio
async def test_scanned_pdf_detection_render_and_from_source_vlm_ocr(api, monkeypatch):
    user_id, course_id, headers = await _register_owner_and_course(api)
    pdf_bytes = _make_blank_pdf_bytes(num_pages=3)

    # 验证 pypdfium2 渲染 + 越界页数保护
    tmp_pdf = api.upload_dir / "sample_scan.pdf"
    tmp_pdf.write_bytes(pdf_bytes)
    info = inspect_pdf_file(tmp_pdf)
    assert info["page_count"] == 3
    assert info["is_scanned"] is True

    rendered = render_pdf_pages_to_jpeg(tmp_pdf, 1, 2, max_pages=30)
    assert len(rendered) == 2
    assert all(img_bytes.startswith(b"\xff\xd8") for _, img_bytes in rendered)

    with pytest.raises(ValidationError):
        render_pdf_pages_to_jpeg(tmp_pdf, 1, 3, max_pages=2)

    # 通过分片上传扫描件 PDF
    uploaded = await _upload_via_chunks(
        api.client, headers, course_id, "scanned_book.pdf", pdf_bytes, chunk_size=512
    )
    assert uploaded["pdf_info"]["is_scanned"] is True
    assert uploaded["pdf_info"]["page_count"] == 3
    source_id = uploaded["source_id"]

    # 超出单批 max_pages 限制应同步 422 拒绝
    over_cap = await api.client.post(
        "/api/quiz/import-jobs/from-source",
        headers=headers,
        json={
            "course_id": str(course_id),
            "source_id": source_id,
            "page_start": 1,
            "page_end": 3,
            "max_pages": 2,
            "use_vision_ocr": True,
        },
    )
    assert over_cap.status_code == 422

    # Mock VLM 识图，验证扫描件异步任务 + 任务中心 + 通知
    async def _fake_vlm(image_payload, *, filename=None, timeout_seconds=120.0, is_cancelled=None):
        assert image_payload["media_type"] == "image/jpeg"
        return [
            {
                "question": f"扫描题来自 {filename}：IPv4 地址长度是多少位？",
                "question_type": "mc",
                "options": {"A": "16", "B": "32", "C": "64", "D": "128"},
                "correct_answer": "B",
                "explanation": "IPv4 地址为 32 位。",
            }
        ]

    monkeypatch.setattr(import_jobs, "extract_problems_from_image", _fake_vlm)

    job_resp = await api.client.post(
        "/api/quiz/import-jobs/from-source",
        headers=headers,
        json={
            "course_id": str(course_id),
            "source_id": source_id,
            "page_start": 1,
            "page_end": 2,
            "max_pages": 30,
            "use_vision_ocr": True,
            "auto_complete_solutions": False,
        },
    )
    assert job_resp.status_code == 200, job_resp.text
    job_data = job_resp.json()
    job_id = uuid.UUID(job_data["job_id"])
    center_task_id = uuid.UUID(job_data["center_task_id"])

    await import_jobs.wait_for_import_job(job_id, timeout=10.0)

    status_resp = await api.client.get(f"/api/quiz/import-jobs/{job_id}", headers=headers)
    assert status_resp.status_code == 200
    st = status_resp.json()
    assert st["status"] == "completed"
    assert st["parser_used"] == "vision_pdf_ocr"
    assert st["parsed_count"] == 2

    # 验证任务中心 AgentTask 与非空 Notification
    async with api.factory() as db:
        task_row = await db.get(AgentTask, center_task_id)
        assert task_row is not None
        assert task_row.source == "task_center"
        assert task_row.status == "completed"
        notifs = (
            await db.execute(select(Notification).where(Notification.user_id == user_id))
        ).scalars().all()
        assert len(notifs) >= 1
        assert all(bool((n.body or "").strip()) for n in notifs)


@pytest.mark.asyncio
async def test_task_center_guards_and_bidirectional_cancellation(api, monkeypatch):
    user_id, course_id, headers = await _register_owner_and_course(api)

    # 阻塞解析任务以便测试取消与生命周期保护
    release_event = asyncio.Event()

    async def _slow_import(*args, is_cancelled=None, **kwargs):
        for _ in range(50):
            if is_cancelled and is_cancelled():
                from services.practice.importer import ImportJobCancelledError

                raise ImportJobCancelledError("cancelled")
            if release_event.is_set():
                break
            await asyncio.sleep(0.02)
        raise AssertionError("Should have been cancelled")

    monkeypatch.setattr(import_jobs, "import_practice_problems", _slow_import)

    # 1. 从任务中心取消 -> 级联取消 import_job
    r1 = await api.client.post(
        "/api/quiz/import-jobs",
        headers=headers,
        json={"course_id": str(course_id), "raw_text": "1. 测试题\nA. 1\nB. 2\n答案：A"},
    )
    assert r1.status_code == 200
    job1_id = uuid.UUID(r1.json()["job_id"])
    task1_id = uuid.UUID(r1.json()["center_task_id"])

    # 初始状态必为 running（绝非 queued），且 retry/resume 必须被 409 拒绝
    async with api.factory() as db:
        t1 = await db.get(AgentTask, task1_id)
        assert t1 is not None
        assert t1.source == "task_center"
        assert t1.status == "running"

    retry_resp = await api.client.post(f"/api/tasks/{task1_id}/retry", headers=headers)
    assert retry_resp.status_code == 409
    resume_resp = await api.client.post(f"/api/tasks/{task1_id}/resume", headers=headers)
    assert resume_resp.status_code == 409

    cancel_task_resp = await api.client.post(f"/api/tasks/{task1_id}/cancel", headers=headers)
    assert cancel_task_resp.status_code == 200
    assert cancel_task_resp.json()["status"] in {"cancel_requested", "cancelled"}
    await import_jobs.wait_for_import_job(job1_id, timeout=5.0)
    j1_status = await api.client.get(f"/api/quiz/import-jobs/{job1_id}", headers=headers)
    assert j1_status.json()["status"] == "cancelled"
    async with api.factory() as db:
        t1_after = await db.get(AgentTask, task1_id)
        assert t1_after is not None
        assert t1_after.status == "cancelled"

    # 2. 从 import-jobs 取消 -> 反向同步 AgentTask 为 cancelled
    r2 = await api.client.post(
        "/api/quiz/import-jobs",
        headers=headers,
        json={"course_id": str(course_id), "raw_text": "1. 测试题2\nA. 1\nB. 2\n答案：A"},
    )
    assert r2.status_code == 200
    job2_id = uuid.UUID(r2.json()["job_id"])
    task2_id = uuid.UUID(r2.json()["center_task_id"])

    cancel_job_resp = await api.client.post(f"/api/quiz/import-jobs/{job2_id}/cancel", headers=headers)
    assert cancel_job_resp.status_code == 200
    await import_jobs.wait_for_import_job(job2_id, timeout=5.0)

    async with api.factory() as db:
        t2 = await db.get(AgentTask, task2_id)
        assert t2 is not None
        assert t2.status == "cancelled"


@pytest.mark.asyncio
async def test_guest_forbidden_on_chunked_upload_and_source_import(api):
    _, course_id, owner_headers = await _register_owner_and_course(api)
    upd = await api.client.put(
        "/api/auth/guest-settings",
        json={"enabled": True},
        headers=owner_headers,
    )
    assert upd.status_code == 200, upd.text
    guest_login = await api.client.post("/api/auth/guest")
    assert guest_login.status_code == 200, guest_login.text
    guest_headers = {"Authorization": f"Bearer {guest_login.json()['access_token']}"}

    r1 = await api.client.post(
        "/api/uploads/sessions",
        headers=guest_headers,
        json={"course_id": str(course_id), "filename": "x.pdf", "total_size": 100},
    )
    assert r1.status_code == 403

    r2 = await api.client.get(f"/api/uploads/sources?course_id={course_id}", headers=guest_headers)
    assert r2.status_code == 403

    r3 = await api.client.post(
        "/api/quiz/import-jobs/from-source",
        headers=guest_headers,
        json={"course_id": str(course_id), "source_id": str(uuid.uuid4())},
    )
    assert r3.status_code == 403

    r4 = await api.client.post(
        "/api/quiz/extract-async",
        headers=guest_headers,
        json={"course_id": str(course_id)},
    )
    assert r4.status_code == 403
