"""v0.40.0：导入全链路可调高并发架构、429 突发合并熔断、Span 波次止损与保序并发去重测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import config as app_config
from libs.exceptions import LLMUnavailableError, ValidationError
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.user import User
from services.import_center import chapter_alignment, pipeline, qa_matcher
from services.llm import circuit_breaker as cb_mod
from services.practice import importer
from services.practice import question_similarity as qs
from services.sqlite_migrations import upgrade_sqlite


BASE_OPTIONS = {"A": "throw", "B": "throws", "C": "try", "D": "catch"}


async def _make_db_factory(tmp_path, name: str = "v0400.db"):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / name}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


# ── 1. 配置解析与钳位 ──


def test_resolve_import_llm_concurrency_clamping(monkeypatch):
    monkeypatch.setattr(app_config.settings, "import_llm_concurrency", 8)
    monkeypatch.setattr(app_config.settings, "import_llm_max_concurrency", 128)

    assert app_config.resolve_import_llm_max_concurrency() == 128
    assert app_config.resolve_import_llm_concurrency() == 8
    assert app_config.resolve_import_llm_concurrency(32) == 32
    assert app_config.resolve_import_llm_concurrency(0) == 1
    assert app_config.resolve_import_llm_concurrency(-5) == 1
    assert app_config.resolve_import_llm_concurrency(500) == 128

    monkeypatch.setattr(app_config.settings, "import_llm_max_concurrency", 99999)
    assert app_config.resolve_import_llm_max_concurrency() == 4096
    assert app_config.resolve_import_llm_concurrency(5000) == 4096

    monkeypatch.setattr(app_config.settings, "import_llm_concurrency", 64)
    monkeypatch.setattr(app_config.settings, "import_llm_max_concurrency", 16)
    assert app_config.resolve_import_llm_concurrency() == 16


# ── 2. CircuitBreakerMixin：429 突发合并与非限流原语义 ──


class _DummyBreaker(cb_mod.CircuitBreakerMixin):
    provider_name = "deepseek"

    def __init__(self) -> None:
        super().__init__()


def test_circuit_breaker_rate_limit_burst_coalescing_and_reset(monkeypatch):
    fake_mono = [100.0]
    fake_wall = [1000.0]
    monkeypatch.setattr(cb_mod.time, "monotonic", lambda: fake_mono[0])
    monkeypatch.setattr(cb_mod.time, "time", lambda: fake_wall[0])

    b = _DummyBreaker()

    # 窗口 1（t=100.0 ~ 101.0）：同 2s 突发窗口内连续 5 次 429 仅计 1 次，且不触发全局冷却
    for dt in (0.0, 0.2, 0.5, 0.9, 1.5):
        fake_mono[0] = 100.0 + dt
        b.mark_unhealthy("429 Too Many Requests", status_code=429)
    assert b._consecutive_failures == 1
    assert b._healthy is True
    assert b._circuit_open is False
    assert b.is_healthy is True

    # 窗口 2（t=103.0，超过 2s）：再计 1 次，仍 < 3，保持 _healthy = True
    fake_mono[0] = 103.0
    b.mark_unhealthy("429 Too Many Requests", status_code=429)
    assert b._consecutive_failures == 2
    assert b._healthy is True
    assert b._circuit_open is False

    # 窗口 3（t=106.0）：达到阈值 3，打开熔断器并置 _healthy = False
    fake_mono[0] = 106.0
    b.mark_unhealthy("429 Too Many Requests", status_code=429)
    assert b._consecutive_failures == 3
    assert b._circuit_open is True
    assert b._healthy is False
    assert b.is_healthy is False

    # 超过 120s 自动重置：必须清空 _last_transient_failure_mono
    fake_wall[0] += cb_mod.CIRCUIT_RESET_TIMEOUT + 1
    assert b.is_healthy is True
    assert b._last_transient_failure_mono is None
    assert b._consecutive_failures == 0

    # mark_healthy 亦清空突发窗口时间戳
    fake_mono[0] = 200.0
    b.mark_unhealthy("429 Too Many Requests", status_code=429)
    assert b._last_transient_failure_mono == 200.0
    b.mark_healthy()
    assert b._last_transient_failure_mono is None


def test_circuit_breaker_preserves_timeout_and_hard_errors(monkeypatch):
    fake_mono = [500.0]
    monkeypatch.setattr(cb_mod.time, "monotonic", lambda: fake_mono[0])

    # timeout 绝不走突发合并，连续 3 次立即熔断
    b_to = _DummyBreaker()
    b_to.mark_unhealthy("Request timed out")
    assert b_to._healthy is False
    b_to.mark_unhealthy("Request timed out")
    b_to.mark_unhealthy("Request timed out")
    assert b_to._circuit_open is True

    # 402 / 401 绝不走突发合并：首错即置 _healthy=False，同 1ms 内 3 次立即熔断
    b_quota = _DummyBreaker()
    b_quota.mark_unhealthy("402 Insufficient Balance", status_code=402)
    assert b_quota._healthy is False
    assert b_quota.last_error_category == "quota_exhausted"
    b_quota.mark_unhealthy("402 Insufficient Balance", status_code=402)
    b_quota.mark_unhealthy("402 Insufficient Balance", status_code=402)
    assert b_quota._circuit_open is True

    b_auth = _DummyBreaker()
    b_auth.mark_unhealthy("401 Unauthorized", status_code=401)
    assert b_auth._healthy is False
    assert b_auth.last_error_category == "auth"
    b_auth.mark_unhealthy("401 Unauthorized", status_code=401)
    b_auth.mark_unhealthy("401 Unauthorized", status_code=401)
    assert b_auth._circuit_open is True


# ── 3. Router 配置接口 & Resume 持久化 llm_concurrency ──


@pytest.mark.asyncio
async def test_import_center_config_and_resume_concurrency_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.settings, "import_llm_concurrency", 12)
    monkeypatch.setattr(app_config.settings, "import_llm_max_concurrency", 64)
    monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())

    engine, factory = await _make_db_factory(tmp_path, "router_v0400.db")
    try:
        async with factory() as db:
            user = User(name="u-conc", email="u-conc@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="net-conc")
            db.add(course)
            await db.flush()

            src_file = tmp_path / "sample.md"
            src_file.write_text("# 第一章\n1. 测试题？\nA. 1\nB. 2\n答案：A\n", encoding="utf-8")
            src_asset = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user.id,
                course_id=course.id,
                asset_type="uploaded_source",
                title="sample.md",
                content={
                    "filename": "sample.md",
                    "ext": ".md",
                    "disk_path": str(src_file),
                },
            )
            db.add(src_asset)
            await db.commit()
            user_id, course_id, source_id = user.id, course.id, src_asset.id

        # 拦截后台任务，仅验证 API 入参、钳位与持久化
        captured_runs: list[dict[str, Any]] = []

        async def _fake_run(job_id, *, options, **kwargs):
            captured_runs.append({"job_id": job_id, "options": dict(options), "kwargs": kwargs})

        monkeypatch.setattr(pipeline, "_run_unified_import_job", _fake_run)

        from fastapi import FastAPI
        from database import get_db
        from routers import import_center as ic_router
        from services.auth.dependency import get_current_user

        app = FastAPI()
        app.include_router(ic_router.router, prefix="/api/import-center")

        async def _override_db():
            async with factory() as s:
                yield s

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            cfg_res = await client.get("/api/import-center/config")
            assert cfg_res.status_code == 200
            assert cfg_res.json() == {
                "default_llm_concurrency": 12,
                "max_llm_concurrency": 64,
            }

            # 传入 200，应被服务端上限 64 钳位并持久化到 options
            create_res = await client.post(
                "/api/import-center/jobs",
                json={
                    "course_id": str(course_id),
                    "sources": [{"source_id": str(source_id), "role": "questions"}],
                    "llm_concurrency": 200,
                },
            )
            assert create_res.status_code == 201
            job_data = create_res.json()
            job_id = uuid.UUID(job_data["job_id"])
            assert job_data["options"]["llm_concurrency"] == 64

            await pipeline.wait_for_unified_import_job(job_id, timeout=5.0)
            assert captured_runs[-1]["options"]["llm_concurrency"] == 64

            # 模拟任务暂停，再用 llm_concurrency=4 续跑，验证显式回写 row.content["options"]
            async with factory() as db:
                row = (
                    await db.execute(select(GeneratedAsset).where(GeneratedAsset.id == job_id))
                ).scalar_one()
                row.content = {
                    **(row.content or {}),
                    "status": "paused",
                    "checkpoint": {"stage": "file_parsing", "file_index": 0, "span_index": 0},
                }
                await db.commit()

            resume_res = await client.post(
                f"/api/import-center/jobs/{job_id}/resume",
                json={"mode": "retry_llm", "llm_concurrency": 4},
            )
            assert resume_res.status_code == 200
            resumed_data = resume_res.json()
            assert resumed_data["options"]["llm_concurrency"] == 4

            await pipeline.wait_for_unified_import_job(job_id, timeout=5.0)
            assert captured_runs[-1]["options"]["llm_concurrency"] == 4

            # 二次读取 DB 确认 options.llm_concurrency 已持久化
            get_res = await client.get(f"/api/import-center/jobs/{job_id}")
            assert get_res.status_code == 200
            assert get_res.json()["options"]["llm_concurrency"] == 4
    finally:
        await engine.dispose()


# ── 4. pipeline.py Stage 2 Span 波次并发、concurrency=1 防死锁、earliest_failed_idx 止损与取消优先 ──


class _ConcurrentMockSplitLLM:
    provider_name = "deepseek"

    def __init__(self, handler):
        self.handler = handler
        self.active = 0
        self.peak = 0
        self.calls: list[str] = []

    async def chat(self, system_prompt: str, user_message: str, **_kwargs):
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.calls.append(user_message)
        try:
            return await self.handler(user_message)
        finally:
            self.active -= 1


@pytest.mark.asyncio
async def test_pipeline_wave_concurrency_peak_nested_cap_and_concurrency_1_no_deadlock(
    tmp_path, monkeypatch
):
    engine, factory = await _make_db_factory(tmp_path, "wave_conc.db")
    try:
        async with factory() as db:
            user = User(name="u-wave", email="u-wave@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="wave-course")
            db.add(course)
            await db.commit()
            user_id, course_id = user.id, course.id

        # 构造 4 个章节 span，且每个 span 长度超过 LLM_CHUNK_MAX_CHARS 会切成 2 个 chunk（验证共享信号量防嵌套放大）
        monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
        monkeypatch.setattr(importer, "LLM_CHUNK_MAX_CHARS", 120)
        monkeypatch.setattr(pipeline, "classify_headings_with_llm", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(pipeline, "clean_and_structure_chapters_with_llm", lambda *a, **kw: asyncio.sleep(0, result=[]))

        src_text = "\n\n".join(
            f"# 第{i}章 章节{i}\n"
            + "\n\n".join(f"{j}. 第{i}章题目{j}，这是一段足够长用于触发分块的文本内容。" for j in range(1, 5))
            for i in range(1, 5)
        )
        src_path = tmp_path / "multi_span.md"
        src_path.write_text(src_text, encoding="utf-8")

        async def _handler(msg: str):
            await asyncio.sleep(0.04)
            return json.dumps(
                [
                    {
                        "question_type": "short_answer",
                        "question": f"提取题 {msg[:24]}",
                        "correct_answer": "参考答案",
                    }
                ],
                ensure_ascii=False,
            ), {}

        # (A) concurrency=3：峰值并发应 > 1 且严格 <= 3（验证共享 job_llm_sem 无嵌套放大）
        llm3 = _ConcurrentMockSplitLLM(_handler)
        monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: llm3)

        async with factory() as db:
            src_asset = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user_id,
                course_id=course_id,
                asset_type="uploaded_source",
                title="multi_span.md",
                content={"filename": "multi_span.md", "ext": ".md", "disk_path": str(src_path)},
            )
            db.add(src_asset)
            await db.commit()
            source_id = src_asset.id

            job = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[{"source_id": str(source_id), "role": "questions"}],
                options={
                    "extract_outline": False,
                    "extract_answers": False,
                    "use_llm_parser": True,
                    "llm_concurrency": 3,
                },
                session_factory=factory,
            )
            job_id = uuid.UUID(job["job_id"])

        await pipeline.wait_for_unified_import_job(job_id, timeout=10.0)
        assert 2 <= llm3.peak <= 3

        async with factory() as db:
            done_job = await pipeline.get_unified_import_job(db, user_id=user_id, job_id=job_id)
            assert done_job["status"] == "ready_for_review"
            assert done_job["problem_count"] >= 4

        # (B) concurrency=1：单点加锁严防死锁
        llm1 = _ConcurrentMockSplitLLM(_handler)
        monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: llm1)
        async with factory() as db:
            job1 = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[{"source_id": str(source_id), "role": "questions"}],
                options={
                    "extract_outline": False,
                    "extract_answers": False,
                    "use_llm_parser": True,
                    "llm_concurrency": 1,
                },
                session_factory=factory,
            )
            job1_id = uuid.UUID(job1["job_id"])

        await pipeline.wait_for_unified_import_job(job1_id, timeout=10.0)
        assert llm1.peak == 1
        async with factory() as db:
            done_job1 = await pipeline.get_unified_import_job(db, user_id=user_id, job_id=job1_id)
            assert done_job1["status"] == "ready_for_review"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pipeline_wave_earliest_failed_idx_preserves_prefix_and_cancels_tail(
    tmp_path, monkeypatch
):
    """span 0 慢但成功，span 1 立即失败，span 2/3 长耗时应立即被取消止损；断点 cur_span_index 精确停在 1。"""
    engine, factory = await _make_db_factory(tmp_path, "wave_stoploss.db")
    try:
        async with factory() as db:
            user = User(name="u-stop", email="u-stop@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="stop-course")
            db.add(course)
            await db.flush()

            src_path = tmp_path / "stoploss.md"
            src_path.write_text("dummy", encoding="utf-8")
            src_asset = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user.id,
                course_id=course.id,
                asset_type="uploaded_source",
                title="stoploss.md",
                content={"filename": "stoploss.md", "ext": ".md", "disk_path": str(src_path)},
            )
            db.add(src_asset)
            await db.commit()
            user_id, course_id, source_id = user.id, course.id, src_asset.id

        # 构造 5 个 span：index 0 是空 span，index 1(s0) 成功，index 2(s1) 立即失败，index 3/4 应被立即取消
        monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
        fake_spans = [
            chapter_alignment.SectionSpan(chapter_title="空章", sub_group=None, section_type=None, text="   ", start_offset=0, end_offset=3),
            chapter_alignment.SectionSpan(chapter_title="第1章", sub_group=None, section_type=None, text="SPAN_OK_1", start_offset=3, end_offset=12),
            chapter_alignment.SectionSpan(chapter_title="第2章", sub_group=None, section_type=None, text="SPAN_FAIL_2", start_offset=12, end_offset=23),
            chapter_alignment.SectionSpan(chapter_title="第3章", sub_group=None, section_type=None, text="SPAN_TAIL_3", start_offset=23, end_offset=34),
            chapter_alignment.SectionSpan(chapter_title="第4章", sub_group=None, section_type=None, text="SPAN_TAIL_4", start_offset=34, end_offset=45),
        ]
        monkeypatch.setattr(pipeline, "extract_section_spans", lambda *a, **kw: fake_spans)
        monkeypatch.setattr(pipeline, "classify_headings_with_llm", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: SimpleNamespace(provider_name="deepseek"))

        tail_cancelled: list[str] = []

        async def _fake_import_problems(db, *, raw_text=None, **kwargs):
            if raw_text == "SPAN_OK_1":
                await asyncio.sleep(0.12)
                return importer.ImportResult(
                    dry_run=True,
                    detected_format="text",
                    parser_used="llm",
                    parsed_count=1,
                    created_count=0,
                    skipped_duplicates=0,
                    failed_items=[],
                    preview_items=[{"question": "第1章保留题目", "question_type": "short_answer", "correct_answer": "A"}],
                    warnings=["warn_from_span_1"],
                )
            if raw_text == "SPAN_FAIL_2":
                await asyncio.sleep(0.02)
                raise LLMUnavailableError("429 simulated on span 2")
            try:
                await asyncio.sleep(5.0)
                return importer.ImportResult(
                    dry_run=True, detected_format="text", parser_used="llm",
                    parsed_count=0, created_count=0, skipped_duplicates=0, failed_items=[], preview_items=[],
                )
            except asyncio.CancelledError:
                tail_cancelled.append(str(raw_text))
                raise

        monkeypatch.setattr(pipeline, "import_practice_problems", _fake_import_problems)

        async with factory() as db:
            job = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[{"source_id": str(source_id), "role": "questions"}],
                options={
                    "extract_outline": False,
                    "extract_answers": False,
                    "use_llm_parser": True,
                    "llm_concurrency": 5,
                },
                session_factory=factory,
            )
            job_id = uuid.UUID(job["job_id"])

        await pipeline.wait_for_unified_import_job(job_id, timeout=5.0)

        # 验证后置 span 3/4 被立即取消止损
        assert sorted(tail_cancelled) == ["SPAN_TAIL_3", "SPAN_TAIL_4"]

        async with factory() as db:
            row = (await db.execute(select(GeneratedAsset).where(GeneratedAsset.id == job_id))).scalar_one()
            content = row.content or {}
            assert content["status"] == "paused"
            cp = content["checkpoint"]
            # index 0 (空) + index 1 (成功) 已提交，断点精确停在 index 2
            assert cp["span_index"] == 2
            assert len(cp["all_problems"]) == 1
            assert cp["all_problems"][0]["question"] == "第1章保留题目"
            assert "warn_from_span_1" in cp["warnings"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pipeline_wave_cancel_takes_priority_over_llm_error(tmp_path, monkeypatch):
    engine, factory = await _make_db_factory(tmp_path, "wave_cancel.db")
    try:
        async with factory() as db:
            user = User(name="u-can", email="u-can@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="can-course")
            db.add(course)
            await db.flush()
            src_path = tmp_path / "cancel.md"
            src_path.write_text("dummy", encoding="utf-8")
            src_asset = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user.id,
                course_id=course.id,
                asset_type="uploaded_source",
                title="cancel.md",
                content={"filename": "cancel.md", "ext": ".md", "disk_path": str(src_path)},
            )
            db.add(src_asset)
            await db.commit()
            user_id, course_id, source_id = user.id, course.id, src_asset.id

        monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
        fake_spans = [
            chapter_alignment.SectionSpan(chapter_title="第1章", sub_group=None, section_type=None, text="S1", start_offset=0, end_offset=2),
            chapter_alignment.SectionSpan(chapter_title="第2章", sub_group=None, section_type=None, text="S2", start_offset=2, end_offset=4),
        ]
        monkeypatch.setattr(pipeline, "extract_section_spans", lambda *a, **kw: fake_spans)
        monkeypatch.setattr(pipeline, "classify_headings_with_llm", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: SimpleNamespace(provider_name="deepseek"))

        started = asyncio.Event()

        async def _fake_imp(db, *, raw_text=None, is_cancelled=None, **kwargs):
            started.set()
            await asyncio.sleep(0.05)
            if raw_text == "S1":
                raise LLMUnavailableError("simulated llm fail after cancel")
            raise importer.ImportJobCancelledError("cancelled")

        monkeypatch.setattr(pipeline, "import_practice_problems", _fake_imp)

        async with factory() as db:
            job = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[{"source_id": str(source_id), "role": "questions"}],
                options={"extract_outline": False, "extract_answers": False, "use_llm_parser": True, "llm_concurrency": 2},
                session_factory=factory,
            )
            job_id = uuid.UUID(job["job_id"])

        await asyncio.wait_for(started.wait(), timeout=3.0)
        pipeline._CANCELLED_UNIFIED_IDS.add(job_id)
        await pipeline.wait_for_unified_import_job(job_id, timeout=5.0)

        async with factory() as db:
            snap = await pipeline.get_unified_import_job(db, user_id=user_id, job_id=job_id)
            assert snap["status"] == "cancelled"
    finally:
        await engine.dispose()


# ── 5. importer.py 四步保序并发灰区去重、别名无悬空、Top-K 挤占复核、db=None 防护与难度并发隔离 ──


@pytest.mark.asyncio
async def test_importer_concurrent_gray_dedupe_order_aliases_and_skip_flag(tmp_path, monkeypatch):
    engine, factory = await _make_db_factory(tmp_path, "dedupe_v0400.db")
    base = {
        "question_type": "mc",
        "options": BASE_OPTIONS,
        "correct_answer": "A",
        "explanation": "throw 用来抛出异常",
        "knowledge_points": ["异常"],
        "difficulty_layer": 1,
    }
    try:
        async with factory() as db:
            user = User(name="u-ded", email="u-ded@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="ded-course")
            db.add(course)
            await db.flush()

            # 预置 2 道既有题目 E1, E2
            e1_q = "在Java中，下列哪个关键字用于抛出异常？"
            e2_q = "在Java中，下列哪个关键字用于捕获异常？"
            init_res = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[
                    {**base, "question": e1_q},
                    {**base, "question": e2_q, "correct_answer": "D"},
                ],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert init_res.created_count == 2
            e1_id = init_res.created_problems[0].id
            e2_id = init_res.created_problems[1].id
            await db.commit()

            # 并发灰区裁决：
            # Q1（E1 改写，灰区判重 -> E1）
            # Q2（Q1 精确重复别名 -> 必须回溯映射到 E1，绝无悬空）
            # Q3（全新题）
            # Q4（E2 改写，灰区判重 -> E2）
            active = 0
            peak = 0

            class _DedupeLLM:
                provider_name = "deepseek"

                async def chat(self, _sys, user_msg: str, **_kw):
                    nonlocal active, peak
                    active += 1
                    peak = max(peak, active)
                    try:
                        await asyncio.sleep(0.04)
                        if "用来抛出异常的" in user_msg or "用来捕获异常的" in user_msg:
                            return '{"duplicate": true, "match_index": 1}', {}
                        return '{"duplicate": false, "match_index": null}', {}
                    finally:
                        active -= 1

            fake_llm = _DedupeLLM()
            monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake_llm)

            q1_text = "在Java语言里，下面哪一个关键字是用来抛出异常的？"
            q3_text = "TCP 三次握手建立连接时，客户端第一次发送的标志位是什么？"
            q4_text = "在Java语言里，下面哪一个关键字是用来捕获异常的？"

            # 先测 skip_llm_dedupe=True：干跑不应触发任何 LLM 裁决
            dry_skip = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[
                    {**base, "question": q1_text},
                    {**base, "question": q1_text},
                    {**base, "question": q3_text},
                    {**base, "question": q4_text, "correct_answer": "D"},
                ],
                input_format="items",
                skip_duplicates=True,
                dry_run=True,
                skip_llm_dedupe=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert peak == 0
            assert len(dry_skip.preview_items) == 3  # 仅精确重复的 Q2 被去重

            # 再测正式入库：并发灰区仲裁 + 无悬空保序 ordered_problem_ids
            res = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[
                    {**base, "question": q1_text},
                    {**base, "question": q1_text},  # alias of Q1 -> must resolve to E1
                    {**base, "question": q3_text},
                    {**base, "question": q4_text, "correct_answer": "D"},
                ],
                input_format="items",
                skip_duplicates=True,
                dry_run=False,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
                llm_concurrency=4,
            )
            assert peak >= 2  # Q1 与 Q4 并发裁决
            assert res.created_count == 1
            assert res.skipped_duplicates == 3  # Q1, Q2, Q4
            q3_id = res.created_problems[0].id
            # 保序且无悬空：E1 -> Q3 -> E2
            assert res.ordered_problem_ids == [e1_id, q3_id, e2_id]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_importer_step3_canonical_identity_readjudicates_when_earlier_survivor_discarded(
    tmp_path, monkeypatch
):
    """传递链与 Top-K 挤占复核：Q0 被判重至 E0 丢弃后，Q1 的静态候选池含已丢弃的 Q0，Step 3 须触发同步复核。"""
    engine, factory = await _make_db_factory(tmp_path, "dedupe_chain.db")
    base = {
        "question_type": "mc",
        "options": BASE_OPTIONS,
        "correct_answer": "A",
        "difficulty_layer": 1,
    }
    try:
        async with factory() as db:
            user = User(name="u-ch", email="u-ch@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="ch-course")
            db.add(course)
            await db.flush()

            e0 = "在Java中，下列哪个关键字用于抛出异常？"
            init = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": e0}],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            e0_id = init.created_problems[0].id
            await db.commit()

            q0 = "在Java语言里，下面哪一个关键字是用来抛出异常的？"
            q1 = "在Java编程里，下面哪一个关键字是用来抛出异常的？"

            calls: list[tuple[str, list[str]]] = []

            async def _fake_adj(*, item_question, candidates, **kwargs):
                cand_qs = [c["question"] for c in candidates]
                calls.append((item_question, cand_qs))
                if item_question == q0:
                    # Q0 命中 E0
                    return 0
                if item_question == q1:
                    # Pass-2 中若看到 Q0，返回 Q0 的索引；Step 3 重算后池里只剩 E0，返回 E0 的索引 0
                    if q0 in cand_qs:
                        return cand_qs.index(q0)
                    if e0 in cand_qs:
                        return cand_qs.index(e0)
                return None

            monkeypatch.setattr(importer, "_llm_adjudicate_duplicate", _fake_adj)

            res = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[
                    {**base, "question": q0},
                    {**base, "question": q1},
                ],
                input_format="items",
                skip_duplicates=True,
                dry_run=False,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res.created_count == 0
            assert res.skipped_duplicates == 2
            assert res.ordered_problem_ids == [e0_id]
            # Q1 应先在 Pass-2 被调用一次，又在 Step 3 复核调用一次（池中不再含已丢弃的 Q0）
            q1_calls = [cqs for q, cqs in calls if q == q1]
            assert len(q1_calls) == 2
            assert q0 in q1_calls[0]
            assert q0 not in q1_calls[1] and e0 in q1_calls[1]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_importer_db_none_guards_and_custom_node_id_safe():
    course_id = uuid.uuid4()
    empty_snap = importer._ExistingDedupeSnapshot(
        keys=frozenset(),
        by_key={},
        similarity_ids=(),
        similarity_candidates=(),
        similarity_raw=(),
    )

    with pytest.raises(ValidationError):
        await importer.import_practice_problems(
            None,
            course_id=course_id,
            items=[{"question": "Q1", "question_type": "short_answer", "correct_answer": "A"}],
            dry_run=False,
            existing_dedupe_snapshot=empty_snap,
        )

    with pytest.raises(ValidationError):
        await importer.import_practice_problems(
            None,
            course_id=course_id,
            items=[{"question": "Q1", "question_type": "short_answer", "correct_answer": "A"}],
            dry_run=True,
            skip_duplicates=True,
            existing_dedupe_snapshot=None,
        )

    # db=None + dry_run=True + 条目含自定义 content_node_id 不得崩溃
    res = await importer.import_practice_problems(
        None,
        course_id=course_id,
        items=[
            {
                "question": "带章节节点 ID 的测试题",
                "question_type": "short_answer",
                "correct_answer": "参考答案",
                "content_node_id": str(uuid.uuid4()),
            }
        ],
        dry_run=True,
        skip_duplicates=True,
        existing_dedupe_snapshot=empty_snap,
        use_llm_parser=False,
        check_coverage=False,
        auto_complete_solutions=False,
    )
    assert len(res.preview_items) == 1


@pytest.mark.asyncio
async def test_batch_tag_import_difficulties_concurrent_and_fault_isolated():
    items = [
        importer.NormalizedImportItem(
            index=i,
            question_type="short_answer",
            question=f"题目 {i}",
            options=None,
            correct_answer="答",
            explanation=None,
            knowledge_points=[],
            difficulty_layer=2,
            content_node_id=None,
            dedupe_key=f"k{i}",
            difficulty_provided=False,
        )
        for i in range(1, 55)  # 3 个批次：25 + 25 + 4
    ]

    active = 0
    peak = 0

    class _DiffLLM:
        provider_name = "deepseek"

        async def extract(self, _sys: str, prompt: str):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.03)
                # 第 2 批模拟超时异常，验证不影响第 1 批与第 3 批
                if '"id": "26"' in prompt:
                    raise asyncio.TimeoutError("simulated timeout on batch 2")
                if '"id": "1"' in prompt:
                    return json.dumps({str(i): 1 for i in range(1, 26)}), {}
                return json.dumps({str(i): 3 for i in range(51, 55)}), {}
            finally:
                active -= 1

    await importer._batch_tag_import_difficulties(items, max_concurrency=4, client=_DiffLLM())
    assert peak >= 2
    assert all(it.difficulty_layer == 1 for it in items[:25])
    assert all(it.difficulty_layer == 2 for it in items[25:50])  # 失败批次静默保留 2
    assert all(it.difficulty_layer == 3 for it in items[50:])


# ── 6. chapter_alignment & qa_matcher 共享信号量、单点加锁与 CancelledError 清理 ──


@pytest.mark.asyncio
async def test_chapter_alignment_and_qa_matcher_shared_semaphore_and_cancel_cleanup(monkeypatch):
    # (A) classify_headings_with_llm 并发 + 复用 semaphore
    active = 0
    peak = 0

    class _HeadLLM:
        provider_name = "deepseek"

        async def extract(self, _sys: str, user_msg: str):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.03)
                batch = json.loads(user_msg)
                return json.dumps(
                    [{"raw": h, "kind": "chapter", "chapter": h} for h in batch],
                    ensure_ascii=False,
                ), {}
            finally:
                active -= 1

    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **kw: _HeadLLM())
    headings = [f"第{i}章 章节标题{i}" for i in range(1, 65)]  # batch_size=20 -> 4 batches
    sem = asyncio.Semaphore(2)
    res_map = await chapter_alignment.classify_headings_with_llm(
        headings, batch_size=20, semaphore=sem
    )
    assert res_map is not None
    assert len(res_map.exact_decisions) == 64
    assert peak == 2

    # (B) extract_answer_entries_with_llm 复用 semaphore + CancelledError 清理子任务
    child_cancelled = 0
    started = asyncio.Event()

    class _SlowAnsLLM:
        provider_name = "deepseek"

        async def chat(self, _sys: str, _msg: str, **_kw):
            nonlocal child_cancelled
            started.set()
            try:
                await asyncio.sleep(5.0)
                return "[]", {}
            except asyncio.CancelledError:
                child_cancelled += 1
                raise

    monkeypatch.setattr(qa_matcher, "get_llm_client", lambda *a, **kw: _SlowAnsLLM())
    monkeypatch.setattr(qa_matcher, "ANSWER_LLM_CHUNK_MAX_CHARS", 80)
    ans_text = "\n\n".join(f"# 第{i}章\n1. 答案 A，解析内容足够长以触发分块。" for i in range(1, 5))

    task = asyncio.create_task(
        qa_matcher.extract_answer_entries_with_llm(ans_text, semaphore=asyncio.Semaphore(4))
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child_cancelled >= 1
