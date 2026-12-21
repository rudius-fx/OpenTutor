"""v0.17.0 后端端到端测试：出处标签、试卷模板、试卷库（批量生成/整卷导入/手动拼卷/导出）与仿真考场调分。"""

from __future__ import annotations

import json
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from main import app
from models.course import Course
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.dependency import get_current_user
from services.practice.annotation import build_practice_problem
from services.practice.exam_papers import generate_papers_from_template


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def api_client(db_session: AsyncSession):
    user = User(id=uuid.uuid4(), name="Paper Tester", email="paper@test.local")
    db_session.add(user)
    await db_session.commit()

    async def _override_db():
        yield db_session

    async def _override_user():
        return user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _seed_course(db_session: AsyncSession) -> tuple[User, Course]:
    user = (await db_session.execute(select(User).limit(1))).scalar_one()
    course = Course(id=uuid.uuid4(), user_id=user.id, name="408 OS & C", metadata_={})
    db_session.add(course)
    await db_session.commit()
    return user, course


@pytest.mark.asyncio
async def test_source_labels_crud_filter_and_single_problem_registration(api_client, db_session):
    """出处标签下拉目录：新建、题库筛选、单题编辑自动登记、导入透传。"""
    _, course = await _seed_course(db_session)

    # 1. 新建出处标签
    r_new = await api_client.post(
        f"/api/question-bank/{course.id}/source-labels",
        json={"label": "  2026年 408真题  "},
    )
    assert r_new.status_code == 200
    assert r_new.json()["label"] == "2026年 408真题"
    assert r_new.json()["created"] is True

    # 幂等重复新建
    r_dup = await api_client.post(
        f"/api/question-bank/{course.id}/source-labels",
        json={"label": "2026年 408真题"},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["created"] is False

    # 2. 导入带 source_label 的真题
    r_imp = await api_client.post(
        "/api/quiz/import",
        json={
            "course_id": str(course.id),
            "source_priority": "past_exam",
            "source_label": "2025年408真题",
            "check_coverage": False,
            "auto_complete_solutions": False,
            "items": [
                {
                    "question_type": "mc",
                    "question": "Which scheduling algorithm prevents starvation?",
                    "options": {"A": "Aging", "B": "SJF", "C": "LIFO", "D": "None"},
                    "correct_answer": "A",
                    "explanation": "Aging increases priority over time.",
                }
            ],
        },
    )
    assert r_imp.status_code == 200
    pid = r_imp.json()["problems"][0]["id"]
    assert r_imp.json()["problems"][0]["source_label"] == "2025年408真题"

    # 3. 题库按 source_label 筛选
    r_bank = await api_client.get(
        f"/api/question-bank/{course.id}",
        params={"source_label": "2025年408真题"},
    )
    assert r_bank.status_code == 200
    assert r_bank.json()["total"] == 1
    assert r_bank.json()["items"][0]["source_label"] == "2025年408真题"

    # 4. 单题编辑更换为新出处标签，自动登记到课程目录
    r_patch = await api_client.patch(
        f"/api/quiz/problems/{pid}",
        json={"source_label": "2024年期末模拟"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["source_label"] == "2024年期末模拟"

    r_labels = await api_client.get(f"/api/question-bank/{course.id}/source-labels")
    assert r_labels.status_code == 200
    label_map = {it["label"]: it["count"] for it in r_labels.json()["labels"]}
    assert "2026年 408真题" in label_map
    assert "2025年408真题" in label_map
    assert label_map["2024年期末模拟"] == 1


@pytest.mark.asyncio
async def test_template_crud_and_batch_parallel_paper_generation_strategies(api_client, db_session):
    """试卷模板 CRUD + 两层大题校验 + 批量生成 2 套平行卷（mark_gap / allow_reuse / ai_fill）。"""
    user, course = await _seed_course(db_session)
    kn = KnowledgeNode(
        id=uuid.uuid4(),
        course_id=course.id,
        name="Virtual Memory",
        canonical_name="virtual memory",
    )
    db_session.add(kn)

    # 放入 3 道单选（2 道考 Virtual Memory，1 道无概念）
    probs = [
        build_practice_problem(
            course_id=course.id,
            content_node_id=None,
            title=f"MC{i}",
            question={
                "question_type": "mc",
                "question": f"Virtual memory MC question {i}?",
                "options": {"A": "optA", "B": "optB", "C": "optC", "D": "optD"},
                "correct_answer": "A",
                "explanation": "exp",
                "difficulty_layer": 2,
            },
            source="imported",
            knowledge_points=["Virtual Memory"] if i < 2 else None,
            extra_metadata={"source_priority": "past_exam", "bank_status": "in_bank"},
        )
        for i in range(3)
    ]
    db_session.add_all(probs)
    await db_session.commit()

    # 1. concept_quotas 超过大题题数 → 422 拦截
    r_bad = await api_client.post(
        f"/api/exams/{course.id}/templates",
        json={
            "title": "Bad Template",
            "sections": [
                {
                    "title": "一、单选题",
                    "question_type": "mc",
                    "count": 2,
                    "points_per_question": 5,
                    "concept_mode": "quotas",
                    "concept_quotas": [{"concept_id": str(kn.id), "count": 3}],
                }
            ],
        },
    )
    assert r_bad.status_code == 422

    # 2. 创建合法模板（每套需 2 道单选，其中 1 道必考 Virtual Memory，每题 5 分 = 10 分）
    r_tpl = await api_client.post(
        f"/api/exams/{course.id}/templates",
        json={
            "title": "408 迷你模拟模板",
            "duration_minutes": 60,
            "sections": [
                {
                    "title": "一、单选题",
                    "question_type": "mc",
                    "count": 2,
                    "points_per_question": 5,
                    "concept_mode": "quotas",
                    "concept_quotas": [{"concept_id": str(kn.id), "count": 1}],
                }
            ],
        },
    )
    assert r_tpl.status_code == 200
    tpl = r_tpl.json()
    assert tpl["total_questions"] == 2
    assert tpl["total_points"] == 10.0

    # 3. 策略 1（mark_gap）：生成 2 套平行卷，库里只有 3 题 → 第 1 套满 2 题，第 2 套 1 题 + 缺口 1，且跨套无重题
    r_gap = await api_client.post(
        f"/api/exams/{course.id}/papers/generate",
        json={
            "template_id": tpl["id"],
            "count": 2,
            "title_prefix": "模拟卷A",
            "shortage_strategy": "mark_gap",
        },
    )
    assert r_gap.status_code == 200
    papers_gap = r_gap.json()["papers"]
    assert len(papers_gap) == 2
    assert papers_gap[0]["total_questions"] == 2 and papers_gap[0]["gap_total"] == 0
    assert papers_gap[1]["total_questions"] == 1 and papers_gap[1]["gap_total"] == 1

    # 核验跨套不重题
    d0 = (await api_client.get(f"/api/exams/papers/{papers_gap[0]['id']}")).json()
    d1 = (await api_client.get(f"/api/exams/papers/{papers_gap[1]['id']}")).json()
    set0 = set(d0["sections"][0]["problem_ids"])
    set1 = set(d1["sections"][0]["problem_ids"])
    assert set0.isdisjoint(set1)

    # 4. 策略 3（allow_reuse）：允许跨套复用 → 2 套均满 2 题、0 缺口
    r_reuse = await api_client.post(
        f"/api/exams/{course.id}/papers/generate",
        json={
            "template_id": tpl["id"],
            "count": 2,
            "shortage_strategy": "allow_reuse",
        },
    )
    assert r_reuse.status_code == 200
    assert all(p["total_questions"] == 2 and p["gap_total"] == 0 for p in r_reuse.json()["papers"])

    # 5. 策略 2（ai_fill）：Mock LLM 补齐缺口，生成的 AI 题直接 bank_status='in_bank'
    class _StubLlm:
        async def extract(self, _sys, _prompt):
            return (
                json.dumps(
                    [
                        {
                            "question_type": "mc",
                            "question": "AI generated virtual memory page table question?",
                            "options": {"A": "a1", "B": "b2", "C": "c3", "D": "d4"},
                            "correct_answer": "B",
                            "explanation": "AI explanation",
                            "difficulty_layer": 2,
                        }
                    ]
                ),
                None,
            )

    await db_session.refresh(course)
    out_ai = await generate_papers_from_template(
        db_session,
        user_id=user.id,
        course=course,
        template_id=uuid.UUID(tpl["id"]),
        count=2,
        shortage_strategy="ai_fill",
        llm_client=_StubLlm(),
    )
    await db_session.commit()
    assert out_ai["generated_ai_problems"] == 1
    assert all(p["gap_total"] == 0 for p in out_ai["papers"])


@pytest.mark.asyncio
async def test_paper_import_start_anti_leak_free_response_manual_scoring_and_export(api_client, db_session):
    """整卷导入（含重复题找回与 free_response）→ 开考防泄题与导出 409 → 交卷 → 手动调分 → Markdown 导出。"""
    user, course = await _seed_course(db_session)

    # 预先放 1 道重复题，检验整卷导入能找回并保持完整题序
    existing_mc = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Existing MC",
        question={
            "question_type": "mc",
            "question": "What is the time complexity of binary search?",
            "options": {"A": "O(log n)", "B": "O(n)", "C": "O(1)", "D": "O(n^2)"},
            "correct_answer": "A",
            "explanation": "Halves the search interval.",
            "difficulty_layer": 1,
        },
        source="imported",
        extra_metadata={"source_priority": "past_exam", "bank_status": "in_bank"},
    )
    db_session.add(existing_mc)
    await db_session.commit()

    # 1. 整卷导入（JSON：含 1 道已存在单选 + 1 道 free_response 解答题）
    raw_json = json.dumps(
        [
            {
                "question_type": "mc",
                "question": "What is the time complexity of binary search?",
                "options": {"A": "O(log n)", "B": "O(n)", "C": "O(1)", "D": "O(n^2)"},
                "correct_answer": "A",
                "explanation": "Halves the search interval.",
            },
            {
                "question_type": "free_response",
                "question": "Derive the amortized cost of dynamic array doubling.",
                "correct_answer": "O(1) amortized via potential method.",
                "explanation": "Use potential function 2*size - capacity.",
            },
        ]
    )
    r_imp = await api_client.post(
        f"/api/exams/{course.id}/papers/import",
        json={
            "title": "2026年数据结构真题",
            "raw_text": raw_json,
            "input_format": "json",
            "duration_minutes": 90,
            "source_priority": "past_exam",
            "section_points_by_type": {"mc": 4.0, "free_response": 10.0},
            "use_llm_parser": False,
            "auto_complete_solutions": False,
        },
    )
    assert r_imp.status_code == 200
    paper = r_imp.json()
    assert paper["total_questions"] == 2
    assert paper["total_points"] == 14.0
    assert len(paper["sections"]) == 2
    assert paper["source_label"] == "2026年数据结构真题"

    # 2. 基于试卷开考（放开 free_response + 严禁泄露答案解析）
    r_start = await api_client.post(
        f"/api/exams/papers/{paper['id']}/start",
        json={"replace_active_exam": False},
    )
    assert r_start.status_code == 200
    active = r_start.json()
    assert active["paper_title"] == "2026年数据结构真题"
    assert active["total_points"] == 14.0
    assert len(active["sections"]) == 2
    assert active["total_count"] == 2
    for it in active["items"]:
        assert "correct_answer" not in it
        assert "explanation" not in it

    # D23 防泄题：考中尝试导出含答案 Markdown → 409 拦截；纯试题版允许
    r_exp_block = await api_client.get(
        f"/api/exams/papers/{paper['id']}/export",
        params={"include_answers": True},
    )
    assert r_exp_block.status_code == 409

    r_exp_q = await api_client.get(
        f"/api/exams/papers/{paper['id']}/export",
        params={"include_answers": False},
    )
    assert r_exp_q.status_code == 200
    assert "参考答案与解析" not in r_exp_q.json()["markdown"]
    assert "O(log n)" in r_exp_q.json()["markdown"]

    # 3. 整卷交卷：单选答对（得 4 分），解答题作答（默认 0 分 + needs_manual_grading=True）
    fr_pid = next(it["problem_id"] for it in active["items"] if it["question_type"] == "short_answer")
    mc_pid = next(it["problem_id"] for it in active["items"] if it["question_type"] == "mc")

    r_sub = await api_client.post(
        f"/api/exams/rounds/{active['id']}/submit",
        json={
            "answers": [
                {"problem_id": mc_pid, "user_answer": "A"},
                {"problem_id": fr_pid, "user_answer": "By accounting method, each push pays 3 tokens."},
            ]
        },
    )
    assert r_sub.status_code == 200
    rep = r_sub.json()
    assert rep["total_points"] == 14.0
    assert rep["earned_points"] == 4.0
    fr_item = next(it for it in rep["items"] if it["problem_id"] == fr_pid)
    assert fr_item["needs_manual_grading"] is True
    assert fr_item["earned_points"] == 0.0

    # v0.38.0：manual 模式交卷绝不污染 FSRS（不应提前建 ProblemSRS），调分后同样不改写 FSRS
    srs_before = (
        await db_session.execute(
            select(ProblemSRS).where(
                ProblemSRS.user_id == user.id,
                ProblemSRS.problem_id == uuid.UUID(fr_pid),
            )
        )
    ).scalar_one_or_none()
    assert srs_before is None

    # 4. 主观题手动调分：给解答题 8.5 分 → 总分立刻重算为 12.5 / 14.0
    r_ov = await api_client.patch(
        f"/api/exams/rounds/{active['id']}/scores",
        json={"overrides": [{"problem_id": fr_pid, "earned_points": 8.5}]},
    )
    assert r_ov.status_code == 200
    rep2 = r_ov.json()
    assert rep2["earned_points"] == 12.5
    fr_item2 = next(it for it in rep2["items"] if it["problem_id"] == fr_pid)
    assert fr_item2["is_score_overridden"] is True
    assert fr_item2["needs_manual_grading"] is False
    assert fr_item2["earned_points"] == 8.5

    # 超出满分调分 → 422
    r_bad_ov = await api_client.patch(
        f"/api/exams/rounds/{active['id']}/scores",
        json={"overrides": [{"problem_id": fr_pid, "earned_points": 15.0}]},
    )
    assert r_bad_ov.status_code == 422

    # 核验 FSRS 未被调分改写
    srs_after = (
        await db_session.execute(
            select(ProblemSRS).where(
                ProblemSRS.user_id == user.id,
                ProblemSRS.problem_id == uuid.UUID(fr_pid),
            )
        )
    ).scalar_one_or_none()
    assert srs_after is None

    # 5. 往次记录包含总分与得分，且交卷后可正常导出含解析 Markdown
    r_hist = await api_client.get(f"/api/exams/{course.id}/history")
    assert r_hist.status_code == 200
    assert r_hist.json()[0]["paper_title"] == "2026年数据结构真题"
    assert r_hist.json()[0]["total_points"] == 14.0
    assert r_hist.json()[0]["earned_points"] == 12.5

    r_exp_full = await api_client.get(
        f"/api/exams/papers/{paper['id']}/export",
        params={"include_answers": True},
    )
    assert r_exp_full.status_code == 200
    assert "参考答案与解析" in r_exp_full.json()["markdown"]
    assert "potential method" in r_exp_full.json()["markdown"]
