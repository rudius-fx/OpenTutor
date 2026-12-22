"""First-run account setup, end to end (B1-B6).

These run against the real ``main.app`` on a temporary SQLite database, so what
is actually under test is the real router registry ("is `/api/auth/status`
reachable with auth switched off?"), the real ``users`` table ("did adoption
keep the row's identity and its courses?") and the real auth dependency ("does
the token issued afterwards open existing data?").

Settings are patched rather than reloaded: flipping the whole app to
``AUTH_ENABLED=true`` would also add the CSRF middleware, which is a different
test subject.
"""

from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from main import app
from models.course import Course
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-test-secret-at-least-32-bytes"  # pragma: allowlist secret
OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path):
    """The real app against a throwaway database, with the real settings."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory)
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.fixture
def auth_on(monkeypatch):
    """Turn authentication on for one test without rebuilding the app."""
    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="single_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)
    return settings


async def _users(api):
    async with api.factory() as session:
        return (await session.execute(select(User))).scalars().all()


async def _add_user(api, **fields):
    async with api.factory() as session:
        user = User(**fields)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _add_course(api, user_id, name="Kept Course"):
    async with api.factory() as session:
        course = Course(user_id=user_id, name=name, metadata_={})
        session.add(course)
        await session.commit()
        await session.refresh(course)
        return course


def _register(api, *, email=OWNER_EMAIL, password=OWNER_PASSWORD, name="Owner"):
    return api.client.post(
        "/api/auth/register", json={"email": email, "password": password, "name": name}
    )


def _login(api, *, email=OWNER_EMAIL, password=OWNER_PASSWORD):
    return api.client.post("/api/auth/login", json={"email": email, "password": password})


# ── B1: the router exists either way ──


@pytest.mark.asyncio
async def test_status_is_served_even_with_auth_disabled(api):
    """A 404 here used to be the only hint that auth existed at all."""
    response = await api.client.get("/api/auth/status")

    assert response.status_code == 200
    assert response.json() == {
        "auth_enabled": False,
        "has_accounts": False,
        "needs_bootstrap": False,
        "guest_enabled": False,
        "registration_mode": "invite_only",
    }


@pytest.mark.asyncio
async def test_token_endpoints_answer_503_when_auth_is_disabled(api):
    login = await _login(api)
    register = await _register(api)
    refresh = await api.client.post("/api/auth/refresh", json={"refresh_token": "anything"})

    assert [r.status_code for r in (login, register, refresh)] == [503, 503, 503]
    assert "AUTH_ENABLED=true" in login.json()["detail"]


# ── B2: what the login page is told ──


@pytest.mark.asyncio
async def test_fresh_database_reports_no_owner_yet(api, auth_on):
    response = await api.client.get("/api/auth/status")

    assert response.json() == {
        "auth_enabled": True,
        "has_accounts": False,
        "needs_bootstrap": False,
        "guest_enabled": False,
        "registration_mode": "invite_only",
    }


# ── B4: the three landing spots ──


@pytest.mark.asyncio
async def test_register_creates_the_first_account_on_an_empty_database(api, auth_on):
    response = await _register(api)

    assert response.status_code == 201
    assert response.json()["email"] == OWNER_EMAIL
    users = await _users(api)
    assert len(users) == 1
    assert users[0].hashed_password and users[0].hashed_password != OWNER_PASSWORD
    assert (await api.client.get("/api/auth/status")).json() == {
        "auth_enabled": True,
        "has_accounts": True,
        "needs_bootstrap": False,
        "guest_enabled": False,
        "registration_mode": "invite_only",
    }


@pytest.mark.asyncio
async def test_register_adopts_the_existing_passwordless_user(api, auth_on):
    """The pre-auth install owns a `Local User` row; its courses must survive."""
    legacy = await _add_user(api, name="Local User")
    course = await _add_course(api, legacy.id)

    assert (await api.client.get("/api/auth/status")).json()["needs_bootstrap"] is True

    response = await _register(api, name="Rudius")

    assert response.status_code == 201
    users = await _users(api)
    assert len(users) == 1, "adoption must not leave a second user behind"
    adopted = users[0]
    assert adopted.id == legacy.id, "the row keeps its id, so nothing is orphaned"
    assert adopted.email == OWNER_EMAIL
    assert adopted.name == "Rudius"
    assert adopted.hashed_password and adopted.hashed_password != OWNER_PASSWORD

    status = (await api.client.get("/api/auth/status")).json()
    assert status["has_accounts"] is True
    assert status["needs_bootstrap"] is False, "advertising a second claim would hand out a second credential"


@pytest.mark.asyncio
async def test_the_token_from_an_adopted_account_opens_the_existing_course(api, auth_on):
    legacy = await _add_user(api, name="Local User")
    course = await _add_course(api, legacy.id)
    await _register(api)

    login = await _login(api)
    assert login.status_code == 200

    courses = await api.client.get(
        "/api/courses/", headers={"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    assert courses.status_code == 200
    assert [entry["id"] for entry in courses.json()] == [str(course.id)]


@pytest.mark.asyncio
async def test_registration_closes_after_the_first_account(api, auth_on):
    assert (await _register(api)).status_code == 201

    # 默认注册模式为 invite_only：缺少邀请码返回 422
    no_code = await _register(api, email="someone-else@example.com")
    assert no_code.status_code == 422
    assert len(await _users(api)) == 1

    # 管理员切至 closed 后返回 403 + registration_closed
    token = (await _login(api)).json()["access_token"]
    upd = await api.client.put(
        "/api/admin/registration-settings",
        json={"registration_mode": "closed"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert upd.status_code == 200
    second = await _register(api, email="someone-else@example.com")
    assert second.status_code == 403
    assert second.json()["code"] == "registration_closed"
    assert len(await _users(api)) == 1


# ── B3: refuse to guess, and refuse to double-claim ──


@pytest.mark.asyncio
async def test_two_passwordless_users_are_refused_with_a_repair_hint(api, auth_on):
    await _add_user(api, name="Local User")
    await _add_user(api, name="Owner")

    response = await _register(api)

    assert response.status_code == 500
    assert "SELECT id, name, created_at FROM users" in response.json()["detail"]
    users = await _users(api)
    assert len(users) == 2
    assert all(user.hashed_password is None for user in users), "the guess must not be written either"


@pytest.mark.asyncio
async def test_email_held_by_another_passwordless_row_is_a_conflict(api, auth_on):
    await _add_user(api, name="Candidate")
    await _add_user(api, name="Squatter", email=OWNER_EMAIL)

    response = await _register(api)

    assert response.status_code == 409
    assert [user.hashed_password for user in await _users(api)] == [None, None]


# ── B5: one spelling per address ──


@pytest.mark.asyncio
async def test_email_is_stored_and_matched_in_lower_case(api, auth_on):
    assert (await _register(api, email="  Owner@Example.COM  ")).status_code == 201
    assert [user.email for user in await _users(api)] == [OWNER_EMAIL]

    for attempt in (OWNER_EMAIL, " OWNER@Example.com "):
        response = await _login(api, email=attempt)
        assert response.status_code == 200, attempt


@pytest.mark.asyncio
async def test_a_short_password_and_a_malformed_email_are_rejected(api, auth_on):
    short = await _register(api, password="short")
    malformed = await _register(api, email="not-an-email")

    assert short.status_code == 422
    assert malformed.status_code == 422
    assert await _users(api) == []


@pytest.mark.asyncio
async def test_a_wrong_password_is_a_401_not_a_validation_error(api, auth_on):
    await _register(api)

    response = await _login(api, password="x")

    assert response.status_code == 401
    assert "Invalid credentials" in response.json()["detail"]


# ── /auth/me: what the settings page shows ──


@pytest.mark.asyncio
async def test_me_returns_the_account_behind_the_token(api, auth_on):
    await _register(api)
    token = (await _login(api)).json()["access_token"]

    response = await api.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["email"] == OWNER_EMAIL
    assert response.json()["name"] == "Owner"


@pytest.mark.asyncio
async def test_me_needs_a_token_when_auth_is_on(api, auth_on):
    response = await api.client.get("/api/auth/me")

    assert response.status_code == 401
