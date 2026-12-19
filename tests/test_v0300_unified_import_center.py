"""v0.30.0 统一多文件导入中心、章节目录对齐与题↔答跨文件匹配后端测试。"""

from __future__ import annotations

import hashlib
import io
import sqlite3
from types import SimpleNamespace
import uuid
import zipfile

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from main import app
from models.agent_task import AgentTask
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from routers import auth as auth_routes
from services import chunked_upload
from services.auth import dependency, jwt as token_service
from services.import_center import pipeline as import_pipeline
from services.import_center import qa_matcher
from services.import_center.chapter_alignment import (
    apply_chapter_alignment_plan,
    build_chapter_alignment_plan,
)
from services.spaced_repetition.flashcard_store import list_course_active_flashcard_batches
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-v0300-unified-import-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "v0300_owner@example.com"
PASSWORD = "correct horse battery"  # pragma: allowlist secret


def _build_minimal_apkg_bytes() -> bytes:
    """构造最小合法 .apkg 压缩包（含 collection.anki2 SQLite）。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, flds TEXT, tags TEXT)")
    conn.execute(
        "INSERT INTO notes (id, flds, tags) VALUES (1, ?, ?)",
        ("TCP 三次握手的目的\x1f建立可靠的双向字节流连接", "网络 传输层"),
    )
    conn.commit()
    dump_buf = io.BytesIO()
    for line in conn.iterdump():
        dump_buf.write((line + "\n").encode("utf-8"))
    conn.close()

    # 写入真实 SQLite 文件字节
    tmp_db_conn = sqlite3.connect(":memory:")
    tmp_db_conn.executescript(dump_buf.getvalue().decode("utf-8"))
    sqlite_bytes = tmp_db_conn.serialize()
    tmp_db_conn.close()

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("collection.anki2", sqlite_bytes)
    return zbuf.getvalue()


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0300.db'}",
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
    monkeypatch.setattr(chunked_upload, "CHUNK_SIZE_BYTES", 4096)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory, upload_dir=upload_dir)
    finally:
        await import_pipeline.cancel_all_unified_import_jobs()
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _setup_owner_and_course(api) -> tuple[uuid.UUID, uuid.UUID, dict[str, str]]:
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
        db.add(Course(id=course_id, user_id=user_id, name="C 语言程序设计"))
        await db.commit()
    return user_id, course_id, headers


async def _upload_source(
    client: AsyncClient,
    headers: dict[str, str],
    course_id: uuid.UUID,
    filename: str,
    payload: bytes,
) -> dict:
    sha = hashlib.sha256(payload).hexdigest()
    init = await client.post(
        "/api/uploads/sessions",
        headers=headers,
        json={"course_id": str(course_id), "filename": filename, "total_size": len(payload)},
    )
    assert init.status_code == 201, init.text
    sess = init.json()
    sid = sess["session_id"]
    csize = sess["chunk_size"]
    for idx in range(sess["total_chunks"]):
        part = payload[idx * csize : (idx + 1) * csize]
        put = await client.put(
            f"/api/uploads/sessions/{sid}/chunks/{idx}",
            headers=headers,
            files={"file": (f"p{idx}", part, "application/octet-stream")},
        )
        assert put.status_code == 200, put.text
    done = await client.post(
        f"/api/uploads/sessions/{sid}/complete",
        headers=headers,
        json={"sha256": sha},
    )
    assert done.status_code == 200, done.text
    return done.json()


@pytest.mark.asyncio
async def test_chapter_alignment_preserves_existing_order_and_supports_opt_in_reorder(api):
    _, course_id, _ = await _setup_owner_and_course(api)

    # 现有课程树：根节点 -> [数组 (0), 函数 (1), 结构体 (2)]
    root_id = uuid.uuid4()
    n_arr_id = uuid.uuid4()
    n_fn_id = uuid.uuid4()
    n_struct_id = uuid.uuid4()
    async with api.factory() as db:
        db.add_all(
            [
                CourseContentTree(
                    id=root_id,
                    course_id=course_id,
                    parent_id=None,
                    title="C 语言笔记",
                    level=0,
                    order_index=0,
                    content_category="textbook",
                ),
                CourseContentTree(
                    id=n_arr_id,
                    course_id=course_id,
                    parent_id=root_id,
                    title="第1章 数组",
                    level=1,
                    order_index=0,
                    content_category="textbook",
                ),
                CourseContentTree(
                    id=n_fn_id,
                    course_id=course_id,
                    parent_id=root_id,
                    title="第2章 函数",
                    level=1,
                    order_index=1,
                    content_category="textbook",
                ),
                CourseContentTree(
                    id=n_struct_id,
                    course_id=course_id,
                    parent_id=root_id,
                    title="第3章 结构体",
                    level=1,
                    order_index=2,
                    content_category="textbook",
                ),
            ]
        )
        await db.commit()

    # 文件章节顺序为：函数 -> 指针(新) -> 数组（故意与现有顺序相反）
    file_chapters = ["第1章 函数", "第2章 指针", "第3章 数组"]
    async with api.factory() as db:
        nodes = list(
            (await db.execute(select(CourseContentTree).where(CourseContentTree.course_id == course_id)))
            .scalars()
            .all()
        )
        plan = build_chapter_alignment_plan(file_chapters, nodes, reorder_by_file=False)
        assert plan["matched_count"] == 2
        assert plan["new_count"] == 1

        # 1) 默认 reorder_by_file=False：保留现有 [数组, 函数, 结构体] 顺序，仅将“指针”插在锚点“函数”之后
        res = await apply_chapter_alignment_plan(
            db,
            course_id=course_id,
            plan=plan,
            reorder_by_file=False,
            create_new_chapters=True,
        )
        await db.commit()
        assert res["created_count"] == 1
        assert res["reordered"] is False

        children = (
            await db.execute(
                select(CourseContentTree)
                .where(CourseContentTree.course_id == course_id, CourseContentTree.parent_id == root_id)
                .order_by(CourseContentTree.order_index)
            )
        ).scalars().all()
        titles_default = [c.title for c in children]
        assert titles_default == ["第1章 数组", "第2章 函数", "第2章 指针", "第3章 结构体"]
        # 新建节点必须继承 parent_id/level 并生成唯一 identity_key
        ptr_node = next(c for c in children if "指针" in c.title)
        assert ptr_node.parent_id == root_id
        assert ptr_node.level == 1
        assert ptr_node.identity_key

        # 2) 显式 reorder_by_file=True：按文件顺序 [函数, 指针, 数组] 重排，未在文件中的“结构体”保留在末尾
        res2 = await apply_chapter_alignment_plan(
            db,
            course_id=course_id,
            plan=plan,
            reorder_by_file=True,
            create_new_chapters=True,
        )
        await db.commit()
        assert res2["reordered"] is True
        children_reordered = (
            await db.execute(
                select(CourseContentTree)
                .where(CourseContentTree.course_id == course_id, CourseContentTree.parent_id == root_id)
                .order_by(CourseContentTree.order_index)
            )
        ).scalars().all()
        assert [c.title for c in children_reordered] == ["第2章 函数", "第2章 指针", "第1章 数组", "第3章 结构体"]


@pytest.mark.asyncio
async def test_cross_file_qa_matcher_and_sampled_llm_verification(monkeypatch):
    # 两章均有“第1题”，验证不会跨章错配
    problems = [
        {"question": "1. 数组下标从几开始？", "question_type": "mc", "options": {"A": "0", "B": "1"}, "chapter_hint": "第1章 数组", "question_no": "1"},
        {"question": "1. 函数返回值类型默认是什么？", "question_type": "mc", "options": {"A": "void", "B": "int"}, "chapter_hint": "第2章 函数", "question_no": "1"},
        {"question": "2. 递归必须有什么条件？", "question_type": "short_answer", "chapter_hint": "第2章 函数", "question_no": "2"},
    ]
    ans_text = """
