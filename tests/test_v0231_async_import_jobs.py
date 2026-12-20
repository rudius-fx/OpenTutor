"""v0.23.1 题库异步导入解析任务、小块并发重试与抗断网轮询后端测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import uuid

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from libs.exceptions import LLMUnavailableError
from main import app
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.practice import import_jobs, importer
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-async-import-jobs-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "import_owner@example.com"
OTHER_EMAIL = "import_other@example.com"
PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'async_import_jobs.db'}",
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
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory)
    finally:
        await import_jobs.cancel_all_import_jobs()
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _register_and_login(client: AsyncClient, email: str, name: str) -> tuple[uuid.UUID, dict[str, str]]:
    reg = await client.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "name": name},
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/auth/login",
        json={"email": email, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    return uuid.UUID(me.json()["id"]), headers


def test_split_text_for_llm_chunks_handles_single_newline_and_oversized_lines():
    # 紧凑文本（仅单换行、无双空行）也必须严格按 max_chars 切分
    compact = "\n".join([f"{i}. 这是第 {i} 道紧凑题目的题干内容" for i in range(1, 30)])
    chunks = importer._split_text_for_llm_chunks(compact, max_chars=120)
    assert len(chunks) > 2
    assert all(len(c) <= 120 for c in chunks)

    # 单行超长文本也必须硬切不超限
    huge_line = "A" * 250
    hard_chunks = importer._split_text_for_llm_chunks(huge_line, max_chars=100)
    assert [len(c) for c in hard_chunks] == [100, 100, 50]

    # 按题号边界切分：绝不把同一道题的题干和 A/B/C/D 选项拆进两个不同的 chunk
    q68 = "68. 前一道单选题题干内容比较长用于逼近分块上限。\nA. 选项一\nB. 选项二\nC. 选项三\nD. 选项四\n【答案】B"
    q69 = (
        "69. MAC 地址是一个（　）字节的二进制串，以太网 MAC 地址由 IEEE 负责分配。\n"
        "A. 6，3，3\nB. 6，4，2\nC. 6，2，4\nD. 5，3，2\n【答案】A"
    )
    q70 = "70. 下一道单选题。\nA. 甲\nB. 乙\nC. 丙\nD. 丁\n【答案】C"
    merged = "\n".join([q68, q69, q70])
    q_chunks = importer._split_text_for_llm_chunks(merged, max_chars=120)
    assert len(q_chunks) == 3
    assert "69. MAC 地址" in q_chunks[1] and "A. 6，3，3" in q_chunks[1] and "【答案】A" in q_chunks[1]

    # 支持 PTA 风格题号（如 R2-8、R2-9），避免把题干和同行选项切开
    pta_8 = "R2-8　前一道数据库题干用于逼近分块上限。\nA. 选项1 B. 选项2 C. 选项3 D. 选项4\n【答案】A"
    pta_9 = (
        "R2-9　关于子查询说法不正确的是：[作者 冰冰]\n"
        "A. 子查询可以嵌套很多层 B. 子查询是嵌套在另一个查询语句中的查询 C. 子查询的执行总是先于外部查询 D. 子查询可以向外部查询提供检索的条件值\n"
        "【答案】C"
    )
    pta_chunks = importer._split_text_for_llm_chunks(f"{pta_8}\n{pta_9}", max_chars=160)
    assert len(pta_chunks) == 2
    assert "R2-9" in pta_chunks[1] and "A. 子查询可以嵌套很多层" in pta_chunks[1] and "【答案】C" in pta_chunks[1]


@pytest.mark.asyncio
async def test_llm_chunk_retry_partial_fallback_and_order_preservation(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_CHARS", 60)
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_ATTEMPTS", 2)

    attempts_by_chunk: dict[str, int] = {}

    class _FlakyChunkClient:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_message: str, **_kwargs) -> tuple[str, dict]:
            if "CHUNK_ONE" in user_message:
                attempts_by_chunk["c1"] = attempts_by_chunk.get("c1", 0) + 1
                if attempts_by_chunk["c1"] == 1:
                    raise asyncio.TimeoutError("transient timeout")
                return json.dumps(
                    [{"question": "题1(CHUNK_ONE)", "question_type": "tf", "correct_answer": "True"}]
                ), {}
            if "CHUNK_TWO" in user_message:
                attempts_by_chunk["c2"] = attempts_by_chunk.get("c2", 0) + 1
                raise asyncio.TimeoutError("permanent timeout")
            return json.dumps(
                [{"question": "题3(CHUNK_THREE)", "question_type": "tf", "correct_answer": "False"}]
            ), {}

    monkeypatch.setattr(importer, "get_llm_client", lambda: _FlakyChunkClient())

    raw_text = (
        "1. CHUNK_ONE 第一块测试内容用于触发重试并成功解析\n答案：对\n\n"
        "2. CHUNK_TWO 第二块测试内容用于触发全部重试失败并局部降级规则解析\n答案：错\n\n"
        "3. CHUNK_THREE 第三块测试内容用于验证顺序保持在最后\n答案：错"
    )
    warnings: list[str] = []
    progress_events: list[tuple[int, int, int, int]] = []

    async def _on_progress(done: int, total: int, parsed: int, failed: int) -> None:
        progress_events.append((done, total, parsed, failed))

    items = await importer._parse_text_with_llm_fallback(
        raw_text,
        warnings=warnings,
        on_progress=_on_progress,
    )
    # 第 1 块重试 2 次成功，第 2 块耗尽重试局部降级，第 3 块成功且顺序保持
    assert attempts_by_chunk["c1"] == 2
    assert attempts_by_chunk["c2"] == 2
    assert len(items) == 3
    assert "CHUNK_ONE" in items[0]["question"]
    assert "CHUNK_TWO" in items[1]["question"]
    assert "CHUNK_THREE" in items[2]["question"]
    assert "llm_chunk_fallback:2" in warnings
    assert progress_events[-1][0] == progress_events[-1][1] == 3
    assert progress_events[-1][3] == 1


@pytest.mark.asyncio
async def test_llm_all_chunks_failed_raises_unavailable_instead_of_faking_llm(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_ATTEMPTS", 2)

    class _AlwaysFailClient:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_message: str, **_kwargs) -> tuple[str, dict]:
            raise asyncio.TimeoutError("always timeout")

    monkeypatch.setattr(importer, "get_llm_client", lambda: _AlwaysFailClient())

    with pytest.raises(LLMUnavailableError):
        await importer._parse_text_with_llm_fallback("1. 单块测试题\n答案：True")


@pytest.mark.asyncio
async def test_async_import_job_lifecycle_and_confirm_reuse(api, monkeypatch):
    user_id, headers = await _register_and_login(api.client, OWNER_EMAIL, "Owner")
    async with api.factory() as db:
        other_user = User(name="Other", email=OTHER_EMAIL)
        db.add(other_user)
        await db.commit()
        other_id = other_user.id
    other_headers = {"Authorization": f"Bearer {token_service.create_access_token(str(other_id))}"}
    assert user_id != other_id

    async with api.factory() as db:
        course = Course(user_id=user_id, name="操作系统")
        db.add(course)
        await db.commit()
        course_id = course.id

    class _GoodClient:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_message: str, **_kwargs) -> tuple[str, dict]:
            return json.dumps(
                [
                    {
                        "question": "进程和线程的本质区别是什么？",
                        "question_type": "short_answer",
                        "correct_answer": "进程是资源分配的基本单位，线程是调度的基本单位。",
                        "explanation": "进程拥有独立地址空间，同进程线程共享地址空间。",
                        "knowledge_points": ["进程与线程"],
                        "difficulty_layer": 2,
                    }
                ],
                ensure_ascii=False,
            ), {}

    monkeypatch.setattr(importer, "get_llm_client", lambda: _GoodClient())

    start_resp = await api.client.post(
        "/api/quiz/import-jobs",
        headers=headers,
        json={
            "course_id": str(course_id),
            "raw_text": "1. 进程和线程的本质区别是什么？",
            "use_llm_parser": True,
            "source_priority": "past_exam",
            "source_label": "2024期末真题",
        },
    )
    assert start_resp.status_code == 200, start_resp.text
    job_id = start_resp.json()["job_id"]
    assert start_resp.json()["status"] in {"queued", "running", "completed"}

    # 等待后台任务完成
    await import_jobs.wait_for_import_job(uuid.UUID(job_id), timeout=10.0)

    poll_resp = await api.client.get(f"/api/quiz/import-jobs/{job_id}", headers=headers)
    assert poll_resp.status_code == 200, poll_resp.text
    poll_data = poll_resp.json()
    assert poll_data["status"] == "completed"
    assert poll_data["parser_used"] == "llm"
    assert poll_data["total_chunks"] == 1
    assert poll_data["completed_chunks"] == 1
    assert poll_data["result"] is not None
    assert len(poll_data["result"]["preview_items"]) == 1

    # 其他用户越权访问必须返回 404
    forbidden = await api.client.get(f"/api/quiz/import-jobs/{job_id}", headers=other_headers)
    assert forbidden.status_code == 404

    # 确认导入直接复用 preview_items（use_llm_parser=False）
    confirm_resp = await api.client.post(
        "/api/quiz/import",
        headers=headers,
        json={
            "course_id": str(course_id),
            "items": poll_data["result"]["preview_items"],
            "dry_run": False,
            "use_llm_parser": False,
            "source_priority": "past_exam",
            "source_label": "2024期末真题",
        },
    )
    assert confirm_resp.status_code == 200, confirm_resp.text
    assert confirm_resp.json()["created_count"] == 1


@pytest.mark.asyncio
async def test_async_import_job_cancel_and_orphan_detection(api, monkeypatch):
    user_id, headers = await _register_and_login(api.client, OWNER_EMAIL, "Owner")
    async with api.factory() as db:
        course = Course(user_id=user_id, name="计算机网络")
        db.add(course)
        await db.commit()
        course_id = course.id

    gate = asyncio.Event()

    class _SlowClient:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_message: str, **_kwargs) -> tuple[str, dict]:
            await gate.wait()
            return "[]", {}

    monkeypatch.setattr(importer, "get_llm_client", lambda: _SlowClient())

    start_resp = await api.client.post(
        "/api/quiz/import-jobs",
        headers=headers,
        json={"course_id": str(course_id), "raw_text": "1. 慢速测试题\n答案：A", "use_llm_parser": True},
    )
    assert start_resp.status_code == 200
    job_id = uuid.UUID(start_resp.json()["job_id"])

    cancel_resp = await api.client.post(f"/api/quiz/import-jobs/{job_id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200
    gate.set()
    await import_jobs.wait_for_import_job(job_id, timeout=10.0)

    final_resp = await api.client.get(f"/api/quiz/import-jobs/{job_id}", headers=headers)
    assert final_resp.status_code == 200
    assert final_resp.json()["status"] == "cancelled"

    # 模拟服务重启后遗留的孤儿任务（不在 _ACTIVE_TASKS 且 updated_at 超过 30 秒）
    orphan_id = uuid.uuid4()
    old_time = datetime.now(timezone.utc) - timedelta(seconds=60)
    async with api.factory() as db:
        db.add(
            GeneratedAsset(
                id=orphan_id,
                user_id=user_id,
                course_id=None,  # 同时验证已删课程 SET NULL 容错
                asset_type=import_jobs.IMPORT_JOB_ASSET_TYPE,
                title="orphan",
                content={"status": "running", "total_chunks": 4, "completed_chunks": 1},
                created_at=old_time,
                updated_at=old_time,
            )
        )
        await db.commit()

    orphan_resp = await api.client.get(f"/api/quiz/import-jobs/{orphan_id}", headers=headers)
    assert orphan_resp.status_code == 200
    odata = orphan_resp.json()
    assert odata["status"] == "failed"
    assert odata["course_id"] is None
    assert "restarted" in (odata["error"] or "").lower() or "restart" in (odata["error"] or "").lower()


def test_single_answer_select_all_reclassified_to_mc():
    from services.practice.annotation import validate_question_payload

    # 1. AI 出题校验链路：5 选项多选题仅 1 个正确选项 → 自动归类为 mc 且不报错
    validated = validate_question_payload(
        {
            "question_type": "select_all",
            "question": "以下哪项属于操作系统内核态职责？",
            "options": {"A": "进程调度", "B": "网页排版", "C": "视频剪辑", "D": "表格配色", "E": "字体渲染"},
            "correct_answer": "A",
            "explanation": "进程调度由操作系统内核负责，其余均为用户态应用功能。",
        },
        title="操作系统",
    )
    assert validated.errors == []
    assert validated.question["question_type"] == "mc"
    assert validated.question["correct_answer"] == "A"

    # 2. 原题导入链路：单选项答案的多选题 → 自动归类为 mc
    norm, failure = importer._normalize_single_item(
        {
            "question_type": "select_all",
            "question": "HTTP 默认端口是？",
            "options": {"A": "80", "B": "443", "C": "22", "D": "53"},
            "correct_answer": "A",
        },
        index=1,
        default_node_id=None,
    )
    assert failure is None
    assert norm is not None
    assert norm.question_type == "mc"
    assert norm.correct_answer == "A"

    # 3. 多选仍有 >=2 个正确选项时保持 select_all
    norm_multi, failure_multi = importer._normalize_single_item(
        {
            "question_type": "select_all",
            "question": "以下哪些属于传输层协议？",
            "options": {"A": "TCP", "B": "UDP", "C": "IP", "D": "HTTP"},
            "correct_answer": "A,B",
        },
        index=2,
        default_node_id=None,
    )
    assert failure_multi is None
    assert norm_multi is not None
    assert norm_multi.question_type == "select_all"
    assert norm_multi.correct_answer == "A,B"

    # 4. 无选项但带填空括号的题被 LLM 误标为 mc → 自动降级为 fill_blank 而不报缺选项错误
    norm_blank, failure_blank = importer._normalize_single_item(
        {
            "question_type": "mc",
            "question": "MAC 地址是一个（　）字节的二进制串，前（　）个字节代表厂商代码。",
            "options": None,
            "correct_answer": "6；3",
        },
        index=69,
        default_node_id=None,
    )
    assert failure_blank is None
    assert norm_blank is not None
    assert norm_blank.question_type == "fill_blank"
    assert norm_blank.correct_answer == "6；3"

