"""测试设备配对 + 长期可吊销令牌（M2）与 CSRF 精确放行边界。"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from libs.exceptions import AppError
from models.course import Course
from models.device_token import DevicePairingCode, DeviceToken
from models.user import User
from routers import auth as auth_router
from routers import upload as upload_router
from services.auth import dependency as auth_dep
from services.auth import device_tokens as dt_service
from services.auth import jwt as jwt_service
from services.auth.password import hash_password

TEST_SECRET = "opentutor-device-token-test-secret-key-32bytes"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def device_auth_env(monkeypatch, tmp_path):
    dt_service.reset_exchange_rate_limits()
    csrf_was_loaded = "middleware.csrf" in sys.modules
    import middleware.csrf as csrf_module

    db_file = tmp_path / "device_tokens.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    fake_settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="single_user",
        environment="production",
        jwt_secret_key=TEST_SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
        max_upload_size_mb=10,
    )
    monkeypatch.setattr(auth_dep, "settings", fake_settings)
    monkeypatch.setattr(jwt_service, "settings", fake_settings)
    monkeypatch.setattr(auth_router, "settings", fake_settings)
    monkeypatch.setattr(csrf_module, "settings", fake_settings)
    monkeypatch.setattr(upload_router, "settings", fake_settings)

    async with factory() as db:
        user = User(
            id=uuid.uuid4(),
            name="Owner",
            email="owner@example.com",
            hashed_password=hash_password("password123"),
            is_active=True,
        )
        db.add(user)
        await db.flush()
        course = Course(id=uuid.uuid4(), user_id=user.id, name="Python")
        db.add(course)
        await db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_req, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    app.state.test_session_factory = factory
    app.add_middleware(csrf_module.CSRFMiddleware)
    app.include_router(auth_router.router, prefix="/api/auth")
    app.include_router(upload_router.router, prefix="/api/content")

    async def override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db

    jwt_token = jwt_service.create_access_token(str(user.id))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        yield client, factory, user, course, jwt_token, fake_settings

    dt_service.reset_exchange_rate_limits()
    await engine.dispose()
    if not csrf_was_loaded:
        sys.modules.pop("middleware.csrf", None)


async def _csrf_headers(client: AsyncClient, jwt_token: str) -> dict[str, str]:
    # 先发一次 GET 获取 csrf_token cookie
    r = await client.get("/api/auth/status")
    csrf_cookie = r.cookies.get("csrf_token") or client.cookies.get("csrf_token")
    assert csrf_cookie
    return {
        "Authorization": f"Bearer {jwt_token}",
        "X-CSRF-Token": csrf_cookie,
    }


@pytest.mark.asyncio
async def test_pairing_exchange_csrf_bypass_and_revoke_isolation(device_auth_env):
    client, factory, _user, course, jwt_token, _settings = device_auth_env
    headers = await _csrf_headers(client, jwt_token)

    # 1. JWT 生成两个配对码（模拟两台设备）
    p1 = await client.post("/api/auth/device-pairing", headers=headers)
    assert p1.status_code == 201, p1.text
    code1 = p1.json()["code"]
    assert "-" in code1

    p2 = await client.post("/api/auth/device-pairing", headers=headers)
    assert p2.status_code == 201
    code2 = p2.json()["code"]

    # 2. 独立客户端（无 cookie、无 CSRF header）兑换配对码
    # 并发双换同一配对码，仅允许 1 次成功
    async def _exchange(code: str, name: str):
        async with AsyncClient(transport=client._transport, base_url="https://test") as raw_client:
            return await raw_client.post(
                "/api/auth/device-pairing/exchange",
                json={"code": code, "device_name": name},
            )

    ex_a, ex_b = await asyncio.gather(_exchange(code1, "Obsidian-A"), _exchange(code1, "Obsidian-B"))
    statuses = sorted([ex_a.status_code, ex_b.status_code])
    assert statuses == [201, 401]
    winner = ex_a if ex_a.status_code == 201 else ex_b
    token1 = winner.json()["token"]
    token1_id = winner.json()["token_id"]
    assert token1.startswith("ot_dev_")

    ex2 = await _exchange(code2, "CLI-Laptop")
    assert ex2.status_code == 201
    token2 = ex2.json()["token"]

    # 3. 设备令牌无 cookie 调写接口 POST /api/content/markdown 应直接 200 且不种 csrf_token cookie
    async with AsyncClient(transport=client._transport, base_url="https://test") as dev_client:
        push_res = await dev_client.post(
            "/api/content/markdown",
            headers={"Authorization": f"Bearer {token1}"},
            json={"course_id": str(course.id), "path": "Python/ch1.md", "content": "# Hello\nBody"},
        )
        assert push_res.status_code == 200, push_res.text
        assert "csrf_token" not in push_res.cookies

        # 只读 GET 也能用设备令牌，并成功落盘 last_used_at
        me_res = await dev_client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert me_res.status_code == 200
        assert me_res.json()["email"] == "owner@example.com"

        # 最小权限边界：设备令牌禁止签发新配对码或吊销其他设备（403）
        forbid_pair = await dev_client.post(
            "/api/auth/device-pairing",
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert forbid_pair.status_code == 403
        forbid_list = await dev_client.get(
            "/api/auth/device-tokens",
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert forbid_list.status_code == 403

    async with factory() as db:
        t1_row = await db.get(DeviceToken, uuid.UUID(token1_id))
        assert t1_row is not None and t1_row.last_used_at is not None

    # 4. JWT 列出并吊销 token1 → token1 立刻 401，token2 依然 200
    list_res = await client.get("/api/auth/device-tokens", headers={"Authorization": f"Bearer {jwt_token}"})
    assert list_res.status_code == 200
    assert len(list_res.json()) == 2

    del_res = await client.delete(f"/api/auth/device-tokens/{token1_id}", headers=headers)
    assert del_res.status_code == 204

    async with AsyncClient(transport=client._transport, base_url="https://test") as dev_client:
        revoked_call = await dev_client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert revoked_call.status_code == 401

        other_call = await dev_client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token2}"},
        )
        assert other_call.status_code == 200


@pytest.mark.asyncio
async def test_expired_pairing_code_and_rate_limit(device_auth_env):
    client, factory, user, _course, _jwt_token, _settings = device_auth_env

    # 写入一个已过期配对码
    async with factory() as db:
        expired_code = "ABCD-EFGH"
        db.add(
            DevicePairingCode(
                user_id=user.id,
                code_hash=dt_service.hash_secret("ABCDEFGH"),
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
                created_at=datetime.now(timezone.utc) - timedelta(minutes=6),
            )
        )
        await db.commit()

    async with AsyncClient(transport=client._transport, base_url="https://test") as raw_client:
        res = await raw_client.post(
            "/api/auth/device-pairing/exchange",
            json={"code": expired_code, "device_name": "Obsidian"},
        )
        assert res.status_code == 401

        # 连续失败 10 次后应触发 429
        for _ in range(9):
            r = await raw_client.post(
                "/api/auth/device-pairing/exchange",
                json={"code": "ZZZZ-ZZZZ", "device_name": "Attacker"},
            )
            assert r.status_code == 401

        limited = await raw_client.post(
            "/api/auth/device-pairing/exchange",
            json={"code": "ZZZZ-ZZZZ", "device_name": "Attacker"},
        )
        assert limited.status_code == 429


@pytest.mark.asyncio
async def test_fake_device_token_cannot_bypass_csrf_when_auth_disabled(device_auth_env):
    client, _factory, _user, course, _jwt_token, fake_settings = device_auth_env
    fake_settings.auth_enabled = False  # production + auth_enabled=False

    async with AsyncClient(transport=client._transport, base_url="https://test") as raw_client:
        res = await raw_client.post(
            "/api/content/markdown",
            headers={"Authorization": "Bearer ot_dev_fake_token_longer_than_20_chars"},
            json={"course_id": str(course.id), "path": "a.md", "content": "# A\nBody"},
        )
        assert res.status_code == 403
        assert res.json()["code"] == "csrf_error"


def test_local_config_env_in_place_fallback_on_permission_error(monkeypatch, tmp_path):
    from services.llm import local_config

    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nLLM_PROVIDER=deepseek\nLLM_MODEL=deepseek-chat\n", encoding="utf-8")

    def _deny(*_args, **_kwargs):
        raise PermissionError("read-only parent dir")

    monkeypatch.setattr(local_config, "set_key", _deny)
    monkeypatch.setattr(local_config, "unset_key", _deny)

    local_config._set_env_key(env_file, "LLM_MODEL", "deepseek-reasoner")
    local_config._set_env_key(env_file, "OPENAI_API_KEY", "sk-test")
    local_config._unset_env_key(env_file, "LLM_PROVIDER")

    content = env_file.read_text(encoding="utf-8")
    assert "# comment" in content
    assert "LLM_MODEL=deepseek-reasoner" in content
    assert "OPENAI_API_KEY=sk-test" in content
    assert "LLM_PROVIDER=" not in content


@pytest.mark.asyncio
async def test_courses_overview_accessible_with_device_token(device_auth_env):
    from routers import courses as courses_router

    _client, factory, _user, _course, jwt_token, _settings = device_auth_env
    app = FastAPI()
    app.include_router(courses_router.router, prefix="/api/courses")

    async def override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as c:
        res = await c.get("/api/courses/overview", headers={"Authorization": f"Bearer {jwt_token}"})
        assert res.status_code == 200
        assert len(res.json()) == 1