# 第1章 数组
1. A 解析：C 语言数组下标从 0 开始。

# 第2章 函数
1. B 解析：历史标准默认为 int。
2. 终止条件（递归出口）
"""
    answers = qa_matcher.extract_answer_entries(ans_text)
    assert len(answers) == 3

    updated, report, pairs = qa_matcher.match_questions_with_answers(problems, answers)
    assert report["matched_count"] == 3
    assert report["matched_by_chapter_and_no"] == 3
    assert updated[0]["correct_answer"] == "A"
    assert updated[1]["correct_answer"] == "B"
    assert "终止条件" in updated[2]["correct_answer"]

    # Mock LLM 抽样校验返回告警（模拟题号偏移检测）
    class _FakeLLM:
        provider_name = "openai"

        async def chat(self, system, user, temperature=0.0):
            return (
                '[{"index": 0, "consistent": false, "reason": "offset"}, '
                '{"index": 1, "consistent": false, "reason": "offset"}, '
                '{"index": 2, "consistent": true, "reason": "ok"}]',
                {},
            )

    monkeypatch.setattr(qa_matcher, "get_llm_client", lambda: _FakeLLM())
    ver = await qa_matcher.verify_qa_matches_sampled(pairs, sample_size=5)
    assert ver["status"] == "warning"
    assert len(ver["flagged_samples"]) == 2


@pytest.mark.asyncio
async def test_unified_import_end_to_end_apply_guards_and_flashcards(api):
    user_id, course_id, headers = await _setup_owner_and_course(api)

    # 预检：.pptx 必须被同步 422 拒绝
    pptx_src = await _upload_source(api.client, headers, course_id, "slides.pptx", b"PK\x03\x04fake")
    bad_ext = await api.client.post(
        "/api/import-center/jobs",
        headers=headers,
        json={"course_id": str(course_id), "sources": [{"source_id": pptx_src["source_id"]}]},
    )
    assert bad_ext.status_code == 422

    # 上传 3 份源文件：题库文本（带章节目录，无答案）+ 独立答案文本 + .apkg 闪卡
    q_text = (
        "# 第1章 指针基础\n"
        "1. 指针变量存储的是什么？\n"
        "A. 变量的值\n"
        "B. 变量的内存地址\n"
        "C. 变量的类型\n"
        "D. 变量的名称\n\n"
        "# 第2章 动态内存\n"
        "1. 释放 malloc 申请的内存应使用哪个函数？\n"
        "A. delete\n"
        "B. free\n"
        "C. clear\n"
        "D. release\n"
    ).encode("utf-8")
    a_text = (
        "# 第1章 指针基础\n"
        "1. B 解析：指针存放地址。\n\n"
        "# 第2章 动态内存\n"
        "1. B 解析：malloc 与 free 成对使用。\n"
    ).encode("utf-8")

    src_q = await _upload_source(api.client, headers, course_id, "questions.md", q_text)
    src_a = await _upload_source(api.client, headers, course_id, "answers.md", a_text)
    src_apkg = await _upload_source(api.client, headers, course_id, "cards.apkg", _build_minimal_apkg_bytes())

    start_resp = await api.client.post(
        "/api/import-center/jobs",
        headers=headers,
        json={
            "course_id": str(course_id),
            "sources": [
                {"source_id": src_q["source_id"], "role": "questions"},
                {"source_id": src_a["source_id"], "role": "answers"},
                {"source_id": src_apkg["source_id"], "role": "auto"},
            ],
            "extract_outline": True,
            "extract_problems": True,
            "extract_answers": True,
            "extract_flashcards": True,
            "reorder_by_file": False,
            "use_llm_parser": False,
            "source_label": "2026 习题册",
        },
    )
    assert start_resp.status_code == 201, start_resp.text
    job_id = uuid.UUID(start_resp.json()["job_id"])
    center_task_id = uuid.UUID(start_resp.json()["center_task_id"])

    await import_pipeline.wait_for_unified_import_job(job_id, timeout=10.0)

    status_resp = await api.client.get(f"/api/import-center/jobs/{job_id}", headers=headers)
    assert status_resp.status_code == 200
    snap = status_resp.json()
    assert snap["status"] == "ready_for_review"
    assert snap["chapter_plan"]["new_count"] == 2
    assert snap["qa_match_report"]["matched_count"] == 2
    assert snap["flashcard_count"] == 1

    # 任务中心状态必为 pending_approval，且 approve/reject 必须返回 409 拦截
    async with api.factory() as db:
        t_row = await db.get(AgentTask, center_task_id)
        assert t_row is not None
        assert t_row.status == "pending_approval"

    assert (await api.client.post(f"/api/tasks/{center_task_id}/approve", headers=headers)).status_code == 409
    assert (await api.client.post(f"/api/tasks/{center_task_id}/reject", headers=headers)).status_code == 409

    # 确认应用（分段短事务落库）
    apply_resp = await api.client.post(
        f"/api/import-center/jobs/{job_id}/apply",
        headers=headers,
        json={"apply_chapters": True, "apply_problems": True, "apply_flashcards": True},
    )
    assert apply_resp.status_code == 200, apply_resp.text
    applied = apply_resp.json()
    assert applied["status"] == "applied"
    assert applied["apply_result"]["chapters_created"] == 2
    assert applied["apply_result"]["problems_created"] >= 2
    assert applied["apply_result"]["flashcards_created"] == 1

    # 重复 apply 必须返回 409
    dup_apply = await api.client.post(f"/api/import-center/jobs/{job_id}/apply", headers=headers, json={})
    assert dup_apply.status_code == 409

    # 验证题目绑定了精确章节、且闪卡可被 flashcard_store 正常读取
    async with api.factory() as db:
        probs = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.course_id == course_id))
        ).scalars().all()
        assert len(probs) >= 2
        assert all(p.content_node_id is not None for p in probs if "指针" in p.question or "malloc" in p.question)
        fc_batches = await list_course_active_flashcard_batches(db, course_id=course_id, user_id=user_id)
        assert len(fc_batches) == 1
        assert len(fc_batches[0].content["cards"]) == 1
        t_done = await db.get(AgentTask, center_task_id)
        assert t_done is not None and t_done.status == "completed"


@pytest.mark.asyncio
async def test_unified_import_cancel_and_guest_forbidden(api):
    _, course_id, owner_headers = await _setup_owner_and_course(api)

    # 创建一个快速完成到 ready_for_review 的任务，然后从任务中心取消
    src = await _upload_source(
        api.client,
        owner_headers,
        course_id,
        "mini.md",
        "# 第1章 测试\n1. 测试题干\nA. 1\nB. 2\n答案：A\n".encode("utf-8"),
    )
    r = await api.client.post(
        "/api/import-center/jobs",
        headers=owner_headers,
        json={
            "course_id": str(course_id),
            "sources": [{"source_id": src["source_id"]}],
            "use_llm_parser": False,
        },
    )
    assert r.status_code == 201
    jid = uuid.UUID(r.json()["job_id"])
    tid = uuid.UUID(r.json()["center_task_id"])
    await import_pipeline.wait_for_unified_import_job(jid, timeout=10.0)

    cancel_res = await api.client.post(f"/api/tasks/{tid}/cancel", headers=owner_headers)
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"
    j_after = await api.client.get(f"/api/import-center/jobs/{jid}", headers=owner_headers)
    assert j_after.json()["status"] == "cancelled"

    # 访客 Fail-Closed 403
    await api.client.put("/api/auth/guest-settings", json={"enabled": True}, headers=owner_headers)
    g = await api.client.post("/api/auth/guest")
    g_headers = {"Authorization": f"Bearer {g.json()['access_token']}"}
    assert (
        await api.client.post(
            "/api/import-center/jobs",
            headers=g_headers,
            json={"course_id": str(course_id), "sources": [{"source_id": src["source_id"]}]},
        )
    ).status_code == 403
    assert (await api.client.get(f"/api/import-center/jobs/{jid}", headers=g_headers)).status_code == 403
