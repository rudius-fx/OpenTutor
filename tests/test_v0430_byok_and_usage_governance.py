"""v0.43.0 个人加密 BYOK（LLM/MinerU）、共享 AI 授权与 contextvars 分人用量治理全链路测试。"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from config import settings as global_settings
from database import get_db
from libs.exceptions import LLMUnavailableError
from main import app
from models.course import Course
from models.practice import PracticeProblem
from models.usage_event import UsageEvent
from models.user import User
from models.user_ai_credential import UserAICredential
from routers import auth as auth_routes
from routers import quiz_submission as quiz_submission_routes
from services.agent.background_runtime import wait_for_background_tasks
from services.auth import dependency, jwt as token_service
from services.auth.guest import GUEST_USER_EMAIL
from services.import_center import mineru_client
from services.llm import router as llm_router
from services.llm.base_client import LLMClient
from services.llm.context import (
    LLMRequestContext,
    bind_llm_context,
    bind_user_llm_context_by_id,
    get_llm_context,
)
from services.llm.providers.mock_client import MockLLMClient
from services.llm.providers.openai_client import OpenAIClient
from services.llm.readiness import ensure_llm_ready, get_llm_runtime_status
from services.llm.user_credentials import (
    close_all_user_ai_caches,
    invalidate_user_ai_cache,
    validate_personal_custom_base_url,
)
from services.sqlite_migrations import REVISION, current_revision, upgrade_sqlite

SECRET = "opentutor-v0430-byok-test-secret-key-32bytes"  # pragma: allowlist secret
TEST_FERNET_KEY = Fernet.generate_key().decode("utf-8")
ADMIN_EMAIL = "admin430@example.com"
ADMIN_PASS = "admin-strong-pass-430"  # pragma: allowlist secret
USER_EMAIL = "learner430@example.com"
USER_PASS = "learner-strong-pass-430"  # pragma: allowlist secret


class _FakeCloudClient(LLMClient):
    """用于测试计量、流式中断、工具代理与故障隔离的轻量仿真云端客户端。"""

    def __init__(
        self,
        provider_name: str = "deepseek",
        model: str = "deepseek-chat",
        *,
        usage: dict | None = None,
        fail: bool = False,
        stream_chunks: list[str] | None = None,
        stream_fail_after: int | None = None,
        emit_stream_usage: bool = True,
    ):
        super().__init__()
        self.provider_name = provider_name
        self.model = model
        self._usage = usage if usage is not None else {"input_tokens": 120, "output_tokens": 80}
        self._fail = fail
        self._stream_chunks = stream_chunks if stream_chunks is not None else ["hello ", "world"]
        self._stream_fail_after = stream_fail_after
        self._emit_stream_usage = emit_stream_usage
        self.calls: int = 0

    async def chat(self, system_prompt, user_message, images=None, *, temperature=None):
        self.calls += 1
        if self._fail:
            raise RuntimeError("personal provider exploded")
        self._record_task_usage(self._usage)
        return "OK", dict(self._usage)

    async def extract(self, system_prompt, user_message):
        self.calls += 1
        if self._fail:
            raise RuntimeError("personal provider exploded")
        self._record_task_usage(self._usage)
        return "OK", dict(self._usage)

    async def stream_chat(self, system_prompt, user_message, images=None):
        self.calls += 1
        self._reset_task_usage()
        for idx, chunk in enumerate(self._stream_chunks):
            if self._stream_fail_after is not None and idx >= self._stream_fail_after:
                raise RuntimeError("stream interrupted")
            yield chunk
        if self._emit_stream_usage:
            self._record_task_usage(self._usage)


class _FakeCloudWithToolsClient(_FakeCloudClient):
    async def chat_with_tools(self, messages, tools):
        self.calls += 1
        self._record_task_usage(self._usage)
        return "done", [{"id": "tc-1", "name": "lookup", "arguments": {}}], dict(self._usage)


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0430.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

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
    monkeypatch.setattr(global_settings, "encryption_key", TEST_FERNET_KEY)
    monkeypatch.setattr(global_settings, "mineru_api_token", "global-mineru-secret-token")
    monkeypatch.setattr(global_settings, "mineru_model_version", "vlm")
    monkeypatch.setattr(global_settings, "deepseek_api_key", "sk-global-admin-secret-key")

    # 用仿真共享云端注册表替换全局 _registry，避免真实外网请求
    fake_shared_client = _FakeCloudWithToolsClient(provider_name="deepseek", model="deepseek-chat")
    fake_shared_registry = llm_router.ProviderRegistry()
    fake_shared_registry.register("deepseek", fake_shared_client, primary=True)
    monkeypatch.setattr(llm_router, "_registry", fake_shared_registry)

    app.state.test_session_factory = factory
    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(
                client=client,
                factory=factory,
                engine=engine,
                shared_client=fake_shared_client,
                shared_registry=fake_shared_registry,
            )
    finally:
        await wait_for_background_tasks(timeout=3.0)
        await close_all_user_ai_caches()
        app.dependency_overrides.pop(get_db, None)
        if hasattr(app.state, "test_session_factory"):
            delattr(app.state, "test_session_factory")
        await engine.dispose()


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict[str, str]:
    res = await client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _setup_admin_and_user(client: AsyncClient):
    r_admin = await client.post(
        "/api/auth/register",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASS, "name": "Site Admin"},
    )
    assert r_admin.status_code == 201, r_admin.text
    admin_id = r_admin.json()["id"]
    admin_headers = await _login_headers(client, ADMIN_EMAIL, ADMIN_PASS)

    r_mode = await client.put(
        "/api/admin/registration-settings",
        json={"registration_mode": "open"},
        headers=admin_headers,
    )
    assert r_mode.status_code == 200, r_mode.text

    r_user = await client.post(
        "/api/auth/register",
        json={"email": USER_EMAIL, "password": USER_PASS, "name": "Learner B"},
    )
    assert r_user.status_code == 201, r_user.text
    user_id = r_user.json()["id"]
    user_headers = await _login_headers(client, USER_EMAIL, USER_PASS)

    return admin_id, admin_headers, user_id, user_headers


# ── 1. Real SQLite schema upgrade: sqlite_20261222_01 -> sqlite_20261222_02 ──


@pytest.mark.asyncio
async def test_sqlite_upgrade_from_20261222_01_backfills_allow_shared_ai_and_indexes(tmp_path):
    db_path = tmp_path / "legacy_20261222_01.db"
    admin_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    guest_id = str(uuid.uuid4())
    now_sql = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE opentutor_schema_version (revision TEXT NOT NULL PRIMARY KEY);
            INSERT INTO opentutor_schema_version (revision) VALUES ('sqlite_20261222_01');
            CREATE TABLE users (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                email VARCHAR(255) UNIQUE,
                hashed_password VARCHAR(255),
                role VARCHAR(20) NOT NULL DEFAULT 'user',
                is_active BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE usage_events (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                course_id VARCHAR(36),
                agent_name VARCHAR(64),
                scene VARCHAR(64),
                model_provider VARCHAR(64) NOT NULL,
                model_name VARCHAR(128) NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd FLOAT NOT NULL DEFAULT 0.0,
                tool_calls INTEGER NOT NULL DEFAULT 0,
                metadata_json JSON,
                created_at DATETIME NOT NULL
            );
            CREATE INDEX ix_usage_events_user_id ON usage_events (user_id);
            CREATE INDEX ix_usage_events_created_at ON usage_events (created_at);
            """
        )
        conn.execute(
            "INSERT INTO users (id, name, email, role, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (admin_id, "Admin", "admin@test.local", "admin", now_sql),
        )
        conn.execute(
            "INSERT INTO users (id, name, email, role, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (user_id, "Regular", "user@test.local", "user", now_sql),
        )
        conn.execute(
            "INSERT INTO users (id, name, email, role, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (guest_id, "Guest", GUEST_USER_EMAIL, "guest", now_sql),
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
        await upgrade_sqlite(engine)
        # 幂等重跑
        await upgrade_sqlite(engine)
        async with engine.connect() as sa_conn:
            rev = await sa_conn.run_sync(current_revision)
            assert rev == REVISION == "sqlite_20261222_02"
    finally:
        await engine.dispose()

    conn = sqlite3.connect(db_path)
    try:
        rows = dict(conn.execute("SELECT email, allow_shared_ai FROM users").fetchall())
        assert rows["admin@test.local"] == 1
        assert rows["user@test.local"] == 0
        assert rows[GUEST_USER_EMAIL] == 0

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "user_ai_credentials" in tables

        indexes = {r[1] for r in conn.execute("PRAGMA index_list(usage_events)").fetchall()}
        assert "ix_usage_events_user_created" in indexes
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


# ── 2. Fernet encryption, Fail-Closed, SSRF, mask preservation & test isolation ──


@pytest.mark.asyncio
async def test_personal_byok_encryption_mask_ssrf_and_fail_closed(api, monkeypatch):
    _, _, user_id, user_headers = await _setup_admin_and_user(api.client)

    # 1) 缺 ENCRYPTION_KEY 时严格 Fail-Closed (422)，严禁明文落库
    monkeypatch.setattr(global_settings, "encryption_key", "")
    r_fail = await api.client.put(
        "/api/preferences/personal/ai",
        json={"provider": "deepseek", "provider_keys": {"deepseek": "sk-user-plaintext-secret"}},
        headers=user_headers,
    )
    assert r_fail.status_code == 422, r_fail.text

    # 2) 恢复 ENCRYPTION_KEY 后正常加密保存，原表无明文
    monkeypatch.setattr(global_settings, "encryption_key", TEST_FERNET_KEY)
    r_save = await api.client.put(
        "/api/preferences/personal/ai",
        json={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "provider_keys": {"deepseek": "sk-user-plaintext-secret"},
            "mineru_api_token": "mineru-personal-secret-999",
            "mineru_model_version": "pipeline",
        },
        headers=user_headers,
    )
    assert r_save.status_code == 200, r_save.text
    saved = r_save.json()
    assert saved["effective_source"] == "personal"
    assert saved["effective_mineru_source"] == "personal"
    assert saved["mineru_masked_token"] == "********"
    assert saved["mineru_model_version"] == "pipeline"

    async with api.factory() as db:
        cred = (
            await db.execute(select(UserAICredential).where(UserAICredential.user_id == uuid.UUID(user_id)))
        ).scalar_one()
        cipher_llm = cred.encrypted_provider_keys["deepseek"]
        assert "sk-user-plaintext-secret" not in cipher_llm
        assert "mineru-personal-secret-999" not in (cred.encrypted_mineru_token or "")

    # 3) 传入脱敏掩码 "********" 必须保留原密文而不覆盖
    r_mask = await api.client.put(
        "/api/preferences/personal/ai",
        json={
            "provider": "deepseek",
            "provider_keys": {"deepseek": "********"},
            "mineru_api_token": "********",
        },
        headers=user_headers,
    )
    assert r_mask.status_code == 200, r_mask.text
    async with api.factory() as db:
        cred_after = (
            await db.execute(select(UserAICredential).where(UserAICredential.user_id == uuid.UUID(user_id)))
        ).scalar_one()
        assert cred_after.encrypted_provider_keys["deepseek"] == cipher_llm

    # 4) 严禁本地后端（ollama）及非法 custom URL（http / 私网 / localhost / 内嵌账密）
    r_ollama = await api.client.put(
        "/api/preferences/personal/ai",
        json={"provider": "ollama"},
        headers=user_headers,
    )
    assert r_ollama.status_code == 422

    for bad_url in [
        "http://api.example.com/v1",
        "https://127.0.0.1:8080/v1",
        "https://169.254.169.254/latest",
        "https://10.0.0.1/v1",
        "https://localhost/v1",
        "https://user:pass@api.example.com/v1",
    ]:
        with pytest.raises(Exception):
            validate_personal_custom_base_url(bad_url)

    assert validate_personal_custom_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"

    # 5) OpenAIClient(skip_ping=True) 绝不发裸 /models 探活请求
    custom_client = OpenAIClient(
        "sk-test",
        "gpt-4o-mini",
        base_url="https://api.example.com/v1",
        name="custom",
        skip_ping=True,
    )
    assert await custom_client.ping() is True
    await custom_client.aclose()

    # 6) 个人连通性测试绝不回退站长全局 Key（未配 openai 时即使站长配了也不回退）
    monkeypatch.setattr(global_settings, "openai_api_key", "sk-admin-global-openai")
    r_test = await api.client.post(
        "/api/preferences/personal/ai/test",
        json={"provider": "openai"},
        headers=user_headers,
    )
    assert r_test.status_code == 422, r_test.text

    # 7) 清空当前激活 provider 的 Key 时自动清空 llm_provider，避免漂移
    r_clear = await api.client.put(
        "/api/preferences/personal/ai",
        json={"provider_keys": {"deepseek": ""}},
        headers=user_headers,
    )
    assert r_clear.status_code == 200, r_clear.text
    assert r_clear.json()["provider"] is None
    assert r_clear.json()["has_personal_llm"] is False
    assert r_clear.json()["effective_source"] == "none"


# ── 3. Permission matrix, best-effort degradation, metering & admin governance ──


@pytest.mark.asyncio
async def test_permission_matrix_best_effort_degradation_and_metering(api, monkeypatch):
    admin_id, admin_headers, user_id, user_headers = await _setup_admin_and_user(api.client)

    # 1) 普通用户默认无 AI 权限：/auth/me ai_available=False，contextvars 严格拦截 LLM 与 MinerU
    me_user = await api.client.get("/api/auth/me", headers=user_headers)
    assert me_user.status_code == 200
    assert me_user.json()["ai_available"] is False
    assert me_user.json()["allow_shared_ai"] is False

    me_admin = await api.client.get("/api/auth/me", headers=admin_headers)
    assert me_admin.status_code == 200
    assert me_admin.json()["ai_available"] is True
    assert me_admin.json()["allow_shared_ai"] is True

    async with bind_user_llm_context_by_id(api.factory, user_id, call_source="test") as ctx:
        assert ctx.credential_source == "none"
        assert ctx.mineru_source == "none"
        assert mineru_client.is_mineru_configured() is False
        with pytest.raises(LLMUnavailableError):
            llm_router.get_llm_client()
        with pytest.raises(LLMUnavailableError):
            llm_router.get_registry().get("small")
        with pytest.raises(LLMUnavailableError) as exc_info:
            await ensure_llm_ready("Chat")
        assert "personal AI API key" in exc_info.value.message
        runtime = await get_llm_runtime_status(probe_if_needed=False)
        assert runtime["status"] == "personal_key_required"

        # 2) best-effort 降级点验证：分类与截止日期抽取不抛 503
        from services.ingestion.classification import classify_content
        from services.ingestion.deadline_extractor import extract_deadlines_llm

        assert await classify_content("Some arbitrary unstructured PDF text without keywords") == "other"
        assert await extract_deadlines_llm("Homework due next Friday") == []

    # 3) 无 AI 权限普通用户自有课程提交错题返回 200 且后台 _auto_derive_diagnostic 不抛异常
    r_course = await api.client.post(
        "/api/courses/",
        json={"name": "User Own Course"},
        headers=user_headers,
    )
    assert r_course.status_code in (200, 201), r_course.text
    course_id = uuid.UUID(r_course.json()["id"])
    prob_id = uuid.uuid4()
    async with api.factory() as db:
        db.add(
            PracticeProblem(
                id=prob_id,
                course_id=course_id,
                question="2 + 2 = ?",
                question_type="mc",
                options={"A": "3", "B": "4"},
                correct_answer="B",
                difficulty_layer=2,
                order_index=1,
            )
        )
        await db.commit()

    monkeypatch.setattr(quiz_submission_routes, "async_session", api.factory)
    r_sub = await api.client.post(
        "/api/quiz/submit",
        json={"problem_id": str(prob_id), "user_answer": "A"},
        headers=user_headers,
    )
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["is_correct"] is False

    # 4) 管理员开启该用户 allow_shared_ai=True → 缓存立即失效，允许走共享 AI 并记账为 shared
    r_grant = await api.client.patch(
        f"/api/admin/users/{user_id}",
        json={"allow_shared_ai": True},
        headers=admin_headers,
    )
    assert r_grant.status_code == 200, r_grant.text
    assert r_grant.json()["allow_shared_ai"] is True

    me_user_after = await api.client.get("/api/auth/me", headers=user_headers)
    assert me_user_after.json()["ai_available"] is True

    async with bind_user_llm_context_by_id(api.factory, user_id, course_id=course_id, call_source="chat") as ctx:
        assert ctx.credential_source == "shared"
        assert mineru_client.is_mineru_configured() is True
        client = llm_router.get_llm_client()
        assert hasattr(client, "chat_with_tools") is True
        await client.chat("sys", "hi")
        await client.extract("sys", "extract")
        chunks = [c async for c in client.stream_chat("sys", "stream")]
        assert "".join(chunks) == "hello world"
        assert client.get_last_usage()["input_tokens"] == 120

    await wait_for_background_tasks(timeout=3.0)

    # 5) 配个人 BYOK → 走个人，关闭 allow_shared_ai 不影响个人 Key；个人 Key 报错绝不回退站长 Key
    r_byok = await api.client.put(
        "/api/preferences/personal/ai",
        json={"provider": "deepseek", "provider_keys": {"deepseek": "sk-personal-key-001"}},
        headers=user_headers,
    )
    assert r_byok.status_code == 200

    r_revoke = await api.client.patch(
        f"/api/admin/users/{user_id}",
        json={"allow_shared_ai": False},
        headers=admin_headers,
    )
    assert r_revoke.status_code == 200
    assert r_revoke.json()["has_personal_llm"] is True

    fake_personal_ok = _FakeCloudClient(
        provider_name="custom",
        model="my-personal-model",
        usage={"input_tokens": 500, "output_tokens": 250},
        emit_stream_usage=False,  # 模拟不回传 usage 的 custom 流式网关
    )
    personal_reg = llm_router.ProviderRegistry()
    personal_reg.register("custom", fake_personal_ok, primary=True)

    personal_ctx = LLMRequestContext(
        user_id=uuid.UUID(user_id),
        user_role="user",
        allow_shared_ai=False,
        course_id=course_id,
        call_source="personal_chat",
        credential_source="personal",
        personal_registry=personal_reg,
        db_factory=api.factory,
    )
    with bind_llm_context(personal_ctx):
        p_client = llm_router.get_llm_client()
        # 底层无 chat_with_tools 时 MeteredLLMClient 不伪造该属性
        assert hasattr(p_client, "chat_with_tools") is False
        await p_client.chat("sys", "personal call")
        stream_out = [c async for c in p_client.stream_chat("sys", "custom stream")]
        assert "".join(stream_out) == "hello world"

    # 个人 Key 故障绝不回退站长共享 Key
    shared_calls_before = api.shared_client.calls
    failing_reg = llm_router.ProviderRegistry()
    failing_reg.register("deepseek", _FakeCloudClient(fail=True), primary=True)
    failing_ctx = LLMRequestContext(
        user_id=uuid.UUID(user_id),
        user_role="user",
        allow_shared_ai=True,
        credential_source="personal",
        personal_registry=failing_reg,
        db_factory=api.factory,
    )
    with bind_llm_context(failing_ctx):
        with pytest.raises(RuntimeError, match="personal provider exploded"):
            await llm_router.get_llm_client().chat("sys", "boom")
    assert api.shared_client.calls == shared_calls_before

    # 流中断且无 usage 不误记账
    interrupted_reg = llm_router.ProviderRegistry()
    interrupted_reg.register(
        "deepseek",
        _FakeCloudClient(stream_chunks=["a", "b"], stream_fail_after=1, emit_stream_usage=False),
        primary=True,
    )
    interrupted_ctx = LLMRequestContext(
        user_id=uuid.UUID(user_id),
        user_role="user",
        allow_shared_ai=False,
        credential_source="personal",
        personal_registry=interrupted_reg,
        db_factory=api.factory,
    )
    with bind_llm_context(interrupted_ctx):
        with pytest.raises(RuntimeError, match="stream interrupted"):
            _ = [c async for c in llm_router.get_llm_client().stream_chat("sys", "fail")]

    await wait_for_background_tasks(timeout=3.0)

    # MockLLMClient 跳过包装
    mock_reg = llm_router.ProviderRegistry()
    mock_reg.register("mock", MockLLMClient(), primary=True)
    with bind_llm_context(
        LLMRequestContext(
            user_id=uuid.UUID(user_id),
            credential_source="personal",
            personal_registry=mock_reg,
            db_factory=api.factory,
        )
    ):
        assert isinstance(llm_router.get_llm_client(), MockLLMClient)

    # 6) 验证个人 /usage/summary 拆分与管理员 /admin/usage/users 聚合及权限
    r_summary = await api.client.get("/api/usage/summary?period=month", headers=user_headers)
    assert r_summary.status_code == 200, r_summary.text
    summary = r_summary.json()
    assert summary["shared_calls"] == 3  # chat + extract + stream_chat
    assert summary["personal_calls"] == 2  # personal chat + completed custom stream (0-token)
    assert summary["total_calls"] == 5

    r_forbidden = await api.client.get("/api/admin/usage/users", headers=user_headers)
    assert r_forbidden.status_code == 403

    r_admin_all = await api.client.get("/api/admin/usage/users?days=30&credential_source=all", headers=admin_headers)
    assert r_admin_all.status_code == 200, r_admin_all.text
    all_data = r_admin_all.json()
    assert all_data["summary"]["total_calls"] == 5
    assert all_data["summary"]["shared_calls"] == 3
    assert all_data["summary"]["personal_calls"] == 2
    assert len(all_data["users"]) == 1
    assert all_data["users"][0]["user_id"] == user_id

    r_admin_shared = await api.client.get(
        "/api/admin/usage/users?days=30&credential_source=shared",
        headers=admin_headers,
    )
    assert r_admin_shared.status_code == 200
    assert r_admin_shared.json()["summary"]["total_calls"] == 3
    assert r_admin_shared.json()["summary"]["personal_calls"] == 0

    r_admin_personal = await api.client.get(
        "/api/admin/usage/users?days=30&credential_source=personal",
        headers=admin_headers,
    )
    assert r_admin_personal.status_code == 200
    assert r_admin_personal.json()["summary"]["total_calls"] == 2
    assert r_admin_personal.json()["summary"]["shared_calls"] == 0


# ── 4. Durable Activity Engine & Scheduler context isolation ──


@pytest.mark.asyncio
async def test_durable_dispatch_and_scheduler_bind_per_user_context(api, monkeypatch):
    _, _, user_id, _ = await _setup_admin_and_user(api.client)

    from services.activity import engine_dispatch

    monkeypatch.setattr(engine_dispatch, "async_session", api.factory)
    # 无 AI 权限普通用户的 Durable Task 在 dispatch_task 顶层被 ensure_llm_ready 拒绝，绝不偷用站长 Key
    shared_before = api.shared_client.calls
    with pytest.raises(LLMUnavailableError):
        await engine_dispatch.dispatch_task(
            task_id=uuid.uuid4(),
            task_type="generate_quiz",
            user_id=uuid.UUID(user_id),
            payload={"course_id": str(uuid.uuid4())},
        )
    assert api.shared_client.calls == shared_before
    # 退出后上下文自动清理
    assert get_llm_context() is None

    # 验证定时任务 report generator 在无 AI 权限时降级规则摘要而不偷用站长 Key
    from services.report.generator import generate_daily_brief

    async with bind_user_llm_context_by_id(api.factory, user_id, call_source="scheduler:daily_brief"):
        async with api.factory() as db:
            brief = await generate_daily_brief(uuid.UUID(user_id), db)
            assert isinstance(brief, str) and len(brief) > 0
    assert api.shared_client.calls == shared_before
