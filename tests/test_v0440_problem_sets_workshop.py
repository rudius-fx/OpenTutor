"""v0.44.0 题目集数据底座、存量无损迁移、P6 今日队列严隔离与独立题库工坊全链路测试。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from config import settings as global_settings
from database import Base, get_db
from main import app
from models.course import Course
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem
from models.problem_set import (
    CourseProblemSet,
    ProblemSet,
    ProblemSetSection,
)
from models.problem_srs import ProblemSRS
from models.quiz_round import QuizRound
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.auth.guest import GUEST_USER_EMAIL
from services.sqlite_migrations import REVISION, current_revision, upgrade_sqlite

SECRET = "opentutor-v0440-workshop-test-secret-32b"  # pragma: allowlist secret
ADMIN_EMAIL = "admin440@example.com"
ADMIN_PASS = "admin-strong-pass-440"  # pragma: allowlist secret
USER_EMAIL = "learner440@example.com"
USER_PASS = "learner-strong-pass-440"  # pragma: allowlist secret


def _configure_multi_user_env(monkeypatch: pytest.MonkeyPatch) -> None:
    auth_cfg = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", auth_cfg)
    monkeypatch.setattr(dependency, "settings", auth_cfg)
    monkeypatch.setattr(token_service, "settings", auth_cfg)
    monkeypatch.setattr(global_settings, "auth_enabled", True)
    monkeypatch.setattr(global_settings, "deployment_mode", "multi_user")
    monkeypatch.setattr(global_settings, "jwt_secret_key", SECRET)


@pytest_asyncio.fixture
async def workshop_env(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """创建开启 PRAGMA foreign_keys=ON 的隔离 SQLite 测试库与多角色账号（admin / user / guest）。"""
    _configure_multi_user_env(monkeypatch)
    db_file = tmp_path / "v0440_workshop.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. 注册首个管理员并开启开放注册与访客模式
            r = await client.post(
                "/api/auth/register",
                json={"email": ADMIN_EMAIL, "password": ADMIN_PASS, "name": "Admin440"},
            )
            assert r.status_code == 201, r.text
            r = await client.post(
                "/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASS}
            )
            assert r.status_code == 200, r.text
            admin_token = r.json()["access_token"]
            from services.auth.guest import set_guest_access_enabled
            from services.auth.registration import set_registration_mode

            async with session_factory() as db:
                await set_registration_mode(db, "open")
                await set_guest_access_enabled(db, True)
                await db.commit()

            # 2. 注册普通用户
            r = await client.post(
                "/api/auth/register",
                json={"email": USER_EMAIL, "password": USER_PASS, "name": "Learner440"},
            )
            assert r.status_code == 201, r.text
            r = await client.post(
                "/api/auth/login", json={"email": USER_EMAIL, "password": USER_PASS}
            )
            assert r.status_code == 200, r.text
            user_token = r.json()["access_token"]

            # 3. 访客登录
            r = await client.post("/api/auth/guest", json={})
            assert r.status_code == 200, r.text
            guest_token = r.json()["access_token"]

            yield {
                "client": client,
                "session_factory": session_factory,
                "admin_headers": {"Authorization": f"Bearer {admin_token}"},
                "user_headers": {"Authorization": f"Bearer {user_token}"},
                "guest_headers": {"Authorization": f"Bearer {guest_token}"},
            }
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_v0440_sqlite_migration_and_idempotent_backfill(tmp_path):
    """构造真实 sqlite_20261222_02 旧库，验证升级至 sqlite_20261222_03 的完整性、无损回填与双跑幂等性。"""
    db_file = tmp_path / "legacy_v0430.db"
    now = "2026-12-22 10:00:00.000000"
    admin_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    pub_cid = str(uuid.uuid4())
    int_cid = str(uuid.uuid4())
    priv_cid = str(uuid.uuid4())
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())
    p3_id = str(uuid.uuid4())
    paper_id = str(uuid.uuid4())
    round_id = str(uuid.uuid4())

    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE opentutor_schema_version (revision TEXT NOT NULL PRIMARY KEY);
            INSERT INTO opentutor_schema_version (revision) VALUES ('sqlite_20261222_02');

            CREATE TABLE users (
                id VARCHAR(36) PRIMARY KEY,
                email VARCHAR(255) NOT NULL UNIQUE,
                name VARCHAR(100) NOT NULL,
                hashed_password VARCHAR(255),
                is_active BOOLEAN NOT NULL DEFAULT 1,
                role VARCHAR(20) NOT NULL DEFAULT 'user',
                allow_shared_ai BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE courses (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name VARCHAR(200) NOT NULL,
                description TEXT,
                visibility VARCHAR(20) NOT NULL DEFAULT 'private',
                metadata JSON,
                active_scene VARCHAR(50),
                template_id VARCHAR(36),
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE course_content_tree (
                id VARCHAR(36) PRIMARY KEY,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                parent_id VARCHAR(36),
                title VARCHAR(255) NOT NULL,
                content TEXT,
                level INTEGER DEFAULT 0,
                order_index INTEGER DEFAULT 0,
                source_type VARCHAR(30) DEFAULT 'manual',
                content_category VARCHAR(30),
                metadata JSON,
                retired_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE practice_problems (
                id VARCHAR(36) PRIMARY KEY,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                content_node_id VARCHAR(36) REFERENCES course_content_tree(id) ON DELETE SET NULL,
                question_type VARCHAR(20) NOT NULL,
                question TEXT NOT NULL,
                options JSON,
                correct_answer TEXT,
                explanation TEXT,
                order_index INTEGER DEFAULT 0,
                knowledge_points JSON,
                source VARCHAR(20),
                difficulty_layer INTEGER,
                problem_metadata JSON,
                parent_problem_id VARCHAR(36) REFERENCES practice_problems(id) ON DELETE SET NULL,
                is_diagnostic BOOLEAN DEFAULT 0,
                source_batch_id VARCHAR(36),
                source_version INTEGER DEFAULT 1,
                is_archived BOOLEAN DEFAULT 0,
                source_owner VARCHAR(20) DEFAULT 'ai',
                locked BOOLEAN DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE problem_srs (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                problem_id VARCHAR(36) NOT NULL REFERENCES practice_problems(id) ON DELETE CASCADE,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                fsrs_difficulty FLOAT DEFAULT 5.0,
                fsrs_stability FLOAT DEFAULT 0.0,
                fsrs_reps INTEGER DEFAULT 0,
                fsrs_lapses INTEGER DEFAULT 0,
                fsrs_state VARCHAR(20) DEFAULT 'new',
                next_review_at DATETIME,
                last_reviewed_at DATETIME,
                last_rating INTEGER,
                total_reviews INTEGER DEFAULT 0,
                total_correct INTEGER DEFAULT 0,
                review_suspended BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, problem_id)
            );
            CREATE TABLE wrong_answers (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                problem_id VARCHAR(36) NOT NULL REFERENCES practice_problems(id) ON DELETE CASCADE,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                user_answer TEXT NOT NULL,
                correct_answer TEXT,
                explanation TEXT,
                error_category VARCHAR(30),
                knowledge_points JSON,
                diagnosis VARCHAR(30),
                error_detail JSON,
                review_count INTEGER DEFAULT 0,
                last_reviewed_at DATETIME,
                mastered BOOLEAN DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE quiz_rounds (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                content_node_id VARCHAR(36) REFERENCES course_content_tree(id) ON DELETE SET NULL,
                kind VARCHAR(20) DEFAULT 'quiz',
                status VARCHAR(20) DEFAULT 'in_progress',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME,
                expires_at DATETIME
            );
            CREATE UNIQUE INDEX uq_quiz_round_active_user_course_kind
                ON quiz_rounds(user_id, course_id, kind) WHERE status = 'in_progress';
            CREATE TABLE generated_assets (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                course_id VARCHAR(36) REFERENCES courses(id) ON DELETE SET NULL,
                asset_type VARCHAR(50) NOT NULL,
                title VARCHAR(200) NOT NULL,
                content JSON NOT NULL,
                metadata JSON,
                batch_id VARCHAR(36) NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                is_archived BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            "INSERT INTO users (id, email, name, role, allow_shared_ai) VALUES (?, ?, ?, 'admin', 1)",
            (admin_id, "admin@legacy.local", "Admin"),
        )
        conn.execute(
            "INSERT INTO users (id, email, name, role, allow_shared_ai) VALUES (?, ?, ?, 'user', 0)",
            (user_id, "user@legacy.local", "Learner"),
        )
        conn.execute(
            "INSERT INTO courses (id, user_id, name, visibility, metadata) VALUES (?, ?, ?, 'guest_public', ?)",
            (pub_cid, admin_id, "计算机网络", json.dumps({"guest_accessible": True})),
        )
        conn.execute(
            "INSERT INTO courses (id, user_id, name, visibility) VALUES (?, ?, ?, 'internal_public')",
            (int_cid, admin_id, "操作系统"),
        )
        conn.execute(
            "INSERT INTO courses (id, user_id, name, visibility) VALUES (?, ?, ?, 'private')",
            (priv_cid, user_id, "我的私有课"),
        )
        for pid, cid, q in (
            (p1_id, pub_cid, "TCP 三次握手第一步是什么？"),
            (p2_id, int_cid, "进程与线程的区别？"),
            (p3_id, priv_cid, "私有课程题目"),
        ):
            conn.execute(
                "INSERT INTO practice_problems (id, course_id, question_type, question, correct_answer, source, created_at) "
                "VALUES (?, ?, 'mc', ?, 'A', 'imported', ?)",
                (pid, cid, q, now),
            )
        conn.execute(
            "INSERT INTO problem_srs (id, user_id, problem_id, course_id, next_review_at) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), admin_id, p1_id, pub_cid, now),
        )
        conn.execute(
            "INSERT INTO wrong_answers (id, user_id, problem_id, course_id, user_answer) VALUES (?, ?, ?, ?, 'B')",
            (str(uuid.uuid4()), admin_id, p1_id, pub_cid),
        )
        conn.execute(
            "INSERT INTO quiz_rounds (id, user_id, course_id, kind, status, created_at) VALUES (?, ?, ?, 'exam', 'in_progress', ?)",
            (round_id, admin_id, pub_cid, now),
        )
        paper_content = {
            "duration_minutes": 90,
            "sections": [
                {
                    "id": "sec-1",
                    "title": "一、单选题",
                    "question_type": "mc",
                    "points_per_question": 5.0,
                    "problem_ids": [p1_id],
                }
            ],
        }
        paper_meta = {"origin": "manual", "source_label": "2025秋期末"}
        conn.execute(
            "INSERT INTO generated_assets (id, user_id, course_id, asset_type, title, content, metadata, batch_id) "
            "VALUES (?, ?, ?, 'exam_paper', '2025计网期末真题', ?, ?, ?)",
            (paper_id, admin_id, pub_cid, json.dumps(paper_content), json.dumps(paper_meta), str(uuid.uuid4())),
        )
        conn.commit()
    finally:
        conn.close()

    # 首次升级 + 二次重跑验证幂等
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    try:
        await upgrade_sqlite(engine)
        await upgrade_sqlite(engine)
    finally:
        await engine.dispose()

    check = sqlite3.connect(db_file)
    try:
        rev = check.execute("SELECT revision FROM opentutor_schema_version").fetchone()[0]
        assert rev == REVISION == "sqlite_20261222_04"
        fk_errors = check.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_errors == []

        # v0.45.0 公共课程退役：所有课程均已收敛为 private，原可见性完整保留在默认题集中
        non_private_courses = check.execute(
            "SELECT COUNT(*) FROM courses WHERE visibility != 'private'"
        ).fetchone()[0]
        assert non_private_courses == 0

        # 0 道题缺失 problem_set_id
        null_ps_probs = check.execute(
            "SELECT COUNT(*) FROM practice_problems WHERE problem_set_id IS NULL"
        ).fetchone()[0]
        assert null_ps_probs == 0

        # 3 门课对应 3 个默认题集且可见性继承正确
        sets = check.execute(
            "SELECT title, visibility, is_featured, is_course_default FROM problem_sets"
        ).fetchall()
        by_title = {r[0]: (r[1], r[2], r[3]) for r in sets}
        assert by_title["计算机网络"] == ("guest_public", 1, 1)
        assert by_title["操作系统"] == ("internal_public", 0, 1)
        assert by_title["我的私有课"] == ("private", 0, 1)

        # SRS & WrongAnswer 回填了 problem_set_id，但课程级 quiz_rounds.problem_set_id 保持 NULL
        assert check.execute("SELECT COUNT(*) FROM problem_srs WHERE problem_set_id IS NULL").fetchone()[0] == 0
        assert check.execute("SELECT COUNT(*) FROM wrong_answers WHERE problem_set_id IS NULL").fetchone()[0] == 0
        qr_ps_id = check.execute("SELECT problem_set_id FROM quiz_rounds WHERE id = ?", (round_id,)).fetchone()[0]
        assert qr_ps_id is None

        # 试卷镜像迁移仅 1 条（双跑幂等不重复）且 total_points 自动算出 5.0
        paper_secs = check.execute(
            "SELECT title, section_type, paper_config FROM problem_set_sections WHERE section_type = 'paper'"
        ).fetchall()
        assert len(paper_secs) == 1
        assert paper_secs[0][0] == "2025计网期末真题"
        cfg = json.loads(paper_secs[0][2])
        assert cfg["duration_minutes"] == 90
        assert cfg["total_points"] == 5.0
        assert cfg["legacy_asset_id"] == paper_id
    finally:
        check.close()


@pytest.mark.asyncio
async def test_delete_course_preserves_problems_and_avoids_quiz_round_conflict(workshop_env):
    """删课不删题、不撞工坊 QuizRound 唯一索引、不污染工坊记录，且删课后原默认题集可正常归档。"""
    client: AsyncClient = workshop_env["client"]
    sf = workshop_env["session_factory"]
    admin_h = workshop_env["admin_headers"]

    # 建课自动配默认题集
    r = await client.post("/api/courses/", json={"name": "数据结构课"}, headers=admin_h)
    assert r.status_code == 201, r.text
    course_id = uuid.UUID(r.json()["id"])

    # 查询默认题集并往里加 1 道题与 1 套试卷
    async with sf() as db:
        cps = (
            await db.execute(
                select(CourseProblemSet).where(
                    CourseProblemSet.course_id == course_id,
                    CourseProblemSet.is_default.is_(True),
                )
            )
        ).scalar_one()
        ps_id = cps.problem_set_id

    r = await client.post(
        f"/api/problem-sets/{ps_id}/problems",
        json={
            "question_type": "mc",
            "question": "栈的特点是？",
            "options": {"A": "LIFO", "B": "FIFO"},
            "correct_answer": "A",
        },
        headers=admin_h,
    )
    assert r.status_code == 200, r.text
    prob_id = uuid.UUID(r.json()["id"])

    # 在默认题集创建套卷并启动工坊进行中模考
    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections",
        json={
            "title": "期中卷",
            "section_type": "paper",
            "paper_config": {
                "duration_minutes": 60,
                "sections": [
                    {"title": "一、单选", "question_type": "mc", "points_per_question": 10, "problem_ids": [str(prob_id)]}
                ],
            },
        },
        headers=admin_h,
    )
    assert r.status_code == 200, r.text
    sec_id = r.json()["id"]

    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={},
        headers=admin_h,
    )
    assert r.status_code == 200, r.text
    workshop_round_id = uuid.UUID(r.json()["id"])

    # 同时在课程里制造一个进行中的课程级 exam QuizRound（含故意写入的 course_id）
    async with sf() as db:
        admin_user = (await db.execute(select(User).where(User.email == ADMIN_EMAIL))).scalar_one()
        db.add(
            QuizRound(
                id=uuid.uuid4(),
                user_id=admin_user.id,
                course_id=course_id,
                problem_set_id=None,
                kind="exam",
                status="in_progress",
            )
        )
        # 顺手把 prob.course_id 也设为 course_id 以检验 ON DELETE SET NULL
        p = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == prob_id))).scalar_one()
        p.course_id = course_id
        await db.commit()

    # 尚未删课时尝试删除默认题集应返回 409
    r = await client.delete(f"/api/problem-sets/{ps_id}", headers=admin_h)
    assert r.status_code == 409

    # 删课必须成功 204（绝不 500 IntegrityError，绝不误删题目）
    r = await client.delete(f"/api/courses/{course_id}", headers=admin_h)
    assert r.status_code == 204, r.text

    async with sf() as db:
        p = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == prob_id))).scalar_one_or_none()
        assert p is not None
        assert p.course_id is None
        assert p.problem_set_id == ps_id
        # 工坊进行中模考不受影响
        wr = (await db.execute(select(QuizRound).where(QuizRound.id == workshop_round_id))).scalar_one()
        assert wr.status == "in_progress"
        assert wr.problem_set_id == ps_id

    # 删课后原默认题集可正常软归档（无永久 409 死锁）
    r = await client.delete(f"/api/problem-sets/{ps_id}", headers=admin_h)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_visibility_governance_admin_privacy_and_guest_d23(workshop_env):
    """P7 三档可见性、管理员严禁读/改他人 private 题集、管理员不可篡改他人题干、访客 D23 零答案泄漏。"""
    client: AsyncClient = workshop_env["client"]
    admin_h = workshop_env["admin_headers"]
    user_h = workshop_env["user_headers"]
    guest_h = workshop_env["guest_headers"]

    # 普通用户新建私有题集（尝试直接建 guest_public 必须被拒 403）
    r = await client.post(
        "/api/problem-sets",
        json={"title": "越权测试", "visibility": "guest_public"},
        headers=user_h,
    )
    assert r.status_code == 403

    r = await client.post(
        "/api/problem-sets",
        json={"title": "学习者私密练习册", "organization_mode": "workbook", "visibility": "private"},
        headers=user_h,
    )
    assert r.status_code == 200, r.text
    user_ps_id = r.json()["id"]

    # 管理员绝对不可读取或操作他人 private 题集（统一 404）
    assert (await client.get(f"/api/problem-sets/{user_ps_id}", headers=admin_h)).status_code == 404
    assert (
        await client.patch(f"/api/problem-sets/{user_ps_id}", json={"is_featured": True}, headers=admin_h)
    ).status_code == 404

    # 普通用户加 1 道题，然后自行发布为 internal_public
    r = await client.post(
        f"/api/problem-sets/{user_ps_id}/problems",
        json={
            "question_type": "mc",
            "question": "HTTP 200 表示什么？",
            "options": {"A": "成功", "B": "未找到"},
            "correct_answer": "A",
            "explanation": "200 OK 表示请求成功。",
        },
        headers=user_h,
    )
    assert r.status_code == 200
    r = await client.patch(
        f"/api/problem-sets/{user_ps_id}",
        json={"visibility": "internal_public"},
        headers=user_h,
    )
    assert r.status_code == 200
    assert r.json()["visibility"] == "internal_public"

    # 普通用户仍不可自设 guest_public 或 is_featured
    assert (
        await client.patch(f"/api/problem-sets/{user_ps_id}", json={"visibility": "guest_public"}, headers=user_h)
    ).status_code == 403
    assert (
        await client.patch(f"/api/problem-sets/{user_ps_id}", json={"is_featured": True}, headers=user_h)
    ).status_code == 403

    # 访客此时不可见 internal_public 题集
    assert (await client.get(f"/api/problem-sets/{user_ps_id}", headers=guest_h)).status_code == 404

    # 管理员不可篡改他人公开题集标题（403），但可治理提升为 guest_public + is_featured
    assert (
        await client.patch(f"/api/problem-sets/{user_ps_id}", json={"title": "被篡改标题"}, headers=admin_h)
    ).status_code == 403

    r = await client.patch(
        f"/api/problem-sets/{user_ps_id}",
        json={"visibility": "guest_public", "is_featured": True},
        headers=admin_h,
    )
    assert r.status_code == 200
    assert r.json()["visibility"] == "guest_public"
    assert r.json()["is_featured"] is True

    # 访客可浏览广场与题目列表，但严守 D23 绝不泄露 correct_answer / explanation，且所有写接口 403
    r = await client.get("/api/problem-sets?scope=discover", headers=guest_h)
    assert r.status_code == 200
    assert any(item["id"] == user_ps_id for item in r.json()["items"])

    r = await client.get(f"/api/problem-sets/{user_ps_id}/problems", headers=guest_h)
    assert r.status_code == 200
    prob_item = r.json()["items"][0]
    assert "correct_answer" not in prob_item
    assert "explanation" not in prob_item
    assert prob_item["has_answer"] is True

    assert (
        await client.post("/api/problem-sets", json={"title": "访客建集"}, headers=guest_h)
    ).status_code == 403
    assert (
        await client.put(
            f"/api/problem-sets/{user_ps_id}/preference",
            json={"include_in_today_queue": True},
            headers=guest_h,
        )
    ).status_code == 403

    # 管理员可将他人公开题集下架为 private（同时自动取消精选）
    r = await client.patch(
        f"/api/problem-sets/{user_ps_id}",
        json={"visibility": "private"},
        headers=admin_h,
    )
    assert r.status_code == 200
    assert r.json()["visibility"] == "private"
    assert r.json()["is_featured"] is False


@pytest.mark.asyncio
async def test_standalone_practice_srs_wrong_answers_and_today_queue_p6(workshop_env):
    """验证 P6 严隔离：工坊刷他人原公开课题集不污染 course_id、默认不进今日队列、开启开关/挂载进队列、撤回私有立即停止泄露。"""
    client: AsyncClient = workshop_env["client"]
    sf = workshop_env["session_factory"]
    admin_h = workshop_env["admin_headers"]
    user_h = workshop_env["user_headers"]

    # 管理员建一门私有课，并将其默认题集公开发布为 guest_public（v0.45.0 共享能力统一由题目集承载）
    r = await client.post(
        "/api/courses/",
        json={"name": "管理员计网课程"},
        headers=admin_h,
    )
    assert r.status_code == 201, r.text
    admin_course_id = uuid.UUID(r.json()["id"])

    async with sf() as db:
        cps = (
            await db.execute(
                select(CourseProblemSet).where(
                    CourseProblemSet.course_id == admin_course_id,
                    CourseProblemSet.is_default.is_(True),
                )
            )
        ).scalar_one()
        admin_ps_id = cps.problem_set_id

        # 模拟存量题：既有 course_id=admin_course_id，又有 problem_set_id=admin_ps_id
        prob = PracticeProblem(
            course_id=admin_course_id,
            problem_set_id=admin_ps_id,
            question_type="mc",
            question="IP 协议位于 OSI 第几层？",
            options={"A": "网络层", "B": "传输层"},
            correct_answer="A",
            explanation="IP 是网络层协议。",
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        db.add(prob)
        await db.commit()
        prob_id = prob.id

    pub_res = await client.patch(
        f"/api/problem-sets/{admin_ps_id}",
        json={"visibility": "guest_public"},
        headers=admin_h,
    )
    assert pub_res.status_code == 200, pub_res.text

    # 普通用户 B 在工坊上下文（context="problem_set"）答错该题
    r = await client.post(
        "/api/quiz/submit",
        json={
            "problem_id": str(prob_id),
            "user_answer": "B",
            "context": "problem_set",
            "problem_set_id": str(admin_ps_id),
        },
        headers=user_h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_correct"] is False

    # 验证 ProblemSRS 与 WrongAnswer 严守 course_id=None、problem_set_id=admin_ps_id（绝不写入管理员 course_id）
    async with sf() as db:
        user_b = (await db.execute(select(User).where(User.email == USER_EMAIL))).scalar_one()
        srs = (
            await db.execute(
                select(ProblemSRS).where(
                    ProblemSRS.user_id == user_b.id,
                    ProblemSRS.problem_id == prob_id,
                )
            )
        ).scalar_one()
        assert srs.course_id is None
        assert srs.problem_set_id == admin_ps_id

        wa = (
            await db.execute(
                select(WrongAnswer).where(
                    WrongAnswer.user_id == user_b.id,
                    WrongAnswer.problem_id == prob_id,
                )
            )
        ).scalar_one()
        assert wa.course_id is None
        assert wa.problem_set_id == admin_ps_id
        wa_id = wa.id

        # 把复习时间调成已到期，验证 P6 今日队列严隔离
        srs.next_review_at = datetime.now(timezone.utc) - timedelta(hours=2)
        await db.commit()

    # 测试工坊 SRS 快捷操作（suspend → resume）绝不写入管理员 course_id
    r = await client.post(
        f"/api/quiz/problems/{prob_id}/srs-action",
        json={"action": "suspend", "context": "problem_set", "problem_set_id": str(admin_ps_id)},
        headers=user_h,
    )
    assert r.status_code == 200 and r.json()["review_suspended"] is True
    r = await client.post(
        f"/api/quiz/problems/{prob_id}/srs-action",
        json={"action": "resume", "context": "problem_set", "problem_set_id": str(admin_ps_id)},
        headers=user_h,
    )
    assert r.status_code == 200 and r.json()["review_suspended"] is False

    # 测试工坊错题本查询、重练与标掌握
    r = await client.get(f"/api/problem-sets/{admin_ps_id}/wrong-answers", headers=user_h)
    assert r.status_code == 200 and len(r.json()) == 1
    r = await client.post(
        f"/api/wrong-answers/{wa_id}/retry",
        json={"user_answer": "B"},
        headers=user_h,
    )
    assert r.status_code == 200 and r.json()["is_correct"] is False
    r = await client.post(
        f"/api/wrong-answers/{wa_id}/master",
        json={"mastered": True},
        headers=user_h,
    )
    assert r.status_code == 200 and r.json()["mastered"] is True

    # 重置 next_review_at 到期并核验 ProblemSRS.course_id 始终为 None
    async with sf() as db:
        user_b = (await db.execute(select(User).where(User.email == USER_EMAIL))).scalar_one()
        srs = (
            await db.execute(
                select(ProblemSRS).where(
                    ProblemSRS.user_id == user_b.id,
                    ProblemSRS.problem_id == prob_id,
                )
            )
        ).scalar_one()
        assert srs.course_id is None
        srs.next_review_at = datetime.now(timezone.utc) - timedelta(hours=2)
        await db.commit()

    # 【核心 P6 验证 1】未挂载、未开启开关时，B 的 GET /api/today 绝对不包含该题（哪怕管理员公开课仍存在）
    r = await client.get("/api/today", headers=user_h)
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["due"] == 0

    # 【核心 P6 验证 2】B 开启「加入今日复习」开关后自动进入 GET /api/today（source_type="problem_set"）
    r = await client.put(
        f"/api/problem-sets/{admin_ps_id}/preference",
        json={"include_in_today_queue": True},
        headers=user_h,
    )
    assert r.status_code == 200 and r.json()["include_in_today_queue"] is True

    r = await client.get("/api/today", headers=user_h)
    assert r.status_code == 200
    today_data = r.json()
    assert today_data["counts"]["due"] == 1
    due_item = today_data["due"][0]
    assert due_item["source_type"] == "problem_set"
    assert due_item["course_id"] is None
    assert due_item["problem_set_id"] == str(admin_ps_id)
    assert today_data["by_course"][0]["source_type"] == "problem_set"
    assert today_data["by_course"][0]["course_id"] == f"set:{admin_ps_id}"
    assert today_data["by_course"][0]["problem_set_id"] == str(admin_ps_id)

    # 单题集过滤 GET /api/today?problem_set_id=... + 两参同传 400
    r = await client.get(f"/api/today?problem_set_id={admin_ps_id}", headers=user_h)
    assert r.status_code == 200 and r.json()["counts"]["due"] == 1
    r = await client.get(
        f"/api/today?course_id={admin_course_id}&problem_set_id={admin_ps_id}",
        headers=user_h,
    )
    assert r.status_code == 422

    # 关闭开关 → 立刻移出今日队列
    r = await client.put(
        f"/api/problem-sets/{admin_ps_id}/preference",
        json={"include_in_today_queue": False},
        headers=user_h,
    )
    assert r.status_code == 200
    assert (await client.get("/api/today", headers=user_h)).json()["counts"]["due"] == 0

    # 【核心 P6 验证 3】B 将该题集挂载到 B 的私有课后，既有 ProblemSRS 无缝进入 B 课程今日队列
    r = await client.post("/api/courses/", json={"name": "B 的计网备考课"}, headers=user_h)
    assert r.status_code == 201
    b_course_id = uuid.UUID(r.json()["id"])

    async with sf() as db:
        db.add(
            CourseProblemSet(
                course_id=b_course_id,
                problem_set_id=admin_ps_id,
                sort_order=1,
                is_default=False,
            )
        )
        await db.commit()

    r = await client.get("/api/today", headers=user_h)
    assert r.status_code == 200
    today_after_mount = r.json()
    assert today_after_mount["counts"]["due"] == 1
    assert today_after_mount["due"][0]["source_type"] == "course"
    assert today_after_mount["due"][0]["course_id"] == str(b_course_id)

    # 【实时可见性复检】管理员将该题集撤回 private 后，B 的今日队列立即停止泄露
    r = await client.patch(
        f"/api/problem-sets/{admin_ps_id}",
        json={"visibility": "private"},
        headers=admin_h,
    )
    assert r.status_code == 200
    assert (await client.get("/api/today", headers=user_h)).json()["counts"]["due"] == 0
    assert (await client.get(f"/api/today?problem_set_id={admin_ps_id}", headers=user_h)).json()["counts"]["due"] == 0


@pytest.mark.asyncio
async def test_standalone_paper_exam_logged_in_and_guest(workshop_env):
    """验证独立真题套卷模考全链路：访客零写库防泄题判卷 + 登录用户并发防重、过期释放、交卷、报告与主观题调分。"""
    client: AsyncClient = workshop_env["client"]
    sf = workshop_env["session_factory"]
    admin_h = workshop_env["admin_headers"]
    user_h = workshop_env["user_headers"]
    guest_h = workshop_env["guest_headers"]

    # 管理员建 past_papers 真题集并设为 guest_public
    r = await client.post(
        "/api/problem-sets",
        json={"title": "计算机网络历年真题集", "organization_mode": "past_papers", "visibility": "guest_public"},
        headers=admin_h,
    )
    assert r.status_code == 200, r.text
    ps_id = r.json()["id"]

    # 加 1 道单选 + 1 道解答题
    p1 = (
        await client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={
                "question_type": "mc",
                "question": "UDP 是面向连接的协议吗？",
                "options": {"A": "是", "B": "否"},
                "correct_answer": "B",
                "explanation": "UDP 无连接。",
            },
            headers=admin_h,
        )
    ).json()
    p2 = (
        await client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={
                "question_type": "free_response",
                "question": "简述 TCP 拥塞控制四个阶段。",
                "correct_answer": "慢开始、拥塞避免、快重传、快恢复",
                "explanation": "标准四阶段。",
            },
            headers=admin_h,
        )
    ).json()

    # 建一套真题试卷 section
    sec = (
        await client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={
                "title": "2025年秋季期末真题",
                "section_type": "paper",
                "paper_config": {
                    "duration_minutes": 60,
                    "year": 2025,
                    "sections": [
                        {"title": "一、选择题", "question_type": "mc", "points_per_question": 40, "problem_ids": [p1["id"]]},
                        {"title": "二、解答题", "question_type": "free_response", "points_per_question": 60, "problem_ids": [p2["id"]]},
                    ],
                },
            },
            headers=admin_h,
        )
    ).json()
    sec_id = sec["id"]

    # 1. 访客开考 & 零写库判卷
    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={},
        headers=guest_h,
    )
    assert r.status_code == 200, r.text
    guest_exam = r.json()
    assert guest_exam["course_id"] is None
    assert guest_exam["problem_set_id"] == ps_id
    assert guest_exam["section_id"] == sec_id
    assert guest_exam["paper_id"] == sec_id
    assert "correct_answer" not in guest_exam["items"][0]

    # 访客零写库验证
    async with sf() as db:
        cnt = len((await db.execute(select(QuizRound))).scalars().all())
        assert cnt == 0

    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/grade-guest",
        json={
            "answers": [
                {"problem_id": p1["id"], "user_answer": "B"},
                {"problem_id": p2["id"], "user_answer": "慢开始、拥塞避免"},
            ]
        },
        headers=guest_h,
    )
    assert r.status_code == 200, r.text
    guest_report = r.json()
    assert guest_report["total_points"] == 100.0
    assert guest_report["earned_points"] == 40.0
    assert guest_report["items"][0]["is_correct"] is True
    assert guest_report["items"][1]["needs_manual_grading"] is True

    # 2. 登录用户开考、并发 409 防重、过期释放、交卷、调分与历史
    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={},
        headers=user_h,
    )
    assert r.status_code == 200, r.text
    round_id = r.json()["id"]

    # 第二次无 force_restart 必须返回 409
    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={"force_restart": False},
        headers=user_h,
    )
    assert r.status_code == 409

    # 模拟超时后自动释放唯一索引并可开新考
    async with sf() as db:
        qr = (await db.execute(select(QuizRound).where(QuizRound.id == uuid.UUID(round_id)))).scalar_one()
        qr.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        await db.commit()

    r = await client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={"force_restart": False},
        headers=user_h,
    )
    assert r.status_code == 200, r.text
    active_round_id = r.json()["id"]
    assert active_round_id != round_id

    # 交卷
    r = await client.post(
        f"/api/problem-sets/exams/{active_round_id}/submit",
        json={
            "answers": [
                {"problem_id": p1["id"], "user_answer": "B"},
                {"problem_id": p2["id"], "user_answer": "慢开始、拥塞避免、快重传、快恢复"},
            ]
        },
        headers=user_h,
    )
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["course_id"] is None
    assert report["problem_set_id"] == ps_id
    assert report["earned_points"] == 40.0

    # 主观题手动调分 PATCH /api/problem-sets/exams/{round_id}/scores
    r = await client.patch(
        f"/api/problem-sets/exams/{active_round_id}/scores",
        json={"overrides": [{"problem_id": p2["id"], "earned_points": 55.0}]},
        headers=user_h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["earned_points"] == 95.0

    # 模考历史可查
    r = await client.get(f"/api/problem-sets/{ps_id}/exams/history", headers=user_h)
    assert r.status_code == 200
    assert any(h["id"] == active_round_id and h["earned_points"] == 95.0 for h in r.json())
