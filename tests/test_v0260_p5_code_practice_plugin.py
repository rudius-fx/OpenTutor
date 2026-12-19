"""v0.26.0 P5 本地代码练习插件、题号协议与执行结果回填回归测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path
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
from models.practice import PracticeProblem, PracticeResult
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.auth.guest import set_guest_access_enabled
from services.auth.jwt import create_access_token
from services.practice.problem_codes import compute_problem_content_hash
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-p5-code-practice-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "p5_owner@example.com"
OWNER_PASSWORD = "correct horse battery"  # pragma: allowlist secret
OTHER_EMAIL = "p5_other@example.com"
OTHER_PASSWORD = "other horse battery"  # pragma: allowlist secret


def _load_otp_module():
    """直接按路径加载 tools/otp_cli/otp.py，验证零外部依赖。"""
    cli_path = Path(__file__).resolve().parents[1] / "tools" / "otp_cli" / "otp.py"
    spec = importlib.util.spec_from_file_location("otp_cli_under_test", cli_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["otp_cli_under_test"] = module
    spec.loader.exec_module(module)
    return module


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'p5_code_practice.db'}",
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
            yield SimpleNamespace(client=client, factory=factory)
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _register_and_seed(api_ctx):
    """注册主账号与另一账号，创建课程、编程题与单选题，并开启访客。"""
    resp = await api_ctx.client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD, "name": "Owner"},
    )
    assert resp.status_code == 201, resp.text
    owner_id = uuid.UUID(resp.json()["id"])
    login_owner = await api_ctx.client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
    )
    assert login_owner.status_code == 200, login_owner.text
    owner_headers = {"Authorization": f"Bearer {login_owner.json()['access_token']}"}

    async with api_ctx.factory() as db:
        other_user = User(email=OTHER_EMAIL, name="Other", is_active=True)
        db.add(other_user)
        await db.flush()
        other_headers = {"Authorization": f"Bearer {create_access_token(str(other_user.id))}"}

        await set_guest_access_enabled(db, True)
        course = Course(
            user_id=owner_id,
            name="Python Algorithms",
        )
        db.add(course)
        await db.flush()

        coding_problem = PracticeProblem(
            course_id=course.id,
            question_type="coding",
            question="Write a Python function `two_sum(nums, target)` returning indices.",
            correct_answer="def two_sum(nums, target): ...",
            explanation="Use a hash map for O(n) lookup.",
            order_index=1,
            source="generated",
            source_version=2,
            problem_metadata={"language": "python"},
        )
        mc_problem = PracticeProblem(
            course_id=course.id,
            question_type="mc",
            question="Which complexity is faster?",
            options={"A": "O(1)", "B": "O(n)"},
            correct_answer="A",
            explanation="Constant time is faster.",
            order_index=2,
            source="generated",
        )
        db.add_all([coding_problem, mc_problem])
        await db.commit()
        await db.refresh(coding_problem)
        await db.refresh(mc_problem)

    guest_resp = await api_ctx.client.post("/api/auth/guest")
    assert guest_resp.status_code == 200, guest_resp.text
    guest_headers = {"Authorization": f"Bearer {guest_resp.json()['access_token']}"}

    return SimpleNamespace(
        owner_headers=owner_headers,
        other_headers=other_headers,
        guest_headers=guest_headers,
        course_id=course.id,
        coding_problem=coding_problem,
        mc_problem=mc_problem,
    )


async def _issue_device_token(client: AsyncClient, owner_headers: dict[str, str]) -> str:
    pair = await client.post("/api/auth/device-pairing", headers=owner_headers)
    assert pair.status_code == 201, pair.text
    pairing_code = pair.json()["code"]

    exchanged = await client.post(
        "/api/auth/device-pairing/exchange",
        json={"code": pairing_code, "device_name": "test-cli"},
    )
    assert exchanged.status_code == 201, exchanged.text
    token = exchanged.json()["token"]
    assert token.startswith("ot_dev_")
    return token


@pytest.mark.asyncio
async def test_problem_code_creation_idempotency_and_access_control(api):
    env = await _register_and_seed(api)

    # 1. 懒生成 CD-XXXXXX
    r1 = await api.client.post(
        f"/api/quiz/problems/{env.coding_problem.id}/code",
        headers=env.owner_headers,
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["code"].startswith("CD-") and len(d1["code"]) == 9
    assert d1["problem_id"] == str(env.coding_problem.id)

    # 2. 幂等复用同一题号
    r2 = await api.client.post(
        f"/api/quiz/problems/{env.coding_problem.id}/code",
        headers=env.owner_headers,
    )
    assert r2.status_code == 200
    assert r2.json() == d1

    # 3. 非 coding 题返回 422
    r_mc = await api.client.post(
        f"/api/quiz/problems/{env.mc_problem.id}/code",
        headers=env.owner_headers,
    )
    assert r_mc.status_code == 422

    # 4. 其他用户返回 404
    r_other = await api.client.post(
        f"/api/quiz/problems/{env.coding_problem.id}/code",
        headers=env.other_headers,
    )
    assert r_other.status_code == 404

    # 5. 访客返回 403
    r_guest = await api.client.post(
        f"/api/quiz/problems/{env.coding_problem.id}/code",
        headers=env.guest_headers,
    )
    assert r_guest.status_code == 403


@pytest.mark.asyncio
async def test_resolve_problem_whitelist_and_device_token_flow(api):
    env = await _register_and_seed(api)

    code_resp = await api.client.post(
        f"/api/quiz/problems/{env.coding_problem.id}/code",
        headers=env.owner_headers,
    )
    assert code_resp.status_code == 200
    code = code_resp.json()["code"]

    device_token = await _issue_device_token(api.client, env.owner_headers)
    dev_headers = {"Authorization": f"Bearer {device_token}"}

    # 1. 使用 ot_dev_ 令牌拉题（大小写 + 空白容错，且不与 /{course_id} 路由冲突）
    res = await api.client.get(
        "/api/quiz/resolve",
        params={"code": f"  {code.lower()}  "},
        headers=dev_headers,
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["problem_id"] == str(env.coding_problem.id)
    assert payload["code"] == code
    assert payload["course_id"] == str(env.course_id)
    assert payload["question_type"] == "coding"
    assert payload["language"] == "python"
    assert payload["source_version"] == 2
    assert payload["content_hash"] == compute_problem_content_hash(env.coding_problem)
    # 严格白名单：严禁泄题
    assert "correct_answer" not in payload
    assert "explanation" not in payload

    # 2. 不存在的题号返回 404
    res_missing = await api.client.get(
        "/api/quiz/resolve",
        params={"code": "CD-000000"},
        headers=dev_headers,
    )
    assert res_missing.status_code == 404

    # 3. 访客禁止 resolve
    res_guest = await api.client.get(
        "/api/quiz/resolve",
        params={"code": code},
        headers=env.guest_headers,
    )
    assert res_guest.status_code == 403


@pytest.mark.asyncio
async def test_submit_coding_with_execution_evidence_and_version_drift(api, monkeypatch):
    env = await _register_and_seed(api)
    device_token = await _issue_device_token(api.client, env.owner_headers)
    dev_headers = {"Authorization": f"Bearer {device_token}"}

    # 确保带 execution_evidence 时不会调用 LLM 判分路径
    async def _fail_if_called(*args, **kwargs):
        raise AssertionError("grade_problem_answer should not be called when execution_evidence is supplied")

    monkeypatch.setattr("routers.quiz_submission.grade_problem_answer", _fail_if_called)

    # 1. 全通过 (3/3) -> is_correct=True, score=1.0, judge_mode="local_execution"
    ok_resp = await api.client.post(
        "/api/quiz/submit",
        headers=dev_headers,
        json={
            "problem_id": str(env.coding_problem.id),
            "user_answer": "def two_sum(nums, target):\n    return [0, 1]",
            "problem_version": 2,
            "content_hash": compute_problem_content_hash(env.coding_problem),
            "execution_evidence": {
                "source": "cli",
                "runner": "pytest",
                "passed": 3,
                "total": 3,
                "exit_code": 0,
                "duration_ms": 120,
                "stdout": "3 passed in 0.12s",
            },
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    ok_data = ok_resp.json()
    assert ok_data["is_correct"] is True
    assert ok_data["result_score"] == 1.0
    assert ok_data["quality_score"] == 1.0
    assert ok_data["judge_mode"] == "local_execution"
    assert "problem_version_drifted" not in (ok_data.get("warnings") or [])

    # 2. 部分通过 (2/3) + content_hash 漂移 -> is_correct=False, score=0.6667, warning 提示
    part_resp = await api.client.post(
        "/api/quiz/submit",
        headers=dev_headers,
        json={
            "problem_id": str(env.coding_problem.id),
            "user_answer": "def two_sum(nums, target):\n    return []",
            "problem_version": 1,
            "content_hash": "deadbeef1234",
            "execution_evidence": {
                "source": "web_paste",
                "runner": "manual",
                "passed": 2,
                "total": 3,
                "exit_code": 1,
                "stdout": "2 passed, 1 failed",
            },
        },
    )
    assert part_resp.status_code == 200, part_resp.text
    part_data = part_resp.json()
    assert part_data["is_correct"] is False
    assert part_data["result_score"] == pytest.approx(0.6667, abs=1e-4)
    assert part_data["quality_score"] == pytest.approx(0.6667, abs=1e-4)
    assert part_data["judge_mode"] == "local_execution"
    assert "problem_version_drifted" in (part_data.get("warnings") or [])

    # 3. 验证数据库持久化 4 维评分字段
    async with api.factory() as db:
        rows = (
            await db.execute(
                select(PracticeResult)
                .where(PracticeResult.problem_id == env.coding_problem.id)
                .order_by(PracticeResult.answered_at.asc())
            )
        ).scalars().all()
        assert len(rows) == 2
        assert rows[0].judge_mode == "local_execution"
        assert rows[0].result_score == 1.0
        assert rows[0].quality_score == 1.0
        assert rows[0].judge_points[0]["id"] == "local_tests"
        assert rows[0].judge_points[0]["hit"] is True
        assert rows[1].result_score == pytest.approx(0.6667, abs=1e-4)
        assert rows[1].judge_points[0]["hit"] is False

    # 4. 非法 evidence (passed > total) -> 422
    bad_resp = await api.client.post(
        "/api/quiz/submit",
        headers=dev_headers,
        json={
            "problem_id": str(env.coding_problem.id),
            "user_answer": "code",
            "execution_evidence": {
                "source": "cli",
                "runner": "pytest",
                "passed": 5,
                "total": 3,
            },
        },
    )
    assert bad_resp.status_code == 422


def test_otp_cli_helpers_validation_scaffold_and_pytest_parser(tmp_path):
    otp = _load_otp_module()

    # 1. 题号严格校验，防路径穿越
    assert otp.validate_code("cd-ab1234") == "CD-AB1234"
    for bad in ("../etc/passwd", "AB", "CD-12345/x", "CD-12345\\x", "CD 12345", ""):
        with pytest.raises(ValueError):
            otp.validate_code(bad)

    # 2. 脚手架生成 + 重复拉取不覆盖已有代码
    problem = {
        "problem_id": str(uuid.uuid4()),
        "code": "CD-AB1234",
        "course_id": str(uuid.uuid4()),
        "question_type": "coding",
        "question": "Implement fib(n).",
        "language": "python",
        "problem_version": 1,
        "content_hash": "0123456789abcdef",
    }
    target_dir = otp.scaffold_problem_workspace(problem, tmp_path)
    assert target_dir == tmp_path / "otp_CD-AB1234"
    assert (target_dir / "PROBLEM.md").exists()
    assert (target_dir / "README.md").exists()
    assert (target_dir / "solution.py").exists()
    meta = json.loads((target_dir / ".otp.json").read_text(encoding="utf-8"))
    assert meta["code"] == "CD-AB1234"
    assert meta["solution_file"] == "solution.py"

    (target_dir / "solution.py").write_text("def fib(n):\n    return n\n", encoding="utf-8")
    otp.scaffold_problem_workspace(problem, tmp_path)
    assert "return n" in (target_dir / "solution.py").read_text(encoding="utf-8")

    # 3. pytest 输出解析与退出码兜底
    assert otp.parse_pytest_summary("==== 3 passed, 1 failed in 0.12s ====", 1) == (3, 4)
    assert otp.parse_pytest_summary("5 passed in 0.05s", 0) == (5, 5)
    assert otp.parse_pytest_summary("custom runner ok", 0) == (1, 1)
    assert otp.parse_pytest_summary("custom runner fail", 2) == (0, 1)
