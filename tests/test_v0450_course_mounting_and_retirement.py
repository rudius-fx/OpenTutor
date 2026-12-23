"""v0.45.0 课程挂载、Fork、章节映射、导入中心独立题目集与公共课程退役端到端测试。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem
from models.problem_set import CourseProblemBinding, CourseProblemSet, ProblemSet, ProblemSetSection
from models.problem_srs import ProblemSRS
from models.progress import LearningProgress
from models.user import User
from routers import auth as auth_routes
from libs.exceptions import NotFoundError
from services.auth import dependency, jwt as token_service
from services.import_center import pipeline as import_pipeline
from services.practice.problem_codes import resolve_problem_by_code
from services.sqlite_migrations import REVISION, upgrade_sqlite

SECRET = "opentutor-v0450-test-secret-key-32bytes"  # pragma: allowlist secret
ADMIN_EMAIL = "admin45@example.com"
ADMIN_PASS = "admin-pass-450!"  # pragma: allowlist secret
LEARNER_EMAIL = "learner45@example.com"
LEARNER_PASS = "learner-pass-450!"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'v0450.db').as_posix()}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with sf() as db:
            yield db

    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=60,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/api/auth/register",
                json={"email": ADMIN_EMAIL, "password": ADMIN_PASS, "name": "Admin45"},
            )
            assert r.status_code == 201, r.text
            admin_id = uuid.UUID(r.json()["id"])
            login_a = await client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASS})
            admin_h = {"Authorization": f"Bearer {login_a.json()['access_token']}"}

            await client.put(
                "/api/admin/registration-settings",
                json={"registration_mode": "open"},
                headers=admin_h,
            )
            await client.put("/api/auth/guest-settings", json={"enabled": True}, headers=admin_h)

            r_u = await client.post(
                "/api/auth/register",
                json={"email": LEARNER_EMAIL, "password": LEARNER_PASS, "name": "Learner45"},
            )
            assert r_u.status_code == 201, r_u.text
            learner_id = uuid.UUID(r_u.json()["id"])
            login_u = await client.post("/api/auth/login", json={"email": LEARNER_EMAIL, "password": LEARNER_PASS})
            learner_h = {"Authorization": f"Bearer {login_u.json()['access_token']}"}

            g_login = await client.post("/api/auth/guest")
            assert g_login.status_code == 200, g_login.text
            guest_h = {"Authorization": f"Bearer {g_login.json()['access_token']}"}

            yield SimpleNamespace(
                client=client,
                sf=sf,
                admin_id=admin_id,
                learner_id=learner_id,
                admin_h=admin_h,
                learner_h=learner_h,
                guest_h=guest_h,
                tmp_path=tmp_path,
            )
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_upgrade_03_to_04_respects_existing_private_default_and_replaces_archived(tmp_path):
    """验证 sqlite_20261222_03 -> 04 幂等升级：不覆写已下架的 private 默认题集，自动替换被归档的默认题集。"""
    db_file = tmp_path / "legacy_03.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    # 先用 upgrade_sqlite 建出最新表结构，再把版本号拨回 03 并构造 03 场景数据
    try:
        await upgrade_sqlite(engine)
    finally:
        await engine.dispose()

    owner_id = str(uuid.uuid4())
    course_a = str(uuid.uuid4())
    course_b = str(uuid.uuid4())
    ps_a = str(uuid.uuid4())
    ps_b_archived = str(uuid.uuid4())

    conn = sqlite3.connect(db_file)
    try:
        conn.execute("DELETE FROM opentutor_schema_version")
        conn.execute("INSERT INTO opentutor_schema_version (revision) VALUES ('sqlite_20261222_03')")
        conn.execute(
            "INSERT INTO users (id, email, name, role, is_active, allow_shared_ai) VALUES (?, ?, 'Owner', 'admin', 1, 1)",
            (owner_id, "mig@example.com"),
        )
        # 课程 A：旧字段仍为 guest_public + guest_accessible=true，但作者已手动把默认题集改为 private
        conn.execute(
            "INSERT INTO courses (id, user_id, name, visibility, metadata) VALUES (?, ?, 'Course A', 'guest_public', ?)",
            (course_a, owner_id, json.dumps({"guest_accessible": True, "keep_me": 1})),
        )
        conn.execute(
            "INSERT INTO problem_sets (id, owner_id, title, organization_mode, visibility, is_featured, is_course_default, is_archived) "
            "VALUES (?, ?, 'Course A', 'flat', 'private', 0, 1, 0)",
            (ps_a, owner_id),
        )
        conn.execute(
            "INSERT INTO course_problem_sets (id, course_id, problem_set_id, is_default, sort_order) VALUES (?, ?, ?, 1, 0)",
            (str(uuid.uuid4()), course_a, ps_a),
        )
        # 课程 B：旧默认题集已被软归档（is_archived=1）
        conn.execute(
            "INSERT INTO courses (id, user_id, name, visibility, metadata) VALUES (?, ?, 'Course B', 'internal_public', '{}')",
            (course_b, owner_id),
        )
        conn.execute(
            "INSERT INTO problem_sets (id, owner_id, title, organization_mode, visibility, is_featured, is_course_default, is_archived) "
            "VALUES (?, ?, 'Course B Old', 'flat', 'internal_public', 0, 1, 1)",
            (ps_b_archived, owner_id),
        )
        conn.execute(
            "INSERT INTO course_problem_sets (id, course_id, problem_set_id, is_default, sort_order) VALUES (?, ?, ?, 1, 0)",
            (str(uuid.uuid4()), course_b, ps_b_archived),
        )
        conn.commit()
    finally:
        conn.close()

    engine2 = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    try:
        await upgrade_sqlite(engine2)
        await upgrade_sqlite(engine2)  # 二次幂等
    finally:
        await engine2.dispose()

    chk = sqlite3.connect(db_file)
    try:
        assert chk.execute("SELECT revision FROM opentutor_schema_version").fetchone()[0] == REVISION
        assert chk.execute("PRAGMA foreign_key_check").fetchall() == []
        # 两门课程全部收敛为 private，且 metadata.guest_accessible 已被清理、其余字段保留
        ca_vis, ca_meta_raw = chk.execute("SELECT visibility, metadata FROM courses WHERE id = ?", (course_a,)).fetchone()
        assert ca_vis == "private"
        ca_meta = json.loads(ca_meta_raw)
        assert "guest_accessible" not in ca_meta
        assert ca_meta["keep_me"] == 1
        assert chk.execute("SELECT visibility FROM courses WHERE id = ?", (course_b,)).fetchone()[0] == "private"

        # 课程 A 的默认题集必须保持作者手动改过的 private（不被覆写回 guest_public）
        ps_a_vis, ps_a_feat = chk.execute("SELECT visibility, is_featured FROM problem_sets WHERE id = ?", (ps_a,)).fetchone()
        assert ps_a_vis == "private"
        assert ps_a_feat == 0

        # 课程 B 归档旧默认题集已被清除 is_default，且有且仅有一个未归档的新 private 默认题集
        b_defaults = chk.execute(
            "SELECT ps.id, ps.visibility, ps.is_archived FROM course_problem_sets cps "
            "JOIN problem_sets ps ON ps.id = cps.problem_set_id "
            "WHERE cps.course_id = ? AND cps.is_default = 1",
            (course_b,),
        ).fetchall()
        assert len(b_defaults) == 1
        assert b_defaults[0][0] != ps_b_archived
        assert b_defaults[0][1] == "private"
        assert b_defaults[0][2] == 0
    finally:
        chk.close()


@pytest.mark.asyncio
async def test_course_mount_bindings_realtime_hiding_and_cross_course_security(env):
    """覆盖课程挂载、隐藏/章节绑定互不覆盖、跨课防越权、作者撤回/归档实时隐藏与防穿透。"""
    client = env.client

    # 1. 作者创建 internal_public 练习册题目集（2 章 2 题，其中 1 题为 staging）
    r_ps = await client.post(
        "/api/problem-sets",
        json={"title": "数据结构精选题集", "organization_mode": "workbook", "visibility": "internal_public"},
        headers=env.admin_h,
    )
    assert r_ps.status_code == 200, r_ps.text
    ps_id = r_ps.json()["id"]

    sec1 = (
        await client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={"title": "第1章 线性表", "section_type": "chapter", "order_index": 0},
            headers=env.admin_h,
        )
    ).json()
    sec2 = (
        await client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={"title": "第2章 树与二叉树", "section_type": "chapter", "order_index": 1},
            headers=env.admin_h,
        )
    ).json()

    p1 = (
        await client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={
                "question_type": "mc",
                "question": "顺序表按索引访问时间复杂度？",
                "options": {"A": "O(1)", "B": "O(n)"},
                "correct_answer": "A",
                "explanation": "随机存取 O(1)",
                "knowledge_points": ["线性表"],
                "section_id": sec1["id"],
            },
            headers=env.admin_h,
        )
    ).json()
    p2 = (
        await client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={
                "question_type": "mc",
                "question": "完全二叉树高度为？",
                "options": {"A": "O(log n)", "B": "O(n)"},
                "correct_answer": "A",
                "explanation": "向下取整 log2 n + 1",
                "knowledge_points": ["二叉树"],
                "section_id": sec2["id"],
            },
            headers=env.admin_h,
        )
    ).json()

    # 将 p1 设为 staging 并写入题目短码，用于验证外部学习者作答不污染原作者题库状态 & 归档后短码防穿透
    p1_code = "CD-V450AA"
    async with env.sf() as db:
        p1_row = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == uuid.UUID(p1["id"])))).scalar_one()
        p1_row.problem_metadata = {
            "bank_status": "staging",
            "source_priority": "exercise",
            "problem_code": p1_code,
        }
        await db.commit()

    # 2. 学习者建两门私有课：course_1（挂载）、course_2（未挂载）
    c1 = (await client.post("/api/courses/", json={"name": "我的数据结构课"}, headers=env.learner_h)).json()
    c2 = (await client.post("/api/courses/", json={"name": "未挂载课程"}, headers=env.learner_h)).json()
    c1_id, c2_id = c1["id"], c2["id"]

    # 给 course_1 建 1 个知识节点以验证 ConceptMastery 联动
    kn_id = uuid.uuid4()
    async with env.sf() as db:
        db.add(KnowledgeNode(id=kn_id, course_id=uuid.UUID(c1_id), name="线性表", description="Linear list"))
        await db.commit()

    # 未挂载前，尝试以 course_2 上下文提交 p1 -> 404；伪造不匹配 problem_set_id -> 422
    assert (
        await client.post(
            "/api/quiz/submit",
            json={"problem_id": p1["id"], "user_answer": "A", "context": "course", "course_id": c2_id},
            headers=env.learner_h,
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/quiz/submit",
            json={
                "problem_id": p1["id"],
                "user_answer": "A",
                "context": "problem_set",
                "problem_set_id": str(uuid.uuid4()),
            },
            headers=env.learner_h,
        )
    ).status_code == 422

    # 3. 挂载到 course_1 + 一键按练习册初始化课程章节（幂等二次调用）
    m_res = await client.post(
        f"/api/courses/{c1_id}/problem-sets",
        json={"problem_set_id": ps_id},
        headers=env.learner_h,
    )
    assert m_res.status_code == 200, m_res.text

    init1 = await client.post(f"/api/courses/{c1_id}/problem-sets/{ps_id}/init-chapters", headers=env.learner_h)
    assert init1.status_code == 200, init1.text
    assert init1.json()["created_nodes"] == 2
    assert init1.json()["mapped_problems"] == 2

    init2 = await client.post(f"/api/courses/{c1_id}/problem-sets/{ps_id}/init-chapters", headers=env.learner_h)
    assert init2.status_code == 200, init2.text
    assert init2.json()["created_nodes"] == 0
    assert init2.json()["reused_nodes"] == 2

    # 查课程章节确认 source_type="manual" & identity_key=None
    async with env.sf() as db:
        nodes = (
            await db.execute(select(CourseContentTree).where(CourseContentTree.course_id == uuid.UUID(c1_id)))
        ).scalars().all()
        assert len(nodes) == 2
        assert all(n.source_type == "manual" for n in nodes)
        assert all((n.metadata_ or {}).get("identity_key") is None for n in nodes)
        ch1_node = next(n for n in nodes if n.title == "第1章 线性表")
        ch2_node = next(n for n in nodes if n.title == "第2章 树与二叉树")

    # 4. 题库列表包含挂载题且正确返回有效章节、is_external=True、can_edit=False
    bank = (await client.get(f"/api/question-bank/{c1_id}?include_staging=true", headers=env.learner_h)).json()
    assert bank["total"] == 2
    b_p1 = next(it for it in bank["items"] if it["id"] == p1["id"])
    assert b_p1["is_external"] is True
    assert b_p1["can_edit"] is False
    assert b_p1["content_node_id"] == str(ch1_node.id)
    assert b_p1["chapter_title"] == "第1章 线性表"

    # 5. 部分列 upsert 验证：先隐藏 p2 再改 p2 章节，不得把 is_hidden 冲掉；反之亦然
    hide_res = await client.post(
        f"/api/question-bank/{c1_id}/visibility",
        json={"problem_ids": [p2["id"]], "is_hidden": True},
        headers=env.learner_h,
    )
    assert hide_res.status_code == 200 and hide_res.json()["updated_count"] == 1

    bind_res = await client.patch(
        f"/api/question-bank/{c1_id}/problems/{p2['id']}/binding",
        json={"content_node_id": str(ch1_node.id)},
        headers=env.learner_h,
    )
    assert bind_res.status_code == 200
    assert bind_res.json()["is_hidden"] is True
    assert bind_res.json()["content_node_id"] == str(ch1_node.id)

    # 默认列表隐藏 p2（仅剩 p1），include_hidden=true 可见 2 题
    bank_active = (await client.get(f"/api/question-bank/{c1_id}?include_staging=true", headers=env.learner_h)).json()
    assert bank_active["total"] == 1
    bank_all = (
        await client.get(f"/api/question-bank/{c1_id}?include_staging=true&include_hidden=true", headers=env.learner_h)
    ).json()
    assert bank_all["total"] == 2

    # 6. 课程上下文答错 p1 -> 产生 LearningProgress / ProblemSRS / WrongAnswer / ConceptMastery，但不污染原题 staging
    sub = await client.post(
        "/api/quiz/submit",
        json={"problem_id": p1["id"], "user_answer": "B", "context": "course", "course_id": c1_id},
        headers=env.learner_h,
    )
    assert sub.status_code == 200 and sub.json()["is_correct"] is False

    async with env.sf() as db:
        p1_after = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == uuid.UUID(p1["id"])))).scalar_one()
        assert p1_after.problem_metadata.get("bank_status") == "staging"
        assert (
            await db.execute(
                select(ProblemSRS).where(
                    ProblemSRS.user_id == env.learner_id,
                    ProblemSRS.problem_id == uuid.UUID(p1["id"]),
                    ProblemSRS.course_id == uuid.UUID(c1_id),
                )
            )
        ).scalar_one_or_none() is not None
        assert (
            await db.execute(
                select(LearningProgress).where(
                    LearningProgress.user_id == env.learner_id,
                    LearningProgress.course_id == uuid.UUID(c1_id),
                    LearningProgress.content_node_id == ch1_node.id,
                )
            )
        ).scalar_one_or_none() is not None
        cm = (
            await db.execute(
                select(ConceptMastery).where(
                    ConceptMastery.user_id == env.learner_id,
                    ConceptMastery.knowledge_node_id == kn_id,
                )
            )
        ).scalar_one_or_none()
        assert cm is not None and cm.practice_count >= 1

    # 课程错题本与统计可见 p1
    assert len((await client.get(f"/api/wrong-answers/{c1_id}", headers=env.learner_h)).json()) == 1
    assert (await client.get(f"/api/wrong-answers/{c1_id}/stats", headers=env.learner_h)).json()["total"] == 1

    # 7. 作者下架为 private -> 学习者课程内实时隐藏（题库/错题/单题详情/题目短码全拦截，挂载列表标 is_unavailable=True）
    assert (
        await client.patch(f"/api/problem-sets/{ps_id}", json={"visibility": "private"}, headers=env.admin_h)
    ).status_code == 200

    mounts = (await client.get(f"/api/courses/{c1_id}/problem-sets", headers=env.learner_h)).json()
    ext_m = next(m for m in mounts if m["problem_set_id"] == ps_id)
    assert ext_m["is_unavailable"] is True

    assert (await client.get(f"/api/question-bank/{c1_id}?include_staging=true&include_hidden=true", headers=env.learner_h)).json()["total"] == 0
    assert (await client.get(f"/api/wrong-answers/{c1_id}", headers=env.learner_h)).json() == []
    assert (await client.get(f"/api/wrong-answers/{c1_id}/stats", headers=env.learner_h)).json()["total"] == 0
    assert (await client.get(f"/api/quiz/problems/{p1['id']}", headers=env.learner_h)).status_code == 404
    assert (
        await client.post(
            "/api/quiz/submit",
            json={"problem_id": p1["id"], "user_answer": "A", "context": "course", "course_id": c1_id},
            headers=env.learner_h,
        )
    ).status_code == 404

    # 重新公开再软归档 -> 验证防归档穿透（连 resolve_problem_by_code 与单题详情全部返回 404）
    assert (
        await client.patch(f"/api/problem-sets/{ps_id}", json={"visibility": "internal_public"}, headers=env.admin_h)
    ).status_code == 200
    assert (await client.delete(f"/api/problem-sets/{ps_id}", headers=env.admin_h)).status_code == 200
    assert (await client.get(f"/api/quiz/problems/{p1['id']}", headers=env.admin_h)).status_code == 404
    async with env.sf() as db:
        with pytest.raises(NotFoundError):
            await resolve_problem_by_code(db, user_id=env.admin_id, raw_code=p1_code)

    # 默认题集禁止卸下（409/422）
    default_m = next(m for m in mounts if m["is_default"])
    unmount_def = await client.delete(
        f"/api/courses/{c1_id}/problem-sets/{default_m['problem_set_id']}",
        headers=env.learner_h,
    )
    assert unmount_def.status_code in (409, 422)


@pytest.mark.asyncio
async def test_fork_workbook_replace_mount_and_past_papers_remap(env):
    """验证 Fork 完整深拷贝：练习册层级/parent_problem_id/replace_mount 绑定迁移 + 真题集 paper_config 重映射。"""
    client = env.client

    # 1. 作者创建 past_papers 题集（含 1 道题 + 1 套卷，带 legacy_asset_id）
    ps_pp = (
        await client.post(
            "/api/problem-sets",
            json={"title": "计网历年真题集", "organization_mode": "past_papers", "visibility": "internal_public"},
            headers=env.admin_h,
        )
    ).json()
    pp_prob = (
        await client.post(
            f"/api/problem-sets/{ps_pp['id']}/problems",
            json={
                "question_type": "mc",
                "question": "UDP 是否面向连接？",
                "options": {"A": "否", "B": "是"},
                "correct_answer": "A",
            },
            headers=env.admin_h,
        )
    ).json()
    pp_sec = (
        await client.post(
            f"/api/problem-sets/{ps_pp['id']}/sections",
            json={
                "title": "2025 期末卷",
                "section_type": "paper",
                "paper_config": {
                    "duration_minutes": 90,
                    "legacy_asset_id": str(uuid.uuid4()),
                    "sections": [{"title": "一、单选", "problem_ids": [pp_prob["id"]], "points_per_question": 5}],
                },
            },
            headers=env.admin_h,
        )
    ).json()

    # 独立 Fork 真题集 -> 检查 paper_config.sections[*].problem_ids 重映射到新题 ID 且 legacy_asset_id=None
    fork_pp = await client.post(f"/api/problem-sets/{ps_pp['id']}/fork", json={}, headers=env.learner_h)
    assert fork_pp.status_code == 200, fork_pp.text
    fork_pp_id = fork_pp.json()["problem_set_id"]
    assert fork_pp.json()["copied_problems"] == 1
    assert fork_pp.json()["copied_sections"] == 1

    fork_detail = (await client.get(f"/api/problem-sets/{fork_pp_id}", headers=env.learner_h)).json()
    fork_probs = (
        await client.get(
            f"/api/problem-sets/{fork_pp_id}/problems?include_exam_protected=true",
            headers=env.learner_h,
        )
    ).json()["items"]
    new_pp_pid = fork_probs[0]["id"]
    assert new_pp_pid != pp_prob["id"]
    fork_sec = fork_detail["sections"][0]
    assert fork_sec["paper_config"]["legacy_asset_id"] is None
    assert fork_sec["paper_config"]["sections"][0]["problem_ids"] == [new_pp_pid]

    # 2. 练习册挂载到私有课 -> init-chapters + 隐藏 1 题 -> replace_mount=True Fork -> 验证绑定完整迁移
    ps_wb = (
        await client.post(
            "/api/problem-sets",
            json={"title": "算法练习册", "organization_mode": "workbook", "visibility": "internal_public"},
            headers=env.admin_h,
        )
    ).json()
    sec_root = (
        await client.post(
            f"/api/problem-sets/{ps_wb['id']}/sections",
            json={"title": "图论", "section_type": "chapter", "order_index": 0},
            headers=env.admin_h,
        )
    ).json()
    sec_child = (
        await client.post(
            f"/api/problem-sets/{ps_wb['id']}/sections",
            json={"title": "最短路", "section_type": "chapter", "parent_id": sec_root["id"], "order_index": 1},
            headers=env.admin_h,
        )
    ).json()
    wb_p = (
        await client.post(
            f"/api/problem-sets/{ps_wb['id']}/problems",
            json={
                "question_type": "mc",
                "question": "Dijkstra 适用条件？",
                "options": {"A": "非负权", "B": "负权环"},
                "correct_answer": "A",
                "section_id": sec_child["id"],
            },
            headers=env.admin_h,
        )
    ).json()

    # past_papers 不可调用 init-chapters -> 422
    course = (await client.post("/api/courses/", json={"name": "算法课"}, headers=env.learner_h)).json()
    cid = course["id"]
    await client.post(f"/api/courses/{cid}/problem-sets", json={"problem_set_id": ps_pp["id"]}, headers=env.learner_h)
    assert (
        await client.post(f"/api/courses/{cid}/problem-sets/{ps_pp['id']}/init-chapters", headers=env.learner_h)
    ).status_code == 422

    await client.post(f"/api/courses/{cid}/problem-sets", json={"problem_set_id": ps_wb["id"]}, headers=env.learner_h)
    assert (
        await client.post(f"/api/courses/{cid}/problem-sets/{ps_wb['id']}/init-chapters", headers=env.learner_h)
    ).status_code == 200
    assert (
        await client.post(
            f"/api/question-bank/{cid}/visibility",
            json={"problem_ids": [wb_p["id"]], "is_hidden": True},
            headers=env.learner_h,
        )
    ).status_code == 200

    fork_wb = await client.post(
        f"/api/courses/{cid}/problem-sets/{ps_wb['id']}/fork",
        json={"replace_mount": True},
        headers=env.learner_h,
    )
    assert fork_wb.status_code == 200, fork_wb.text
    f_body = fork_wb.json()
    assert f_body["replaced_old_mount"] is True
    assert f_body["migrated_bindings"] == 1
    new_wb_ps_id = f_body["problem_set_id"]

    # 验证迁移后的绑定保留了 content_node_id 和 is_hidden=True，且原题集未被修改
    async with env.sf() as db:
        new_prob = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.problem_set_id == uuid.UUID(new_wb_ps_id)))
        ).scalar_one()
        binding = (
            await db.execute(
                select(CourseProblemBinding).where(
                    CourseProblemBinding.course_id == uuid.UUID(cid),
                    CourseProblemBinding.problem_id == new_prob.id,
                )
            )
        ).scalar_one()
        assert binding.content_node_id is not None
        assert binding.is_hidden is True


@pytest.mark.asyncio
async def test_unified_import_standalone_and_course_new_set(env, monkeypatch):
    """验证统一导入中心：脱离课程上传（course_id=None）+ 建独立题目集 + 课程内新建题集并自动挂载。"""
    client = env.client

    # Mock chunked upload 根目录到 tmp_path，避免污染本地仓库
    from services import chunked_upload as cu_mod

    monkeypatch.setattr(cu_mod.settings, "upload_dir", str(env.tmp_path / "uploads"))

    # 1. 脱离课程分片上传（course_id=None）
    raw_md = (
        "# 第一章 概述\n\n"
        "1. 操作系统的核心功能是什么？\n"
        "A. 资源管理\nB. 画图\n答案：A\n\n"
        "# 第二章 进程\n\n"
        "2. 进程与线程的根本区别是什么？\n"
        "A. 资源分配单位不同\nB. 语言不同\n答案：A\n"
    ).encode("utf-8")

    init_up = await client.post(
        "/api/uploads/sessions",
        json={"filename": "os_bank.md", "total_size": len(raw_md)},
        headers=env.learner_h,
    )
    assert init_up.status_code == 201, init_up.text
    uid = init_up.json()["session_id"]

    part = await client.put(
        f"/api/uploads/sessions/{uid}/chunks/0",
        files={"file": ("chunk0", raw_md, "application/octet-stream")},
        headers=env.learner_h,
    )
    assert part.status_code == 200, part.text

    done = await client.post(f"/api/uploads/sessions/{uid}/complete", headers=env.learner_h)
    assert done.status_code == 200, done.text
    src = done.json()
    assert src["course_id"] is None  # 绝不是字符串 "None"

    listed = await client.get("/api/uploads/sources", headers=env.learner_h)
    assert listed.status_code == 200
    assert any(s["source_id"] == src["source_id"] and s["course_id"] is None for s in listed.json())

    # 2. 写入真实 GeneratedAsset(asset_type="unified_import_job")，验证脱离课程 apply -> new_set + create_sections_from_chapters
    from models.generated_asset import GeneratedAsset

    monkeypatch.setattr(import_pipeline, "resolve_task_session_factory", lambda: env.sf)

    job_uuid = uuid.uuid4()
    job_id = str(job_uuid)
    base_job_content = {
        "status": "ready_for_review",
        "phase": "ready",
        "completed_steps": 2,
        "total_steps": 2,
        "error": None,
        "options": {"use_llm": False, "source_priority": "exercise", "skip_duplicates": True},
        "sources_summary": [{"source_id": src["source_id"], "filename": "os_bank.md", "role": "auto"}],
        "chapter_plan": {
            "items": [
                {"file_title": "第一章 概述", "normalized_key": "概述", "action": "create", "level": 0},
                {"file_title": "第二章 进程", "normalized_key": "进程", "action": "create", "level": 0},
            ]
        },
        "qa_match_report": None,
        "qa_verification": None,
        "candidate_problems": [
            {
                "question_type": "mc",
                "question": "操作系统的核心功能是什么？",
                "options": {"A": "资源管理", "B": "画图"},
                "correct_answer": "A",
                "explanation": "资源管理",
                "chapter_hint": "第一章 概述",
                "difficulty_layer": 1,
                "source_priority": "exercise",
            },
            {
                "question_type": "mc",
                "question": "进程与线程的根本区别是什么？",
                "options": {"A": "资源分配单位不同", "B": "语言不同"},
                "correct_answer": "A",
                "explanation": "资源分配",
                "chapter_hint": "第二章 进程",
                "difficulty_layer": 2,
                "source_priority": "exercise",
            },
        ],
        "candidate_flashcards": [],
        "duplicate_count": 0,
        "diagnostic_log": None,
        "apply_result": None,
    }

    async with env.sf() as db:
        db.add(
            GeneratedAsset(
                id=job_uuid,
                user_id=env.learner_id,
                course_id=None,
                asset_type=import_pipeline.UNIFIED_IMPORT_ASSET_TYPE,
                title="独立导入任务",
                content=dict(base_job_content),
                batch_id=job_uuid,
                version=1,
            )
        )
        await db.commit()

    sample_ps_uuid = uuid.uuid4()
    assert import_pipeline._build_import_action_url(job_uuid, course_id=None) == f"/sets?importJob={job_id}"
    assert (
        import_pipeline._build_import_action_url(
            job_uuid, course_id=None, target_problem_set_id=sample_ps_uuid
        )
        == f"/sets/{sample_ps_uuid}?importJob={job_id}"
    )

    apply_res = await client.post(
        f"/api/import-center/jobs/{job_id}/apply",
        json={
            "target_mode": "new_set",
            "new_set_title": "独立导入 OS 练习册",
            "new_set_organization_mode": "workbook",
            "new_set_visibility": "private",
            "create_sections_from_chapters": True,
            "apply_problems": True,
            "apply_chapters": False,
            "apply_flashcards": False,
        },
        headers=env.learner_h,
    )
    assert apply_res.status_code == 200, apply_res.text
    ar = apply_res.json()["apply_result"]
    new_ps_id = ar["problem_set_id"]
    assert new_ps_id is not None
    assert ar["problems_created"] == 2
    assert ar["sections_created"] == 2

    async with env.sf() as db:
        probs = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.problem_set_id == uuid.UUID(new_ps_id)))
        ).scalars().all()
        assert len(probs) == 2
        assert all(p.course_id is None and p.content_node_id is None for p in probs)
        assert all(p.section_id is not None for p in probs)
        secs = (
            await db.execute(select(ProblemSetSection).where(ProblemSetSection.problem_set_id == uuid.UUID(new_ps_id)))
        ).scalars().all()
        assert len(secs) == 2

    # 3. 课程内导入为新独立题集 + 自动挂载到课程 + 验证绑定写入而不污染原题 course_id/content_node_id
    course = (await client.post("/api/courses/", json={"name": "操作系统课"}, headers=env.learner_h)).json()
    cid = course["id"]
    job_uuid_2 = uuid.uuid4()
    job_id_2 = str(job_uuid_2)
    async with env.sf() as db:
        db.add(
            GeneratedAsset(
                id=job_uuid_2,
                user_id=env.learner_id,
                course_id=uuid.UUID(cid),
                asset_type=import_pipeline.UNIFIED_IMPORT_ASSET_TYPE,
                title="课内导入任务",
                content=dict(base_job_content),
                batch_id=job_uuid_2,
                version=1,
            )
        )
        await db.commit()

    apply_res_2 = await client.post(
        f"/api/import-center/jobs/{job_id_2}/apply",
        json={
            "target_mode": "new_set",
            "new_set_title": "课内新建 OS 挂载集",
            "new_set_organization_mode": "workbook",
            "create_sections_from_chapters": True,
            "mount_to_course": True,
            "apply_chapters": True,
            "create_new_chapters": True,
            "apply_problems": True,
            "apply_flashcards": False,
        },
        headers=env.learner_h,
    )
    assert apply_res_2.status_code == 200, apply_res_2.text
    ar2 = apply_res_2.json()["apply_result"]
    assert ar2["mounted_to_course"] is True
    ps2_id = ar2["problem_set_id"]

    async with env.sf() as db:
        probs2 = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.problem_set_id == uuid.UUID(ps2_id)))
        ).scalars().all()
        assert len(probs2) == 2
        assert all(p.course_id is None and p.content_node_id is None for p in probs2)
        bindings = (
            await db.execute(
                select(CourseProblemBinding).where(CourseProblemBinding.course_id == uuid.UUID(cid))
            )
        ).scalars().all()
        assert len(bindings) == 2
        assert all(b.content_node_id is not None for b in bindings)
