"""v0.40.1：覆盖核对空目录短路与并发隔离、章节分章并发、内容指纹与预览跨文件去重互补合并测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.user import User
from services.content import chapter_assignment
from services.import_center import pipeline
from services.practice import importer, note_coverage
from services.sqlite_migrations import upgrade_sqlite


BASE_OPTIONS = {"A": "throw", "B": "throws", "C": "try", "D": "catch"}


async def _make_db_factory(tmp_path, name: str = "v0401.db"):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / name}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


# ── 1. note_coverage.py：空正文短路、并发峰值、单批异常隔离、批内 ID 白名单与取消清理 ──


@pytest.mark.asyncio
async def test_note_coverage_short_circuits_empty_content_chapters(monkeypatch):
    calls = 0

    class _BoomLLM:
        provider_name = "deepseek"

        async def chat(self, *_a, **_kw):
            nonlocal calls
            calls += 1
            raise AssertionError("Empty-content chapters must NOT invoke LLM!")

    monkeypatch.setattr(note_coverage, "get_llm_client", lambda *a, **kw: _BoomLLM())

    course_id = uuid.uuid4()
    empty_nodes = [
        CourseContentTree(id=uuid.uuid4(), course_id=course_id, title="一、计算机网络概述", content=""),
        CourseContentTree(id=uuid.uuid4(), course_id=course_id, title="二、物理层", content="   \n "),
    ]
    probs = [
        PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            question_type="mc",
            question="TCP 三次握手建立连接时发送的第一个标志位是什么？",
            correct_answer="A",
            knowledge_points=["TCP"],
        )
    ]

    cov = await note_coverage.evaluate_problems_note_coverage(probs, empty_nodes, use_llm=True)
    assert calls == 0
    assert cov[probs[0].id]["status"] == "uncovered"


@pytest.mark.asyncio
async def test_note_coverage_concurrent_batches_fault_isolation_and_batch_whitelist(monkeypatch):
    course_id = uuid.uuid4()
    node = CourseContentTree(
        id=uuid.uuid4(),
        course_id=course_id,
        title="第一章 传输层",
        content="TCP 通过三次握手建立连接，采用滑动窗口进行流量控制，并通过慢开始与拥塞避免进行拥塞控制。",
    )
    # 35 道题 -> 3 批（15 + 15 + 5）
    probs = [
        PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            question_type="short_answer",
            question=f"第 {i} 题：简述 TCP 流量控制机制",
            correct_answer="滑动窗口",
            knowledge_points=["TCP"],
        )
        for i in range(35)
    ]

    active = 0
    peak = 0
    batch0_pid = str(probs[0].id)
    batch1_first_pid = str(probs[15].id)

    class _CovLLM:
        provider_name = "deepseek"

        async def chat(self, _sys: str, user_msg: str):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.03)
                # 第 2 批模拟超时，绝不影响第 1 批与第 3 批
                if batch1_first_pid in user_msg:
                    raise asyncio.TimeoutError("simulated timeout")
                payload_json = user_msg.split("=== Practice Problems to Audit ===\n", 1)[1]
                items = json.loads(payload_json)
                resp = [
                    {
                        "problem_id": it["problem_id"],
                        "status": "covered",
                        "matched_node_refs": ["N1"],
                        "matched_keywords": ["TCP"],
                        "missing_concepts": [],
                        "reason": "LLM命中",
                    }
                    for it in items
                ]
                # 第 3 批故意伪造第 1 批的 problem_id 并标成 uncovered，验证批内白名单隔离不覆写
                if str(probs[30].id) in user_msg:
                    resp.append(
                        {
                            "problem_id": batch0_pid,
                            "status": "uncovered",
                            "matched_node_refs": [],
                            "reason": "跨批污染尝试",
                        }
                    )
                return json.dumps(resp, ensure_ascii=False), {}
            finally:
                active -= 1

    monkeypatch.setattr(note_coverage, "get_llm_client", lambda *a, **kw: _CovLLM())

    res = await note_coverage.evaluate_problems_note_coverage(
        probs, [node], use_llm=True, max_concurrency=4
    )
    assert peak >= 2
    # 第 1 批与第 3 批保留 LLM 结果（且第 1 批首题未被第 3 批跨批污染）
    assert res[probs[0].id]["note"] == "LLM命中"
    assert res[probs[0].id]["status"] == "covered"
    assert res[probs[30].id]["note"] == "LLM命中"
    # 第 2 批回退离线兜底（note 为 None 而非 "LLM命中"）
    assert res[probs[15].id]["note"] is None


@pytest.mark.asyncio
async def test_note_coverage_cancel_harvests_child_tasks(monkeypatch):
    course_id = uuid.uuid4()
    node = CourseContentTree(id=uuid.uuid4(), course_id=course_id, title="第一章", content="有效正文内容")
    probs = [
        PracticeProblem(id=uuid.uuid4(), course_id=course_id, question_type="short_answer", question=f"Q{i}")
        for i in range(32)
    ]
    started = asyncio.Event()
    cancelled_count = 0

    class _SlowLLM:
        provider_name = "deepseek"

        async def chat(self, *_a, **_kw):
            nonlocal cancelled_count
            started.set()
            try:
                await asyncio.sleep(5.0)
                return "[]", {}
            except asyncio.CancelledError:
                cancelled_count += 1
                raise

    monkeypatch.setattr(note_coverage, "get_llm_client", lambda *a, **kw: _SlowLLM())
    task = asyncio.create_task(
        note_coverage.evaluate_problems_note_coverage(probs, [node], use_llm=True, max_concurrency=4)
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled_count >= 1


# ── 2. chapter_assignment.py：并发峰值、异常隔离、显式 None 保持与跨批白名单 ──


@pytest.mark.asyncio
async def test_chapter_assignment_concurrent_isolation_explicit_none_and_whitelist(monkeypatch):
    course_id = uuid.uuid4()
    node = CourseContentTree(
        id=uuid.uuid4(),
        course_id=course_id,
        title="第一章 TCP 协议",
        content="TCP 三次握手与滑动窗口",
        level=0,
    )
    # 45 题 -> 3 批（20 + 20 + 5）
    items = [
        chapter_assignment.AssignableItem(
            item_id=f"item-{i}",
            kind="problem",
            text=f"关于 TCP 协议的问题 {i}",
            knowledge_points=["TCP"],
        )
        for i in range(45)
    ]

    active = 0
    peak = 0

    class _AssignLLM:
        provider_name = "deepseek"

        async def chat(self, _sys: str, user_msg: str):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.03)
                # 第 2 批失败，回退离线
                if '"item_id": "item-20"' in user_msg:
                    raise RuntimeError("batch 2 boom")
                payload_json = user_msg.split("=== Items to Assign ===\n", 1)[1]
                batch = json.loads(payload_json)
                resp = []
                for it in batch:
                    # item-0 由 LLM 显式判定为 None（即使离线能命中 TCP 也不得覆写）
                    if it["item_id"] == "item-0":
                        resp.append({"item_id": "item-0", "node_ref": None, "confidence": 0.9})
                    else:
                        resp.append({"item_id": it["item_id"], "node_ref": "N1", "confidence": 0.95})
                # 第 3 批尝试跨批污染 item-0
                if '"item_id": "item-40"' in user_msg:
                    resp.append({"item_id": "item-0", "node_ref": "N1", "confidence": 0.99})
                return json.dumps(resp, ensure_ascii=False), {}
            finally:
                active -= 1

    monkeypatch.setattr(chapter_assignment, "get_llm_client", lambda *a, **kw: _AssignLLM())
    matched = await chapter_assignment.match_items_to_chapters(
        items, [node], use_llm=True, max_concurrency=4
    )
    assert peak >= 2
    assert matched["item-0"] is None  # 显式 None 保留且未被第 3 批跨批污染
    assert matched["item-1"] == node.id
    assert matched["item-20"] == node.id  # 第 2 批失败后平滑回退离线命中 TCP
    assert matched["item-40"] == node.id


# ── 3. importer.py：内容指纹、互补字段合并、空题干防护与 fail-open 状态追踪 ──


@pytest.mark.asyncio
async def test_snapshot_content_fingerprint_detects_inplace_edit(tmp_path):
    engine, factory = await _make_db_factory(tmp_path, "fp_v0401.db")
    try:
        async with factory() as db:
            user = User(name="u-fp", email="u-fp@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="fp-course")
            db.add(course)
            await db.flush()

            snap_empty = await importer.load_existing_dedupe_snapshot(db, course.id)
            assert snap_empty.content_fingerprint != ""

            p = PracticeProblem(
                id=uuid.uuid4(),
                course_id=course.id,
                question_type="mc",
                question="原始题干内容",
                options=BASE_OPTIONS,
                correct_answer="A",
            )
            db.add(p)
            await db.commit()

            snap1 = await importer.load_existing_dedupe_snapshot(db, course.id)
            assert snap1.content_fingerprint != snap_empty.content_fingerprint

            # 原地编辑题干（ID 完全不变）-> 指纹必须变化
            p.question = "原地编辑后的题干内容"
            await db.commit()
            snap2 = await importer.load_existing_dedupe_snapshot(db, course.id)
            assert snap2.content_fingerprint != snap1.content_fingerprint
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_deduplicate_candidate_problems_complementary_merge_empty_stem_and_fail_open(monkeypatch):
    # (A) 空题干不误撞、未归一化题型去重、互补字段合并（不覆写已有值、替换 inferred 题号、mc 答案兼容校验）
    items = [
        {"question": "", "question_type": "short_answer", "correct_answer": "X"},
        {"question": "   ", "question_type": "short_answer", "correct_answer": "Y"},
        {
            "question": "在Java中，下列哪个关键字用于抛出异常？",
            "question_type": "单选题",
            "options": None,
            "correct_answer": None,
            "explanation": "原精讲解析（不得被覆写）",
            "chapter_hint": None,
            "question_no": "1",
            "_question_no_inferred": True,
        },
        {
            "question": "在Java中，下列哪个关键字用于抛出异常？",
            "question_type": "mc",
            "options": BASE_OPTIONS,
            "correct_answer": "A",
            "explanation": "后到文件的简略解析",
            "chapter_hint": "第五章 异常处理",
            "question_no": "18",
            "knowledge_points": ["异常机制"],
        },
    ]
    res = await importer.deduplicate_candidate_problems(items, skip_llm_dedupe=True)
    assert res.skipped_duplicates == 1
    assert len(res.items) == 3  # 两个空题干不误撞，后两条同题合并为 1 条
    assert res.llm_adjudicated is False
    merged = res.items[2]
    assert merged["chapter_hint"] == "第五章 异常处理"
    assert merged["explanation"] == "原精讲解析（不得被覆写）"
    assert merged["options"] == BASE_OPTIONS
    assert merged["correct_answer"] == "A"
    assert merged["question_no"] == "18"
    assert "_question_no_inferred" not in merged
    assert merged["knowledge_points"] == ["异常机制"]
    assert res.old_to_new_index == {0: 0, 1: 1, 2: 2, 3: 2}

    # (B) 灰区 LLM 超时/坏 JSON fail-open -> llm_adjudicated 必须为 False
    class _BrokenDedupeLLM:
        provider_name = "deepseek"

        async def chat(self, *_a, **_kw):
            return "not-valid-json", {}

    monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: _BrokenDedupeLLM())
    gray_items = [
        {
            "question": "在Java中，下列哪个关键字用于抛出异常？",
            "question_type": "mc",
            "options": BASE_OPTIONS,
            "correct_answer": "A",
        },
        {
            "question": "在Java语言里，下面哪一个关键字是用来抛出异常的？",
            "question_type": "mc",
            "options": BASE_OPTIONS,
            "correct_answer": "A",
        },
    ]
    res_fail = await importer.deduplicate_candidate_problems(gray_items, skip_llm_dedupe=False)
    assert res_fail.llm_adjudicated is False
    assert len(res_fail.items) == 2


# ── 4. pipeline.py 端到端：预览预去重、flagged_samples 下标重映射、单文件全重复与 apply 内容指纹复裁 ──


@pytest.mark.asyncio
async def test_pipeline_preview_dedupe_remaps_flagged_samples_and_apply_fingerprint_guard(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
    engine, factory = await _make_db_factory(tmp_path, "pipe_v0401.db")
    try:
        async with factory() as db:
            user = User(name="u-pipe", email="u-pipe@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="net-pipe")
            db.add(course)
            await db.flush()

            # 预置 1 道既有题 E0（验证单文件/多文件命中既有库去重 + 原地编辑触发 apply 复裁）
            e0 = PracticeProblem(
                id=uuid.uuid4(),
                course_id=course.id,
                question_type="mc",
                question="在Java中，下列哪个关键字用于抛出异常？",
                options=BASE_OPTIONS,
                correct_answer="A",
            )
            db.add(e0)

            f1 = tmp_path / "f1_json.json"
            f1.write_text(
                json.dumps(
                    [
                        {
                            "question": "TCP 三次握手建立连接时，客户端第一次发送的标志位是什么？",
                            "question_type": "mc",
                            "options": {"A": "SYN", "B": "ACK", "C": "FIN", "D": "RST"},
                            "correct_answer": "A",
                            "explanation": "精讲版解析",
                        },
                        {
                            "question": "UDP 协议提供的是哪种传输服务？",
                            "question_type": "mc",
                            "options": {"A": "无连接不可靠", "B": "面向连接可靠"},
                            "correct_answer": "A",
                        },
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            f2 = tmp_path / "f2_md.md"
            f2.write_text("# 第一章 传输层\n1. 占位文本\n", encoding="utf-8")

            s1 = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user.id,
                course_id=course.id,
                asset_type="uploaded_source",
                title="f1_json.json",
                content={"filename": "f1_json.json", "ext": ".json", "disk_path": str(f1)},
            )
            s2 = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user.id,
                course_id=course.id,
                asset_type="uploaded_source",
                title="f2_md.md",
                content={"filename": "f2_md.md", "ext": ".md", "disk_path": str(f2)},
            )
            db.add_all([s1, s2])
            await db.commit()
            user_id, course_id, s1_id, s2_id, e0_id = user.id, course.id, s1.id, s2.id, e0.id

        # 伪造 LLM：拆题返回重叠题（含 f2 的 chapter_hint 互补）与 1 道灰区不重复题；灰区裁决记录调用次数
        adjudicate_calls: list[str] = []

        class _PipeLLM:
            provider_name = "deepseek"

            async def chat(self, sys_prompt: str, user_msg: str, **_kw):
                if "【待导入题目】" in user_msg:
                    adjudicate_calls.append(user_msg)
                    return '{"duplicate": false, "match_index": null}', {}
                if "f1_json" in user_msg or "TCP 三次握手" in user_msg:
                    return json.dumps(
                        [
                            {
                                "question": "在Java语言里，下面哪一个关键字是用来抛出异常的？",  # 灰区对比 E0，判不重复
                                "question_type": "mc",
                                "options": BASE_OPTIONS,
                                "correct_answer": "A",
                            },
                            {
                                "question": "TCP 三次握手建立连接时，客户端第一次发送的标志位是什么？",
                                "question_type": "mc",
                                "options": {"A": "SYN", "B": "ACK", "C": "FIN", "D": "RST"},
                                "correct_answer": "A",
                                "explanation": "精讲版解析",
                            },
                        ],
                        ensure_ascii=False,
                    ), {}
                # f2_md：返回与 f1 第 2 题完全相同的题（携带 chapter_hint）+ 1 道全新题
                return json.dumps(
                    [
                        {
                            "question": "TCP 三次握手建立连接时，客户端第一次发送的标志位是什么？",
                            "question_type": "mc",
                            "options": {"A": "SYN", "B": "ACK", "C": "FIN", "D": "RST"},
                            "correct_answer": "A",
                        },
                        {
                            "question": "UDP 协议提供的是哪种传输服务？",
                            "question_type": "mc",
                            "options": {"A": "无连接不可靠", "B": "面向连接可靠"},
                            "correct_answer": "A",
                        },
                    ],
                    ensure_ascii=False,
                ), {}

        fake_llm = _PipeLLM()
        monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake_llm)
        monkeypatch.setattr(pipeline, "classify_headings_with_llm", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(pipeline, "clean_and_structure_chapters_with_llm", lambda *a, **kw: asyncio.sleep(0, result=[]))
        # 注入抽样核验告警：原 index 3（f2 的 UDP 题），去重合并后应重映射为新 index 2
        monkeypatch.setattr(
            pipeline,
            "verify_qa_matches_sampled",
            lambda *_a, **_kw: asyncio.sleep(
                0,
                result={
                    "status": "warning",
                    "sampled_count": 1,
                    "passed_count": 0,
                    "pass_rate": 0.0,
                    "flagged_samples": [
                        {"problem_index": 3, "question_no": "2", "question": "UDP", "reason": "test_flag"}
                    ],
                },
            ),
        )
        # 模拟有外部答案触发 verify_qa_matches_sampled（此处直接给 answers 空但手动在 match 之后不触发，改为传入答案文件或直接测）
        # 简单起见，用第 3 个答案文件触发 verify_qa_matches_sampled
        f3 = tmp_path / "f3_ans.md"
        f3.write_text("# 第一章 传输层\n1. A\n2. A\n", encoding="utf-8")
        async with factory() as db:
            s3 = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user_id,
                course_id=course_id,
                asset_type="uploaded_source",
                title="f3_ans.md",
                content={"filename": "f3_ans.md", "ext": ".md", "disk_path": str(f3)},
            )
            db.add(s3)
            await db.commit()
            s3_id = s3.id

        monkeypatch.setattr(
            pipeline,
            "extract_answer_entries_with_llm",
            lambda *_a, **_kw: asyncio.sleep(0, result=([], [])),
        )

        # 启动任务 1（验证预览预去重 + 章节互补 + apply 指纹一致跳过重复灰区 LLM 裁决）
        async with factory() as db:
            job1 = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[
                    {"source_id": str(s1_id), "role": "questions"},
                    {"source_id": str(s2_id), "role": "questions"},
                ],
                options={"extract_outline": True, "extract_answers": False, "use_llm_parser": True},
                session_factory=factory,
            )
            job1_id = uuid.UUID(job1["job_id"])

        await pipeline.wait_for_unified_import_job(job1_id, timeout=10.0)
        assert len(adjudicate_calls) == 1  # 预览阶段已对灰区题完成 1 次裁决

        async with factory() as db:
            snap1 = await pipeline.get_unified_import_job(db, user_id=user_id, job_id=job1_id)
            assert snap1["status"] == "ready_for_review"
            assert snap1["problem_count"] == 3  # 4 原始 -> 去重 1 跨文件重复 -> 3 题
            assert snap1["preview_duplicates_skipped"] == 1
            # 验证 f1 的 TCP 题自动互补获得了 f2 的 chapter_hint，且保留了精讲解析
            tcp_preview = next(p for p in snap1["problem_previews"] if "TCP 三次握手" in p["question"])
            assert tcp_preview["chapter_hint"] == "第一章 传输层"
            assert tcp_preview["has_explanation"] is True

            # 直接 apply：库内容指纹未变 -> 必须跳过重复灰区 LLM 裁决（adjudicate_calls 仍为 1）
            applied = await pipeline.apply_unified_import_job(
                db, user_id=user_id, job_id=job1_id, apply_chapters=True, apply_problems=True
            )
            assert applied["apply_result"]["problems_created"] == 3
            assert len(adjudicate_calls) == 1  # ZERO redundant gray-zone calls in apply!

        # ── 验证 2：审核期间原地编辑既有 DB 题目 -> 内容指纹变化 -> apply 自动重新触发灰区裁决 ──
        adjudicate_calls.clear()
        async with factory() as db:
            # 创建仅含 1 道灰区新题的任务 2
            f4 = tmp_path / "f4_gray.json"
            f4.write_text(
                json.dumps(
                    [
                        {
                            "question": "在Java编程中，哪一个关键字用来主动抛出异常？",
                            "question_type": "mc",
                            "options": BASE_OPTIONS,
                            "correct_answer": "A",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            s4 = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=user_id,
                course_id=course_id,
                asset_type="uploaded_source",
                title="f4_gray.json",
                content={"filename": "f4_gray.json", "ext": ".json", "disk_path": str(f4)},
            )
            db.add(s4)
            await db.commit()
            s4_id = s4.id

        class _GrayOnlyLLM:
            provider_name = "deepseek"

            async def chat(self, _sys: str, user_msg: str, **_kw):
                if "【待导入题目】" in user_msg:
                    adjudicate_calls.append(user_msg)
                    return '{"duplicate": false, "match_index": null}', {}
                return json.dumps(
                    [
                        {
                            "question": "在Java编程中，哪一个关键字用来主动抛出异常？",
                            "question_type": "mc",
                            "options": BASE_OPTIONS,
                            "correct_answer": "A",
                        }
                    ],
                    ensure_ascii=False,
                ), {}

        monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: _GrayOnlyLLM())
        async with factory() as db:
            job2 = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[{"source_id": str(s4_id), "role": "questions"}],
                options={"extract_outline": False, "extract_answers": False, "use_llm_parser": True},
                session_factory=factory,
            )
            job2_id = uuid.UUID(job2["job_id"])

        await pipeline.wait_for_unified_import_job(job2_id, timeout=10.0)
        assert len(adjudicate_calls) == 1

        # 审核期间原地编辑既有题 e0（ID 不变）-> 内容指纹变化
        async with factory() as db:
            row_e0 = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == e0_id))).scalar_one()
            row_e0.question = "在Java语言里，下列哪个关键字用于主动抛出异常？"
            await db.commit()

            await pipeline.apply_unified_import_job(
                db, user_id=user_id, job_id=job2_id, apply_chapters=False, apply_problems=True
            )
        # 内容指纹已变，apply 必须自动重新触发灰区裁决
        assert len(adjudicate_calls) == 2

        # ── 验证 3：单文件 100% 重复（Stage 2 即全筛空）仍正确上报 preview_duplicates_skipped > 0 ──
        async with factory() as db:
            job3 = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[{"source_id": str(s4_id), "role": "questions"}],
                options={"extract_outline": False, "extract_answers": False, "use_llm_parser": True},
                session_factory=factory,
            )
            job3_id = uuid.UUID(job3["job_id"])

        await pipeline.wait_for_unified_import_job(job3_id, timeout=10.0)
        async with factory() as db:
            snap3 = await pipeline.get_unified_import_job(db, user_id=user_id, job_id=job3_id)
            assert snap3["status"] == "ready_for_review"
            assert snap3["problem_count"] == 0
            assert snap3["preview_duplicates_skipped"] == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pipeline_remaps_qa_verification_flagged_samples_into_diagnostic_log(
    tmp_path, monkeypatch
):
    """验证 Stage 3 预去重后 qa_verification.flagged_samples[].problem_index 精确重映射，诊断日志不张冠李戴。"""
    monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
    engine, factory = await _make_db_factory(tmp_path, "remap_v0401.db")
    try:
        async with factory() as db:
            user = User(name="u-rm", email="u-rm@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="rm-course")
            db.add(course)
            await db.flush()

            f_q = tmp_path / "qs.md"
            f_q.write_text("# 第一章\n1. Q\n", encoding="utf-8")
            f_a = tmp_path / "as.md"
            f_a.write_text("# 第一章\n1. A\n", encoding="utf-8")
            sq = GeneratedAsset(
                id=uuid.uuid4(), user_id=user.id, course_id=course.id,
                asset_type="uploaded_source", title="qs.md",
                content={"filename": "qs.md", "ext": ".md", "disk_path": str(f_q)},
            )
            sa = GeneratedAsset(
                id=uuid.uuid4(), user_id=user.id, course_id=course.id,
                asset_type="uploaded_source", title="as.md",
                content={"filename": "as.md", "ext": ".md", "disk_path": str(f_a)},
            )
            db.add_all([sq, sa])
            await db.commit()
            user_id, course_id, sq_id, sa_id = user.id, course.id, sq.id, sa.id

        # 构造 3 题：index 0 与 index 1 重复，index 2 是被抽样标告警的 UDP 题 -> 去重后 index 2 变为新 index 1
        monkeypatch.setattr(pipeline, "classify_headings_with_llm", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(pipeline, "clean_and_structure_chapters_with_llm", lambda *a, **kw: asyncio.sleep(0, result=[]))
        monkeypatch.setattr(
            pipeline,
            "import_practice_problems",
            lambda *_a, **_kw: asyncio.sleep(
                0,
                result=SimpleNamespace(
                    preview_items=[
                        {"question": "重复题干A", "question_type": "short_answer", "correct_answer": "1", "question_no": "1"},
                        {"question": "重复题干A", "question_type": "short_answer", "correct_answer": "1", "question_no": "2"},
                        {"question": "UDP 告警目标题", "question_type": "short_answer", "correct_answer": "2", "question_no": "3"},
                    ],
                    warnings=[],
                    parser_used="rules",
                    skipped_duplicates=0,
                ),
            ),
        )
        from services.import_center.qa_matcher import AnswerEntry

        monkeypatch.setattr(
            pipeline,
            "extract_answer_entries",
            lambda *_a, **_kw: [
                AnswerEntry(chapter_hint="第一章", chapter_key="第一章", question_no="3", answer="2")
            ],
        )
        monkeypatch.setattr(
            pipeline,
            "verify_qa_matches_sampled",
            lambda *_a, **_kw: asyncio.sleep(
                0,
                result={
                    "status": "warning",
                    "sampled_count": 1,
                    "passed_count": 0,
                    "pass_rate": 0.0,
                    "flagged_samples": [
                        {"problem_index": 2, "question_no": "3", "question": "UDP 告警目标题", "reason": "错配样本"}
                    ],
                },
            ),
        )

        async with factory() as db:
            job = await pipeline.create_unified_import_job(
                db,
                user_id=user_id,
                course_id=course_id,
                sources=[
                    {"source_id": str(sq_id), "role": "questions"},
                    {"source_id": str(sa_id), "role": "answers"},
                ],
                options={"extract_outline": False, "extract_answers": True, "use_llm_parser": False},
                session_factory=factory,
            )
            job_id = uuid.UUID(job["job_id"])

        await pipeline.wait_for_unified_import_job(job_id, timeout=10.0)
        async with factory() as db:
            snap = await pipeline.get_unified_import_job(db, user_id=user_id, job_id=job_id)
            assert snap["problem_count"] == 2
            assert snap["preview_duplicates_skipped"] == 1
            assert snap["qa_verification"]["flagged_samples"][0]["problem_index"] == 1
            diag_flagged = [
                it for it in snap["diagnostic_log"]["items"] if it["reason_code"] == "qa_verify_flagged"
            ]
            assert len(diag_flagged) == 1
            assert "UDP 告警目标题" in diag_flagged[0]["question"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_import_auto_assigns_chapters_when_outline_has_no_note_bodies(tmp_path, monkeypatch):
    """课程仅有空正文章节目录且 check_coverage=True 时：覆盖核对短路零 LLM，但仍走目录模式自动分章。"""
    engine, factory = await _make_db_factory(tmp_path, "outline_assign.db")
    try:
        async with factory() as db:
            user = User(name="u-oa", email="u-oa@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="net-outline")
            db.add(course)
            await db.flush()

            n_phys = CourseContentTree(
                id=uuid.uuid4(),
                course_id=course.id,
                title="三、物理层与数据通信基础",
                content="",
                level=0,
                order_index=0,
            )
            n_trans = CourseContentTree(
                id=uuid.uuid4(),
                course_id=course.id,
                title="七、传输层",
                content="",
                level=0,
                order_index=1,
            )
            db.add_all([n_phys, n_trans])
            await db.commit()

            cov_calls = 0
            assign_prompts: list[str] = []

            class _CovGuardLLM:
                provider_name = "deepseek"

                async def chat(self, *_a, **_kw):
                    nonlocal cov_calls
                    cov_calls += 1
                    return "[]", {}

            class _OutlineAssignLLM:
                provider_name = "deepseek"

                async def chat(self, sys_prompt: str, user_msg: str):
                    assign_prompts.append(sys_prompt)
                    payload = json.loads(user_msg.split("=== Items to Assign ===\n", 1)[1])
                    return json.dumps(
                        [{"item_id": it["item_id"], "node_ref": "N2", "confidence": 0.92} for it in payload]
                    ), {}

            monkeypatch.setattr(note_coverage, "get_llm_client", lambda *a, **kw: _CovGuardLLM())
            monkeypatch.setattr(chapter_assignment, "get_llm_client", lambda *a, **kw: _OutlineAssignLLM())

            res = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[
                    {
                        "question": "TCP 三次握手建立连接时，客户端第一次发送的标志位是什么？",
                        "question_type": "mc",
                        "options": {"A": "SYN", "B": "ACK"},
                        "correct_answer": "A",
                        "difficulty_layer": 1,
                    }
                ],
                input_format="items",
                assignment_mode="auto",
                check_coverage=True,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert cov_calls == 0  # 空目录覆盖核对零 LLM
            assert len(assign_prompts) == 1
            assert "titles only, without full note bodies yet" in assign_prompts[0]
            assert res.created_count == 1
            assert res.created_problems[0].content_node_id == n_trans.id
    finally:
        await engine.dispose()
