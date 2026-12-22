"""v0.42.0 多用户核心底座与公开课独立云端学习端到端回归测试。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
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
from models.generated_asset import GeneratedAsset
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from models.user_flashcard_srs import UserFlashcardSRS
from routers import auth as auth_routes
from services.agent.state import AgentContext
from services.agent.tools.flashcard_tools import generate_flashcards_tool, generate_notes_tool
from services.agent.tools.quiz_tools import generate_quiz_tool
from services.agent.tools.workspace import update_workspace
from services.auth import dependency, jwt as token_service
from services.auth.guest import GUEST_USER_EMAIL
from services.auth.password import hash_password
from services.sqlite_migrations import REVISION, current_revision, upgrade_sqlite

SECRET = "opentutor-v0420-multi-user-secret-key-32-bytes"  # pragma: allowlist secret
ADMIN_EMAIL = "admin@example.com"
ADMIN_PASS = "admin-strong-pass-1"  # pragma: allowlist secret
USER_B_EMAIL = "learner-b@example.com"
USER_B_PASS = "learner-b-pass-123"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0420.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory, engine=engine)
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict[str, str]:
    res = await client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _bootstrap_admin(client: AsyncClient) -> tuple[dict[str, str], str]:
    r = await client.post(
        "/api/auth/register",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASS, "name": "Site Admin"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["role"] == "admin"
    headers = await _login_headers(client, ADMIN_EMAIL, ADMIN_PASS)
    return headers, body["id"]


# ── 1. Real SQLite schema upgrade: sqlite_20261219_01 -> sqlite_20261222_01 ──


@pytest.mark.asyncio
async def test_sqlite_upgrade_from_20261219_backfills_roles_visibility_fsrs_and_suspended(tmp_path):
    db_path = tmp_path / "legacy_20261219.db"
    admin_id = str(uuid.uuid4())
    guest_id = str(uuid.uuid4())
    pub_course_id = str(uuid.uuid4())
    priv_course_id = str(uuid.uuid4())
    batch_id = str(uuid.uuid4())
    prob_suspended_id = str(uuid.uuid4())
    prob_active_id = str(uuid.uuid4())
    past_due_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_sql = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")

    # 构造精简版 sqlite_20261219_01 旧表（缺少 users.role / courses.visibility / problem_srs.review_suspended 与 3 张新表）
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);
            INSERT INTO alembic_version (version_num) VALUES ('sqlite_20261219_01');

            CREATE TABLE users (
                id VARCHAR(36) PRIMARY KEY,
                email VARCHAR(255),
                hashed_password VARCHAR(255),
                name VARCHAR(100) NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE courses (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name VARCHAR(200) NOT NULL,
                description TEXT,
                metadata JSON,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE practice_problems (
                id VARCHAR(36) PRIMARY KEY,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                content_node_id VARCHAR(36),
                question_type VARCHAR(30) NOT NULL,
                question TEXT NOT NULL,
                options JSON,
                correct_answer TEXT,
                explanation TEXT,
                order_index INTEGER NOT NULL DEFAULT 0,
                source VARCHAR(30) NOT NULL DEFAULT 'generated',
                source_batch_id VARCHAR(36),
                source_version INTEGER NOT NULL DEFAULT 1,
                is_archived BOOLEAN NOT NULL DEFAULT 0,
                is_diagnostic BOOLEAN NOT NULL DEFAULT 0,
                parent_problem_id VARCHAR(36),
                knowledge_points JSON,
                problem_metadata JSON,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE problem_srs (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                problem_id VARCHAR(36) NOT NULL REFERENCES practice_problems(id) ON DELETE CASCADE,
                course_id VARCHAR(36) NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                fsrs_difficulty FLOAT NOT NULL DEFAULT 5.0,
                fsrs_stability FLOAT NOT NULL DEFAULT 0.0,
                fsrs_reps INTEGER NOT NULL DEFAULT 0,
                fsrs_lapses INTEGER NOT NULL DEFAULT 0,
                fsrs_state VARCHAR(20) NOT NULL DEFAULT 'new',
                next_review_at DATETIME,
                last_reviewed_at DATETIME,
                total_reviews INTEGER NOT NULL DEFAULT 0,
                total_correct INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, problem_id)
            );

            CREATE TABLE generated_assets (
                id VARCHAR(36) PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                course_id VARCHAR(36) REFERENCES courses(id) ON DELETE CASCADE,
                asset_type VARCHAR(40) NOT NULL,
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
            "INSERT INTO users (id, email, hashed_password, name, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (admin_id, ADMIN_EMAIL, hash_password(ADMIN_PASS), "Legacy Owner", now_sql),
        )
        conn.execute(
            "INSERT INTO users (id, email, hashed_password, name, is_active, created_at) VALUES (?, ?, NULL, ?, 1, ?)",
            (guest_id, GUEST_USER_EMAIL, "Guest", now_sql),
        )
        conn.execute(
            "INSERT INTO courses (id, user_id, name, metadata, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (pub_course_id, admin_id, "Legacy Guest Course", json.dumps({"guest_accessible": True}), now_sql, now_sql),
        )
        conn.execute(
            "INSERT INTO courses (id, user_id, name, metadata, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (priv_course_id, admin_id, "Legacy Private Course", json.dumps({}), now_sql, now_sql),
        )
        # 两个版本的闪卡：v2 应优先生效，且 due 为带 Z 的 ISO 串
        v1_cards = {"cards": [{"front": "Q1", "back": "A1", "fsrs": {"reps": 1, "stability": 1.0, "difficulty": 4.0, "state": "review", "due": past_due_iso}}]}
        v2_cards = {"cards": [{"front": "Q1", "back": "A1", "fsrs": {"reps": 4, "stability": 9.5, "difficulty": 3.2, "state": "review", "due": past_due_iso}}]}
        conn.execute(
            "INSERT INTO generated_assets (id, user_id, course_id, asset_type, title, content, batch_id, version, is_archived, created_at, updated_at) VALUES (?, ?, ?, 'flashcards', 'Deck v1', ?, ?, 1, 0, ?, ?)",
            (str(uuid.uuid4()), admin_id, pub_course_id, json.dumps(v1_cards), batch_id, now_sql, now_sql),
        )
        conn.execute(
            "INSERT INTO generated_assets (id, user_id, course_id, asset_type, title, content, batch_id, version, is_archived, created_at, updated_at) VALUES (?, ?, ?, 'flashcards', 'Deck v2', ?, ?, 2, 0, ?, ?)",
            (str(uuid.uuid4()), admin_id, pub_course_id, json.dumps(v2_cards), batch_id, now_sql, now_sql),
        )
        # 旧题暂停复习在 problem_metadata JSON 中
        conn.execute(
            "INSERT INTO practice_problems (id, course_id, question_type, question, correct_answer, problem_metadata, created_at) VALUES (?, ?, 'mc', 'Suspended Q', 'A', ?, ?)",
            (prob_suspended_id, pub_course_id, json.dumps({"review_suspended": True, "suspended_at": past_due_iso, "source_priority": "past_exam"}), now_sql),
        )
        conn.execute(
            "INSERT INTO practice_problems (id, course_id, question_type, question, correct_answer, problem_metadata, created_at) VALUES (?, ?, 'mc', 'Normal Q', 'B', ?, ?)",
            (prob_active_id, pub_course_id, json.dumps({"source_priority": "exercise"}), now_sql),
        )
        conn.commit()
    finally:
        conn.close()

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    try:
        backup_path = await upgrade_sqlite(engine)
        assert backup_path is not None
        async with engine.connect() as c:
            assert await c.run_sync(current_revision) == REVISION
        # 幂等重跑（无新变更，返回 None）
        result2 = await upgrade_sqlite(engine)
        assert result2 is None
        async with engine.connect() as c:
            assert await c.run_sync(current_revision) == REVISION

        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as db:
            admin_user = (await db.execute(select(User).where(User.id == uuid.UUID(admin_id)))).scalar_one()
            guest_user = (await db.execute(select(User).where(User.id == uuid.UUID(guest_id)))).scalar_one()
            assert admin_user.role == "admin"
            assert guest_user.role == "guest"

            from models.problem_set import CourseProblemSet, ProblemSet

            pub_course = (await db.execute(select(Course).where(Course.id == uuid.UUID(pub_course_id)))).scalar_one()
            priv_course = (await db.execute(select(Course).where(Course.id == uuid.UUID(priv_course_id)))).scalar_one()
            # v0.45.0 公共课程退役：旧公开课收敛为 private，其默认题集继承 guest_public + is_featured=True
            assert pub_course.visibility == "private"
            assert priv_course.visibility == "private"
            pub_default_ps = (
                await db.execute(
                    select(ProblemSet)
                    .join(CourseProblemSet, CourseProblemSet.problem_set_id == ProblemSet.id)
                    .where(
                        CourseProblemSet.course_id == uuid.UUID(pub_course_id),
                        CourseProblemSet.is_default.is_(True),
                    )
                )
            ).scalar_one()
            assert pub_default_ps.visibility == "guest_public"
            assert pub_default_ps.is_featured is True

            # 验证闪卡 FSRS 回填且 v2 优先，并验证 SQLAlchemy WHERE due_at <= :horizon 命中！
            horizon = datetime.now(timezone.utc)
            due_rows = (
                await db.execute(
                    select(UserFlashcardSRS).where(
                        UserFlashcardSRS.user_id == uuid.UUID(admin_id),
                        UserFlashcardSRS.due_at <= horizon,
                    )
                )
            ).scalars().all()
            assert len(due_rows) == 1
            assert due_rows[0].fsrs_reps == 4
            assert due_rows[0].fsrs_stability == pytest.approx(9.5)

            # 验证旧 review_suspended 回填至 problem_srs 且已从 problem_metadata 清理
            srs_row = (
                await db.execute(
                    select(ProblemSRS).where(
                        ProblemSRS.user_id == uuid.UUID(admin_id),
                        ProblemSRS.problem_id == uuid.UUID(prob_suspended_id),
                    )
                )
            ).scalar_one()
            assert srs_row.review_suspended is True

            prob_row = (
                await db.execute(select(PracticeProblem).where(PracticeProblem.id == uuid.UUID(prob_suspended_id)))
            ).scalar_one()
            assert "review_suspended" not in (prob_row.problem_metadata or {})
            assert "suspended_at" not in (prob_row.problem_metadata or {})
            assert prob_row.problem_metadata.get("source_priority") == "past_exam"
    finally:
        await engine.dispose()


# ── 2. Three-tier registration, invite codes & multi-admin governance ──


@pytest.mark.asyncio
async def test_three_tier_registration_invite_codes_and_admin_governance(api):
    client = api.client
    admin_headers, admin_id = await _bootstrap_admin(client)

    # 默认模式为 invite_only：缺少/错误邀请码被拒
    bad_reg = await client.post(
        "/api/auth/register",
        json={"email": USER_B_EMAIL, "password": USER_B_PASS, "name": "Learner B"},
    )
    assert bad_reg.status_code == 422

    # 管理员创建 max_uses=1 的邀请码
    inv_res = await client.post(
        "/api/admin/invite-codes",
        json={"max_uses": 1, "expires_in_hours": 24, "note": "For Learner B"},
        headers=admin_headers,
    )
    assert inv_res.status_code == 201, inv_res.text
    invite = inv_res.json()
    code = invite["code"]
    assert code.startswith("OT-")
    assert invite["is_active"] is True

    # 重复邮箱（管理员邮箱）注册应返 409 且绝不误扣邀请码！
    dup_reg = await client.post(
        "/api/auth/register",
        json={"email": ADMIN_EMAIL, "password": USER_B_PASS, "name": "Dup", "invite_code": code},
    )
    assert dup_reg.status_code == 409

    # 邀请码仍保持 0/1，用户 B 成功注册并成为普通用户 user
    reg_b = await client.post(
        "/api/auth/register",
        json={"email": USER_B_EMAIL, "password": USER_B_PASS, "name": "Learner B", "invite_code": code.lower()},
    )
    assert reg_b.status_code == 201, reg_b.text
    user_b_id = reg_b.json()["id"]
    assert reg_b.json()["role"] == "user"

    # 同一邀请码已用尽，用户 C 再用应返 422
    reg_c_fail = await client.post(
        "/api/auth/register",
        json={"email": "c@example.com", "password": USER_B_PASS, "name": "C", "invite_code": code},
    )
    assert reg_c_fail.status_code == 422

    # 吊销新邀请码后不可用
    inv2 = (
        await client.post("/api/admin/invite-codes", json={"max_uses": 5}, headers=admin_headers)
    ).json()
    rev = await client.delete(f"/api/admin/invite-codes/{inv2['id']}", headers=admin_headers)
    assert rev.status_code == 200 and rev.json()["is_active"] is False
    reg_revoked = await client.post(
        "/api/auth/register",
        json={"email": "c@example.com", "password": USER_B_PASS, "name": "C", "invite_code": inv2["code"]},
    )
    assert reg_revoked.status_code == 422

    # 切换注册模式为 open -> 无需邀请码直接注册
    set_open = await client.put(
        "/api/admin/registration-settings",
        json={"registration_mode": "open"},
        headers=admin_headers,
    )
    assert set_open.status_code == 200
    reg_c_ok = await client.post(
        "/api/auth/register",
        json={"email": "c@example.com", "password": USER_B_PASS, "name": "User C"},
    )
    assert reg_c_ok.status_code == 201 and reg_c_ok.json()["role"] == "user"

    # 切换为 closed -> 返回 403 registration_closed
    await client.put(
        "/api/admin/registration-settings",
        json={"registration_mode": "closed"},
        headers=admin_headers,
    )
    reg_closed = await client.post(
        "/api/auth/register",
        json={"email": "d@example.com", "password": USER_B_PASS, "name": "User D"},
    )
    assert reg_closed.status_code == 403 and reg_closed.json()["code"] == "registration_closed"

    # 非管理员调用管理员与全局配置接口全部 403；但 /preferences/parse-nl 仍允许普通用户
    user_b_headers = await _login_headers(client, USER_B_EMAIL, USER_B_PASS)
    for method, path, payload in [
        ("GET", "/api/admin/users", None),
        ("GET", "/api/admin/registration-settings", None),
        ("PUT", "/api/admin/registration-settings", {"registration_mode": "open"}),
        ("POST", "/api/admin/invite-codes", {"max_uses": 1}),
        ("GET", "/api/preferences/runtime/llm", None),
        ("GET", "/api/auth/guest-settings", None),
        ("PUT", "/api/auth/guest-settings", {"enabled": True}),
        ("POST", "/api/progress/templates/seed", {}),
    ]:
        r = await client.request(method, path, json=payload, headers=user_b_headers)
        assert r.status_code == 403, f"Expected 403 for {method} {path}, got {r.status_code}"

    parse_nl = await client.post(
        "/api/preferences/parse-nl",
        json={"text": "prefer concise explanations"},
        headers=user_b_headers,
    )
    assert parse_nl.status_code != 403

    # 最后一名活跃管理员防锁死守卫（禁止自禁用、禁止降级最后管理员）
    self_disable = await client.patch(
        f"/api/admin/users/{admin_id}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert self_disable.status_code == 422

    last_admin_demote = await client.patch(
        f"/api/admin/users/{admin_id}",
        json={"role": "user"},
        headers=admin_headers,
    )
    assert last_admin_demote.status_code == 422

    # 提升 User B 为第二管理员后，允许降级原管理员，但随后不能降级仅存的 User B
    promote_b = await client.patch(
        f"/api/admin/users/{user_b_id}",
        json={"role": "admin"},
        headers=admin_headers,
    )
    assert promote_b.status_code == 200 and promote_b.json()["role"] == "admin"

    demote_a = await client.patch(
        f"/api/admin/users/{admin_id}",
        json={"role": "user"},
        headers=user_b_headers,
    )
    assert demote_a.status_code == 200 and demote_a.json()["role"] == "user"

    # 恢复原管理员并演示重置密码 + 本人改密
    await client.patch(f"/api/admin/users/{admin_id}", json={"role": "admin"}, headers=user_b_headers)
    await client.patch(f"/api/admin/users/{user_b_id}", json={"role": "user"}, headers=admin_headers)

    reset_res = await client.post(
        f"/api/admin/users/{user_b_id}/reset-password",
        json={"new_password": "new-reset-password-9"},
        headers=admin_headers,
    )
    assert reset_res.status_code == 200
    b_new_headers = await _login_headers(client, USER_B_EMAIL, "new-reset-password-9")

    change_res = await client.post(
        "/api/auth/change-password",
        json={
            "current_password": "new-reset-password-9",
            "new_password": "self-changed-pass-9",
        },
        headers=b_new_headers,
    )
    assert change_res.status_code == 200
    await _login_headers(client, USER_B_EMAIL, "self-changed-pass-9")


# ── 3. Three-tier visibility, public course cloud learning & zero shared pollution ──


@pytest.mark.asyncio
async def test_public_course_visibility_cloud_learning_and_zero_shared_pollution(api):
    """v0.45.0：课程严格私有隔离；跨用户共享通过题目工坊与课程挂载完成，且保持个人云端数据零污染。"""
    from models.problem_set import CourseProblemSet

    client = api.client
    admin_headers, admin_id = await _bootstrap_admin(client)

    # 开放注册创建普通用户 B
    await client.put(
        "/api/admin/registration-settings",
        json={"registration_mode": "open"},
        headers=admin_headers,
    )
    reg_b = await client.post(
        "/api/auth/register",
        json={"email": USER_B_EMAIL, "password": USER_B_PASS, "name": "Learner B"},
    )
    assert reg_b.status_code == 201
    user_b_id = reg_b.json()["id"]
    b_headers = await _login_headers(client, USER_B_EMAIL, USER_B_PASS)

    # v0.45.0 任何角色尝试创建非 private 课程均被 422 拒绝
    assert (
        await client.post(
            "/api/courses/",
            json={"name": "Illegal Guest Course", "visibility": "guest_public"},
            headers=b_headers,
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/courses/",
            json={"name": "Illegal Internal Course", "visibility": "internal_public"},
            headers=admin_headers,
        )
    ).status_code == 422

    # 管理员创建 1 门私有课，并将其默认题集公开发布为 internal_public；User B 创建自己的私有课并挂载该题集
    admin_c = (
        await client.post("/api/courses/", json={"name": "Admin Networking"}, headers=admin_headers)
    ).json()
    b_c = (
        await client.post("/api/courses/", json={"name": "Learner B Networking"}, headers=b_headers)
    ).json()
    admin_cid = uuid.UUID(admin_c["id"])
    b_cid = uuid.UUID(b_c["id"])
    admin_uuid = uuid.UUID(admin_id)
    user_b_uuid = uuid.UUID(user_b_id)

    # 种子数据：管理员课程章节、题目（staging 状态）、闪卡批次、概念
    node_id = uuid.uuid4()
    prob_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    concept_id = uuid.uuid4()
    async with api.factory() as db:
        admin_cps = (
            await db.execute(
                select(CourseProblemSet).where(
                    CourseProblemSet.course_id == admin_cid,
                    CourseProblemSet.is_default.is_(True),
                )
            )
        ).scalar_one()
        admin_ps_id = admin_cps.problem_set_id
        db.add_all(
            [
                CourseContentTree(
                    id=node_id,
                    course_id=admin_cid,
                    title="Ch1 TCP/IP",
                    content="TCP uses 3-way handshake.",
                    level=1,
                    order_index=0,
                ),
                KnowledgeNode(
                    id=concept_id,
                    course_id=admin_cid,
                    name="TCP Handshake",
                    description="3-way handshake",
                ),
                PracticeProblem(
                    id=prob_id,
                    course_id=admin_cid,
                    problem_set_id=admin_ps_id,
                    content_node_id=node_id,
                    question_type="mc",
                    question="How many steps in TCP handshake?",
                    options={"A": "2", "B": "3"},
                    correct_answer="B",
                    explanation="SYN, SYN-ACK, ACK",
                    order_index=0,
                    source="generated",
                    knowledge_points=["TCP Handshake"],
                    problem_metadata={"bank_status": "staging", "source_priority": "exercise"},
                ),
                GeneratedAsset(
                    id=uuid.uuid4(),
                    user_id=admin_uuid,
                    course_id=admin_cid,
                    asset_type="flashcards",
                    title="Net Deck",
                    batch_id=batch_id,
                    version=1,
                    is_archived=False,
                    content={
                        "cards": [
                            {
                                "id": "c-0",
                                "front": "TCP?",
                                "back": "Transmission Control Protocol",
                                "knowledge_points": ["TCP Handshake"],
                            }
                        ]
                    },
                ),
            ]
        )
        await db.commit()

    # 管理员将默认题集设为 internal_public
    pub_ps_res = await client.patch(
        f"/api/problem-sets/{admin_ps_id}",
        json={"visibility": "internal_public"},
        headers=admin_headers,
    )
    assert pub_ps_res.status_code == 200

    # User B 只能看见自己的私有课，完全不可见管理员课程（404）
    ov_b = (await client.get("/api/courses/overview", headers=b_headers)).json()
    assert [c["id"] for c in ov_b] == [str(b_cid)]
    assert (await client.get(f"/api/courses/{admin_cid}", headers=b_headers)).status_code == 404

    # User B 将管理员的公开题集挂载到自己的私有课程
    mount_res = await client.post(
        f"/api/courses/{b_cid}/problem-sets",
        json={"problem_set_id": str(admin_ps_id)},
        headers=b_headers,
    )
    assert mount_res.status_code == 200, mount_res.text

    # 1. User B 在自己课程中答错挂载题 -> 云端记录属于 User B 与 b_cid，绝不写穿管理员题库 staging 状态
    sub_b = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(prob_id), "user_answer": "A", "context": "course", "course_id": str(b_cid)},
        headers=b_headers,
    )
    assert sub_b.status_code == 200, sub_b.text
    assert sub_b.json()["is_correct"] is False

    # 2. User B 挂起题目 SRS -> 仅写入 User B 的 ProblemSRS.review_suspended，不写作者 JSON
    susp_b = await client.post(
        f"/api/quiz/problems/{prob_id}/srs-action",
        json={"action": "suspend", "context": "course", "course_id": str(b_cid)},
        headers=b_headers,
    )
    assert susp_b.status_code == 200, susp_b.text
    assert susp_b.json()["review_suspended"] is True

    # 3. 管理员在自己课程复习闪卡，恶意伪造 body.card.course_id 为 b_cid -> 服务端锁死 target_asset.course_id=admin_cid
    rev_card = await client.post(
        "/api/flashcards/review",
        json={
            "card": {"front": "TCP?", "back": "Transmission Control Protocol", "course_id": str(b_cid)},
            "rating": 3,
            "batch_id": str(batch_id),
            "card_index": 0,
        },
        headers=admin_headers,
    )
    assert rev_card.status_code == 200, rev_card.text

    # 4. 管理员读写个人笔记，User B 无权访问管理员私有课的个人笔记（404）
    put_note = await client.put(
        f"/api/notes/personal/{admin_cid}/by-node/{node_id}",
        json={"markdown": "# My TCP Notes\nRemember SYN-ACK!"},
        headers=admin_headers,
    )
    assert put_note.status_code == 200 and put_note.json()["exists"] is True
    assert (
        await client.get(f"/api/notes/personal/{admin_cid}/by-node/{node_id}", headers=b_headers)
    ).status_code == 404

    # 5. User B 可拉取自己课程的 /today、progress、错题本，且重做错题不污染管理员原题
    assert (await client.get("/api/today", headers=b_headers)).status_code == 200
    assert (await client.get(f"/api/progress/courses/{b_cid}", headers=b_headers)).status_code == 200

    wa_b = (await client.get(f"/api/wrong-answers/{b_cid}", headers=b_headers)).json()
    assert len(wa_b) == 1
    retry_b = await client.post(
        f"/api/wrong-answers/{wa_b[0]['id']}/retry",
        json={"user_answer": "B"},
        headers=b_headers,
    )
    assert retry_b.status_code == 200, retry_b.text
    assert retry_b.json()["is_correct"] is True

    # 6. 数据库零污染深度断言
    async with api.factory() as db:
        prob_row = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == prob_id))).scalar_one()
        assert prob_row.problem_metadata.get("bank_status") == "staging"
        assert "review_suspended" not in (prob_row.problem_metadata or {})

        deck_row = (await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == batch_id))).scalar_one()
        assert "fsrs" not in deck_row.content["cards"][0]

        admin_fc_srs = (
            await db.execute(
                select(UserFlashcardSRS).where(
                    UserFlashcardSRS.user_id == admin_uuid,
                    UserFlashcardSRS.batch_id == batch_id,
                    UserFlashcardSRS.card_index == 0,
                )
            )
        ).scalar_one()
        assert admin_fc_srs.course_id == admin_cid  # 未被伪造的 b_cid 污染
        assert admin_fc_srs.fsrs_reps == 1

        # 7. Chat Agent 写工具阻断非作者上下文
        ctx_non_owner = AgentContext(
            user_id=user_b_uuid,
            course_id=admin_cid,
            user_message="generate quiz",
        )
        ctx_non_owner.metadata["is_course_owner"] = False
        r_quiz = await generate_quiz_tool.run({}, ctx_non_owner, db)
        r_fc = await generate_flashcards_tool.run({}, ctx_non_owner, db)
        r_notes = await generate_notes_tool.run({}, ctx_non_owner, db)
        r_ws = await update_workspace.run(
            {"commands": [{"command": "set_layout", "tree_collapsed": True}]},
            ctx_non_owner,
            db,
        )
        assert r_quiz.success is False
        assert r_fc.success is False
        assert r_notes.success is False
        assert r_ws.success is False
