"""v0.48.0 集成测试：R7 统一多卷导入与纯文本源、R9 Pull Upstream 勘误同步、M3 章节树重排与 M4 跨册去重/工坊排序。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm.attributes import flag_modified

from database import Base, get_db
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.problem_set import ProblemSet, ProblemSetSection
from models.user import User
from services.auth.dependency import get_current_user
from services.chunked_upload import list_uploaded_sources
from services.import_center.pipeline import apply_unified_import_job, create_unified_import_job
from services.practice.question_bank import build_question_bank_practice_set
from services.problem_sets.mounting import fork_problem_set, mount_problem_set_to_course


@pytest_asyncio.fixture
async def v0480_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    db_path = tmp_path / "v0480.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as db:
        author = User(
            id=uuid.uuid4(),
            email="author48@example.com",
            name="Author48",
            role="user",
            is_active=True,
        )
        learner = User(
            id=uuid.uuid4(),
            email="learner48@example.com",
            name="Learner48",
            role="user",
            is_active=True,
        )
        db.add_all([author, learner])
        await db.commit()

    active_user = {"user": author}

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    async def _override_user():
        return active_user["user"]

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "author": author,
            "learner": learner,
            "set_user": lambda u: active_user.__setitem__("user", u),
        }

    app.dependency_overrides.clear()
    await engine.dispose()


async def _wait_job_ready(client: AsyncClient, job_id: str, timeout: float = 15.0) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        res = await client.get(f"/api/import-center/jobs/{job_id}")
        assert res.status_code == 200, res.text
        data = res.json()
        if data["status"] in ("ready_for_review", "failed", "paused"):
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(f"Job {job_id} timed out")


@pytest.mark.asyncio
async def test_r7_inline_text_multi_paper_isolated_matching_and_cross_paper_reuse(v0480_env):
    client: AsyncClient = v0480_env["client"]
    sf = v0480_env["session_factory"]
    author: User = v0480_env["author"]

    # 1. 创建目标题目集并预置 1 道已有题（与两套卷共享的 Q1 完全相同）
    create_ps = await client.post(
        "/api/problem-sets",
        json={"title": "计网历年真题库", "organization_mode": "workbook", "visibility": "private"},
    )
    assert create_ps.status_code == 200, create_ps.text
    set_id = create_ps.json()["id"]

    pre_p = await client.post(
        f"/api/problem-sets/{set_id}/problems",
        json={
            "question_type": "mc",
            "question": "TCP 使用几次握手建立连接？",
            "options": {"A": "2次", "B": "3次", "C": "4次", "D": "5次"},
            "correct_answer": "B",
        },
    )
    assert pre_p.status_code == 200
    existing_q1_id = pre_p.json()["id"]

    # 2. 使用纯文本粘贴创建 multi_paper 任务（2022 卷 + 2022 答案；2023 卷 + 2023 答案；关闭 LLM 用规则解析）
    q_2022 = (
        "1. TCP 使用几次握手建立连接？\nA. 2次\nB. 3次\nC. 4次\nD. 5次\n\n"
        "2. 2022专属题：HTTP 默认端口是？\nA. 80\nB. 443\nC. 21\nD. 22\n"
    )
    a_2022 = "1. B\n2. A\n"
    q_2023 = (
        "1. TCP 使用几次握手建立连接？\nA. 2次\nB. 3次\nC. 4次\nD. 5次\n\n"
        "2. 2023专属题：HTTPS 默认端口是？\nA. 80\nB. 443\nC. 21\nD. 22\n"
    )
    a_2023 = "1. B\n2. B\n"

    async with sf() as db:
        job = await create_unified_import_job(
            db,
            user_id=author.id,
            user=author,
            target_problem_set_id=uuid.UUID(set_id),
            sources=[],
            inline_texts=[
                {"title": "2022_questions", "content": q_2022, "role": "questions", "paper_group_id": "g2022"},
                {"title": "2022_answers", "content": a_2022, "role": "answers", "paper_group_id": "g2022"},
                {"title": "2023_questions", "content": q_2023, "role": "questions", "paper_group_id": "g2023"},
                {"title": "2023_answers", "content": a_2023, "role": "answers", "paper_group_id": "g2023"},
            ],
            options={
                "import_mode": "multi_paper",
                "paper_groups": [
                    {"group_id": "g2022", "title": "2022年计网真题", "paper_kind": "past_exam", "year": 2022, "duration_minutes": 120},
                    {"group_id": "g2023", "title": "2023年计网真题", "paper_kind": "mock", "year": 2023, "duration_minutes": 100},
                ],
                "use_llm_parser": False,
                "extract_outline": False,
                "extract_problems": True,
                "extract_answers": True,
                "skip_duplicates": True,
            },
            session_factory=sf,
        )
        # 临时粘贴文本源不应出现在 list_uploaded_sources 中
        listed = await list_uploaded_sources(db, user_id=author.id, course_id=None)
        assert listed == []

    job_id = job["job_id"]
    ready = await _wait_job_ready(client, job_id)
    assert ready["status"] == "ready_for_review", f"status={ready['status']} error={ready.get('error')}"
    # 验证隔离匹配：2022 Q2 答案应为 A，2023 Q2 答案应为 B（绝不串卷）
    by_q = {p["question"]: p for p in ready["problem_previews"]}
    assert by_q["2022专属题：HTTP 默认端口是？"]["correct_answer"] == "A"
    assert by_q["2023专属题：HTTPS 默认端口是？"]["correct_answer"] == "B"
    # 预置题在套卷模式下绝不被预去重吞掉
    assert ready["problem_count"] == 4

    # 3. 应用入库成 2 套卷，且共享 Q1 复用 existing_q1_id
    apply_res = await client.post(
        f"/api/import-center/jobs/{job_id}/apply",
        json={
            "target_mode": "existing_set",
            "target_problem_set_id": set_id,
            "import_mode": "multi_paper",
        },
    )
    assert apply_res.status_code == 200, apply_res.text
    applied = apply_res.json()["apply_result"]
    # 仅新建 2 道新题（2022 Q2 + 2023 Q2），共享 Q1 复用已有题
    assert applied["problems_created"] == 2
    assert len(applied["created_paper_sections"]) == 2

    detail = (await client.get(f"/api/problem-sets/{set_id}")).json()
    assert detail["problem_count"] == 3  # 1 预置 + 2 新建
    papers = [s for s in detail["sections"] if s["section_type"] == "paper"]
    assert len(papers) == 2
    for p_sec in papers:
        cfg = p_sec["paper_config"]
        pids = [pid for sec in cfg["sections"] for pid in sec["problem_ids"]]
        assert len(pids) == 2
        assert existing_q1_id in pids
        assert p_sec["paper_shield"]["effective_shield"] is True

    # 4. 课程默认题库目标成卷 + target_content_node_id 兜底归章
    async with sf() as db:
        course = Course(id=uuid.uuid4(), user_id=author.id, name="计网课程")
        db.add(course)
        await db.flush()
        node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="第三章 网络层",
            level=0,
            order_index=0,
            content="content",
        )
        db.add(node)
        await db.commit()
        course_id = course.id
        node_id = node.id

        c_job = await create_unified_import_job(
            db,
            user_id=author.id,
            user=author,
            course_id=course_id,
            sources=[],
            inline_texts=[
                {
                    "title": "随堂练习卷",
                    "content": "1. IPv4 地址长度为多少位？\nA. 16\nB. 32\nC. 64\nD. 128\n答案：B\n",
                    "role": "mixed",
                }
            ],
            options={
                "import_mode": "single_paper",
                "paper_groups": [
                    {"group_id": "single", "title": "网络层随堂测验卷", "paper_kind": "practice", "duration_minutes": 30}
                ],
                "use_llm_parser": False,
                "extract_outline": False,
            },
            session_factory=sf,
        )

    c_ready = await _wait_job_ready(client, c_job["job_id"])
    assert c_ready["status"] == "ready_for_review", c_ready

    c_apply = await client.post(
        f"/api/import-center/jobs/{c_job['job_id']}/apply",
        json={
            "target_mode": "course_default",
            "target_content_node_id": str(node_id),
            "import_mode": "single_paper",
        },
    )
    assert c_apply.status_code == 200, c_apply.text
    c_res = c_apply.json()["apply_result"]
    assert len(c_res["created_course_papers"]) == 1
    assert c_res["created_course_papers"][0]["paper_kind"] == "practice"
    assert c_res["created_course_papers"][0]["exam_shield"] is False

    async with sf() as db:
        c_probs = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.course_id == course_id))
        ).scalars().all()
        assert len(c_probs) == 1
        assert c_probs[0].content_node_id == node_id


@pytest.mark.asyncio
async def test_r9_pull_upstream_diff_errata_tombstones_and_degradation(v0480_env):
    client: AsyncClient = v0480_env["client"]
    sf = v0480_env["session_factory"]
    author: User = v0480_env["author"]
    learner: User = v0480_env["learner"]
    set_user = v0480_env["set_user"]

    # 1. Author 创建公开源题集：2 章 + 3 题
    src_res = await client.post(
        "/api/problem-sets",
        json={"title": "OS 权威题库", "organization_mode": "workbook", "visibility": "internal_public"},
    )
    assert src_res.status_code == 200
    src_id = src_res.json()["id"]

    ch1 = (await client.post(f"/api/problem-sets/{src_id}/sections", json={"title": "第一章 进程", "section_type": "chapter"})).json()["id"]
    ch2 = (await client.post(f"/api/problem-sets/{src_id}/sections", json={"title": "第二章 内存", "section_type": "chapter"})).json()["id"]

    p1 = (await client.post(f"/api/problem-sets/{src_id}/problems", json={"question_type": "mc", "question": "Q1 原始题干", "options": {"A": "1", "B": "2"}, "correct_answer": "A", "section_id": ch1})).json()["id"]
    p2 = (await client.post(f"/api/problem-sets/{src_id}/problems", json={"question_type": "mc", "question": "Q2 原始题干", "options": {"A": "1", "B": "2"}, "correct_answer": "A", "section_id": ch1})).json()["id"]
    p3 = (await client.post(f"/api/problem-sets/{src_id}/problems", json={"question_type": "mc", "question": "Q3 将被本地删除", "options": {"A": "1", "B": "2"}, "correct_answer": "A", "section_id": ch2})).json()["id"]

    # 2. Learner Fork 源题集
    set_user(learner)
    fork_res = await client.post(f"/api/problem-sets/{src_id}/fork", json={})
    assert fork_res.status_code == 200
    fork_id = fork_res.json()["problem_set_id"]

    fork_detail = (await client.get(f"/api/problem-sets/{fork_id}")).json()
    assert fork_detail["forked_from_id"] == src_id
    assert fork_detail["has_upstream_lineage"] is True

    # Learner 本地修改 Q2、删除 Q3、删除第二章
    fork_probs = (await client.get(f"/api/problem-sets/{fork_id}/problems")).json()["items"]
    by_q = {p["question"]: p for p in fork_probs}
    local_p2_id = by_q["Q2 原始题干"]["id"]
    local_p3_id = by_q["Q3 将被本地删除"]["id"]
    local_ch2_id = next(s["id"] for s in fork_detail["sections"] if s["title"] == "第二章 内存")

    assert (await client.patch(f"/api/problem-sets/{fork_id}/problems/{local_p2_id}", json={"question": "Q2 本地自定义改写"})).status_code == 200
    assert (await client.delete(f"/api/problem-sets/{fork_id}/problems/{local_p3_id}")).status_code == 200
    assert (await client.delete(f"/api/problem-sets/{fork_id}/sections/{local_ch2_id}")).status_code == 200

    # 3. Author 在上游勘误 Q1 & Q2，新增第三章 + 新题 Q4 + 在已删第二章下新增 Q5 + 新套卷包含 Q1 和 Q4
    set_user(author)
    assert (await client.patch(f"/api/problem-sets/{src_id}/problems/{p1}", json={"correct_answer": "B", "explanation": "上游勘误为 B"})).status_code == 200
    assert (await client.patch(f"/api/problem-sets/{src_id}/problems/{p2}", json={"correct_answer": "B", "explanation": "上游勘误为 B"})).status_code == 200
    ch3 = (await client.post(f"/api/problem-sets/{src_id}/sections", json={"title": "第三章 文件系统", "section_type": "chapter"})).json()["id"]
    p4 = (await client.post(f"/api/problem-sets/{src_id}/problems", json={"question_type": "mc", "question": "Q4 上游新增题", "options": {"A": "x", "B": "y"}, "correct_answer": "A", "section_id": ch3})).json()["id"]
    await client.post(f"/api/problem-sets/{src_id}/problems", json={"question_type": "mc", "question": "Q5 已删章节下新题", "options": {"A": "x", "B": "y"}, "correct_answer": "A", "section_id": ch2})
    await client.post(
        f"/api/problem-sets/{src_id}/sections",
        json={
            "title": "上游新增模拟卷",
            "section_type": "paper",
            "paper_config": {
                "duration_minutes": 60,
                "paper_kind": "mock",
                "sections": [{"title": "单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [p1, p4]}],
            },
        },
    )

    # 4. Learner 检查 upstream-diff
    set_user(learner)
    diff = (await client.get(f"/api/problem-sets/{fork_id}/upstream-diff")).json()
    assert diff["status"] == "updates_available"
    assert diff["summary"]["new_section_count"] == 2  # 第三章 + 新模拟卷（不复活第二章）
    assert diff["summary"]["new_problem_count"] == 1  # 仅 Q4（不复活 Q3 也不拉已删第二章下的 Q5）
    assert diff["summary"]["errata_safe_count"] == 1  # 仅 Q1
    assert diff["summary"]["errata_skipped_count"] == 1  # Q2 本地已改被跳过

    # 5. 执行 pull-upstream 并验证结果与幂等性
    pull1 = (await client.post(f"/api/problem-sets/{fork_id}/pull-upstream", json={})).json()
    assert pull1["status"] == "synced"
    assert pull1["sections_pulled"] == 2
    assert pull1["problems_pulled"] == 1
    assert pull1["errata_applied"] == 1
    assert pull1["errata_skipped_local_modified"] == 1

    # 二次拉取应完全幂等
    pull2 = (await client.post(f"/api/problem-sets/{fork_id}/pull-upstream", json={})).json()
    assert pull2["sections_pulled"] == 0
    assert pull2["problems_pulled"] == 0
    assert pull2["errata_applied"] == 0

    # 验证本地题库内容：Q1 已更新、Q2 保持本地改写、Q3/Q5 不存在、新套卷引用的是本地 Q1 & Q4
    after_detail = (await client.get(f"/api/problem-sets/{fork_id}")).json()
    after_probs = (await client.get(f"/api/problem-sets/{fork_id}/problems?include_exam_protected=true")).json()["items"]
    questions = {p["question"]: p for p in after_probs}
    assert "Q4 上游新增题" in questions
    assert "Q2 本地自定义改写" in questions
    assert "Q3 将被本地删除" not in questions
    assert "Q5 已删章节下新题" not in questions

    pulled_paper = next(s for s in after_detail["sections"] if s["title"] == "上游新增模拟卷")
    paper_pids = pulled_paper["paper_config"]["sections"][0]["problem_ids"]
    assert len(paper_pids) == 2
    assert set(paper_pids) == {questions["Q1 原始题干"]["id"], questions["Q4 上游新增题"]["id"]}

    # 6. 上游改为私有 -> upstream_unavailable
    set_user(author)
    assert (await client.patch(f"/api/problem-sets/{src_id}", json={"visibility": "private"})).status_code == 200
    set_user(learner)
    unavail = (await client.get(f"/api/problem-sets/{fork_id}/upstream-diff")).json()
    assert unavail["status"] == "upstream_unavailable"

    # 7. 历史旧 Fork（有 forked_from_id 但无 upstream_sync）-> legacy_fork_no_lineage
    async with sf() as db:
        ps_row = await db.get(ProblemSet, uuid.UUID(fork_id))
        assert ps_row is not None
        ps_row.metadata_ = {"forked_from_id": src_id, "forked_from_title": "OS 权威题库"}
        flag_modified(ps_row, "metadata_")
        await db.commit()
    legacy = (await client.get(f"/api/problem-sets/{fork_id}/upstream-diff")).json()
    assert legacy["status"] == "legacy_fork_no_lineage"


@pytest.mark.asyncio
async def test_m3_sections_reorder_cycle_and_paper_guard(v0480_env):
    client: AsyncClient = v0480_env["client"]

    set_id = (await client.post("/api/problem-sets", json={"title": "章节树测试集"})).json()["id"]
    s1 = (await client.post(f"/api/problem-sets/{set_id}/sections", json={"title": "Ch1", "section_type": "chapter"})).json()["id"]
    s2 = (await client.post(f"/api/problem-sets/{set_id}/sections", json={"title": "Ch2", "section_type": "chapter"})).json()["id"]
    p_sec = (await client.post(f"/api/problem-sets/{set_id}/sections", json={"title": "Paper1", "section_type": "paper"})).json()["id"]

    # 正常重排：s2 挂到 s1 下且调整 order_index
    ok = await client.put(
        f"/api/problem-sets/{set_id}/sections/reorder",
        json={"items": [{"id": s1, "parent_id": None, "order_index": 0}, {"id": s2, "parent_id": s1, "order_index": 1}]},
    )
    assert ok.status_code == 200, ok.text
    sec_map = {s["id"]: s for s in ok.json()}
    assert sec_map[s2]["parent_id"] == s1

    # 局部更新形成跨层级环路（s1.parent = s2，而库里 s2.parent = s1）-> 422
    cyc = await client.put(
        f"/api/problem-sets/{set_id}/sections/reorder",
        json={"items": [{"id": s1, "parent_id": s2, "order_index": 0}]},
    )
    assert cyc.status_code == 422

    # 套卷不可设父级或作为父级 -> 422
    bad_paper = await client.put(
        f"/api/problem-sets/{set_id}/sections/reorder",
        json={"items": [{"id": p_sec, "parent_id": s1, "order_index": 2}]},
    )
    assert bad_paper.status_code == 422


@pytest.mark.asyncio
async def test_m4_cross_set_dedupe_and_workshop_sorting(v0480_env):
    client: AsyncClient = v0480_env["client"]
    sf = v0480_env["session_factory"]
    author: User = v0480_env["author"]

    s_a = (await client.post("/api/problem-sets", json={"title": "高热度小集", "visibility": "guest_public"})).json()["id"]
    s_b = (await client.post("/api/problem-sets", json={"title": "低热度大集", "visibility": "guest_public"})).json()["id"]

    # s_a 有 1 道题，s_b 有 3 道题（含 1 道与 s_a 题干+选项完全相同的重复题）
    await client.post(f"/api/problem-sets/{s_a}/problems", json={"question_type": "mc", "question": "重复题：1+1=?", "options": {"A": "2", "B": "3"}, "correct_answer": "A"})
    await client.post(f"/api/problem-sets/{s_b}/problems", json={"question_type": "mc", "question": "重复题：1+1=?", "options": {"A": "2", "B": "3"}, "correct_answer": "A"})
    await client.post(f"/api/problem-sets/{s_b}/problems", json={"question_type": "mc", "question": "独有题 2", "options": {"A": "1", "B": "2"}, "correct_answer": "A"})
    await client.post(f"/api/problem-sets/{s_b}/problems", json={"question_type": "mc", "question": "独有题 3", "options": {"A": "1", "B": "2"}, "correct_answer": "B"})

    async with sf() as db:
        c1 = Course(id=uuid.uuid4(), user_id=author.id, name="课程1")
        c2 = Course(id=uuid.uuid4(), user_id=author.id, name="课程2")
        db.add_all([c1, c2])
        await db.flush()
        await mount_problem_set_to_course(db, course_id=c1.id, problem_set_id=uuid.UUID(s_a), user=author)
        await mount_problem_set_to_course(db, course_id=c2.id, problem_set_id=uuid.UUID(s_a), user=author)
        await mount_problem_set_to_course(db, course_id=c1.id, problem_set_id=uuid.UUID(s_b), user=author)
        await db.commit()

        # 跨册刷题去重：c1 挂载了 s_a(1题) + s_b(3题，含1重) -> 去重后应为 3 题
        pset = await build_question_bank_practice_set(
            db, user_id=author.id, course_id=c1.id, dedupe_across_sets=True, limit=20
        )
        assert pset["total_matched"] == 3
        pset_raw = await build_question_bank_practice_set(
            db, user_id=author.id, course_id=c1.id, dedupe_across_sets=False, limit=20
        )
        assert pset_raw["total_matched"] == 4

    # 工坊按 popular 排序：s_a (total_mount_count=2) 排在 s_b (1) 之前
    pop = (await client.get("/api/problem-sets?scope=discover&sort_by=popular")).json()["items"]
    assert [it["id"] for it in pop[:2]] == [s_a, s_b]
    assert pop[0]["total_mount_count"] == 2

    # 工坊按 problems 排序：s_b (3题) 排在 s_a (1题) 之前
    by_p = (await client.get("/api/problem-sets?scope=discover&sort_by=problems")).json()["items"]
    assert [it["id"] for it in by_p[:2]] == [s_b, s_a]
