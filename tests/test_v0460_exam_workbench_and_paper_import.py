"""v0.46.0 双栏可视化组卷工作台、另存真题集与真题集整卷导入端到端测试。"""

from __future__ import annotations

import json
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
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_set import CourseProblemSet, ProblemSet, ProblemSetSection
from models.quiz_round import QuizRound
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-v0460-test-secret-key-32bytes"  # pragma: allowlist secret
ADMIN_EMAIL = "admin46@example.com"
ADMIN_PASS = "admin-pass-460!"  # pragma: allowlist secret
LEARNER_EMAIL = "learner46@example.com"
LEARNER_PASS = "learner-pass-460!"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'v0460.db').as_posix()}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with sf() as db:
            yield db

    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=60,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/api/auth/register",
                json={"email": ADMIN_EMAIL, "password": ADMIN_PASS, "name": "Admin46"},
            )
            assert r.status_code == 201, r.text
            admin_id = uuid.UUID(r.json()["id"])
            login_a = await client.post(
                "/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASS}
            )
            admin_h = {"Authorization": f"Bearer {login_a.json()['access_token']}"}

            await client.put(
                "/api/admin/registration-settings",
                json={"registration_mode": "open"},
                headers=admin_h,
            )
            await client.put("/api/auth/guest-settings", json={"enabled": True}, headers=admin_h)

            r_u = await client.post(
                "/api/auth/register",
                json={"email": LEARNER_EMAIL, "password": LEARNER_PASS, "name": "Learner46"},
            )
            assert r_u.status_code == 201, r_u.text
            learner_id = uuid.UUID(r_u.json()["id"])
            login_u = await client.post(
                "/api/auth/login", json={"email": LEARNER_EMAIL, "password": LEARNER_PASS}
            )
            learner_h = {"Authorization": f"Bearer {login_u.json()['access_token']}"}

            g_login = await client.post("/api/auth/guest")
            assert g_login.status_code == 200, g_login.text
            guest_h = {"Authorization": f"Bearer {g_login.json()['access_token']}"}

            yield SimpleNamespace(
                client=client,
                sf=sf,
                admin_id=admin_id,
                learner_id=learner_id,
                admin_h=admin_h,
                learner_h=learner_h,
                guest_h=guest_h,
            )
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _create_course_with_default_set(sf, owner_id: uuid.UUID, name: str) -> tuple[uuid.UUID, uuid.UUID]:
    async with sf() as db:
        course = Course(id=uuid.uuid4(), user_id=owner_id, name=name)
        db.add(course)
        await db.flush()
        ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title=f"{name} 默认题库",
            organization_mode="flat",
            visibility="private",
            is_course_default=True,
        )
        db.add(ps)
        await db.flush()
        db.add(
            CourseProblemSet(
                course_id=course.id,
                problem_set_id=ps.id,
                is_default=True,
                sort_order=0,
            )
        )
        await db.commit()
        return course.id, ps.id


@pytest.mark.asyncio
async def test_question_bank_pool_filters_and_section_probe_defense(env):
    """验证课程题池 attempt_status / exam_eligible_only / section_id 子树与套卷筛选及跨题集防探测。"""
    course_id, default_ps_id = await _create_course_with_default_set(
        env.sf, env.admin_id, "计网"
    )

    async with env.sf() as db:
        # 外部挂载练习册（含父子章节）
        wb_set = ProblemSet(
            id=uuid.uuid4(),
            owner_id=env.admin_id,
            title="计网习题册",
            organization_mode="workbook",
            visibility="private",
        )
        db.add(wb_set)
        await db.flush()
        db.add(CourseProblemSet(course_id=course_id, problem_set_id=wb_set.id, is_default=False, sort_order=1))
        sec_parent = ProblemSetSection(
            id=uuid.uuid4(), problem_set_id=wb_set.id, section_type="chapter", title="第一章", order_index=0
        )
        db.add(sec_parent)
        await db.flush()
        sec_child = ProblemSetSection(
            id=uuid.uuid4(),
            problem_set_id=wb_set.id,
            parent_id=sec_parent.id,
            section_type="chapter",
            title="1.1 物理层",
            order_index=1,
        )
        db.add(sec_child)
        await db.flush()

        # 他人未挂载私有题集（防探测目标）
        other_ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=env.learner_id,
            title="他人私有题集",
            organization_mode="workbook",
            visibility="private",
        )
        db.add(other_ps)
        await db.flush()
        other_sec = ProblemSetSection(
            id=uuid.uuid4(), problem_set_id=other_ps.id, section_type="chapter", title="私密章", order_index=0
        )
        db.add(other_sec)
        await db.flush()

        # 5 道题：未做、答对、曾错、staging、缺答案客观题
        p_unans = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            question_type="mc",
            question="未做单选",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            source="imported",
            difficulty_layer=1,
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p_right = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=wb_set.id,
            section_id=sec_child.id,
            question_type="mc",
            question="已答对单选",
            options={"A": "1", "B": "2"},
            correct_answer="B",
            source="imported",
            difficulty_layer=2,
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        p_wrong = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            question_type="mc",
            question="曾错单选",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            source="imported",
            difficulty_layer=2,
            problem_metadata={"bank_status": "in_bank", "source_priority": "mock"},
        )
        p_staging = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            question_type="mc",
            question="AI草稿单选",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            source="generated",
            difficulty_layer=1,
            problem_metadata={"bank_status": "staging", "source_priority": "ai_generated"},
        )
        p_no_ans = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            question_type="mc",
            question="缺答案客观题",
            options={"A": "1", "B": "2"},
            correct_answer=None,
            source="imported",
            difficulty_layer=1,
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        db.add_all([p_unans, p_right, p_wrong, p_staging, p_no_ans])
        await db.flush()

        # 挂载真题集（套卷引用 p_right 之外另建一题不设 section_id 仅放 paper_config）
        pp_set = ProblemSet(
            id=uuid.uuid4(),
            owner_id=env.admin_id,
            title="计网真题集",
            organization_mode="past_papers",
            visibility="private",
        )
        db.add(pp_set)
        await db.flush()
        db.add(CourseProblemSet(course_id=course_id, problem_set_id=pp_set.id, is_default=False, sort_order=2))
        p_paper_ref = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=pp_set.id,
            section_id=None,
            question_type="short_answer",
            question="真题简答",
            correct_answer="参考解答",
            source="imported",
            difficulty_layer=2,
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        db.add(p_paper_ref)
        await db.flush()
        sec_paper = ProblemSetSection(
            id=uuid.uuid4(),
            problem_set_id=pp_set.id,
            section_type="paper",
            title="2025真题",
            order_index=0,
            paper_config={
                "total_points": 10.0,
                "sections": [
                    {
                        "id": "s1",
                        "title": "一、解答题",
                        "question_type": "short_answer",
                        "points_per_question": 10.0,
                        "problem_ids": [str(p_paper_ref.id)],
                    }
                ],
            },
        )
        db.add(sec_paper)
        await db.flush()

        # 作答记录
        db.add_all(
            [
                PracticeResult(
                    id=uuid.uuid4(),
                    problem_id=p_right.id,
                    user_id=env.admin_id,
                    user_answer="B",
                    is_correct=True,
                ),
                PracticeResult(
                    id=uuid.uuid4(),
                    problem_id=p_wrong.id,
                    user_id=env.admin_id,
                    user_answer="B",
                    is_correct=False,
                ),
            ]
        )
        await db.commit()

    # 1. exam_eligible_only=true 应排除 staging 与缺答案客观题
    r_elig = await env.client.get(
        f"/api/question-bank/{course_id}?exam_eligible_only=true&include_staging=true",
        headers=env.admin_h,
    )
    assert r_elig.status_code == 200, r_elig.text
    elig_ids = {item["id"] for item in r_elig.json()["items"]}
    assert str(p_staging.id) not in elig_ids
    assert str(p_no_ans.id) not in elig_ids
    assert {str(p_unans.id), str(p_right.id), str(p_wrong.id), str(p_paper_ref.id)} == elig_ids

    # 2. attempt_status 筛选 + 分页 total
    r_unans = await env.client.get(
        f"/api/question-bank/{course_id}?exam_eligible_only=true&attempt_status=unanswered&limit=1",
        headers=env.admin_h,
    )
    assert r_unans.status_code == 200
    assert r_unans.json()["total"] == 2
    assert len(r_unans.json()["items"]) == 1

    r_wrong = await env.client.get(
        f"/api/question-bank/{course_id}?exam_eligible_only=true&attempt_status=wrong_ever",
        headers=env.admin_h,
    )
    assert r_wrong.status_code == 200
    assert [it["id"] for it in r_wrong.json()["items"]] == [str(p_wrong.id)]

    r_att = await env.client.get(
        f"/api/question-bank/{course_id}?exam_eligible_only=true&attempt_status=attempted",
        headers=env.admin_h,
    )
    assert r_att.status_code == 200
    assert {it["id"] for it in r_att.json()["items"]} == {str(p_right.id), str(p_wrong.id)}

    # 3. section_id 筛选：父章节命中子章节题目
    r_parent = await env.client.get(
        f"/api/question-bank/{course_id}?section_id={sec_parent.id}",
        headers=env.admin_h,
    )
    assert r_parent.status_code == 200
    assert [it["id"] for it in r_parent.json()["items"]] == [str(p_right.id)]

    # 4. section_id 筛选：套卷 paper_config 引用题（v0.47.0 R5 默认保护未考套卷题，需显式 include_exam_protected=true 查看）
    r_paper_sec_hidden = await env.client.get(
        f"/api/question-bank/{course_id}?section_id={sec_paper.id}",
        headers=env.admin_h,
    )
    assert r_paper_sec_hidden.status_code == 200
    assert r_paper_sec_hidden.json()["exam_protected_hidden_count"] == 1
    r_paper_sec = await env.client.get(
        f"/api/question-bank/{course_id}?section_id={sec_paper.id}&include_exam_protected=true",
        headers=env.admin_h,
    )
    assert r_paper_sec.status_code == 200
    assert [it["id"] for it in r_paper_sec.json()["items"]] == [str(p_paper_ref.id)]

    # 5. 他人未挂载私有 section_id 统一返回 200 空列表（防侧信道探测）
    r_probe = await env.client.get(
        f"/api/question-bank/{course_id}?section_id={other_sec.id}",
        headers=env.admin_h,
    )
    assert r_probe.status_code == 200
    assert r_probe.json()["total"] == 0
    assert r_probe.json()["items"] == []


@pytest.mark.asyncio
async def test_workbench_autofill_cross_sets_template_quotas_and_zero_write(env):
    """验证工作台智能补齐：跨挂载题集、章节子树过滤、模板 quotas 配额扣减与封顶、跨课模板 404、零落库、D23 零答案。"""
    course_id, default_ps_id = await _create_course_with_default_set(env.sf, env.admin_id, "操作系统")
    other_course_id, _ = await _create_course_with_default_set(env.sf, env.admin_id, "离散数学")

    async with env.sf() as db:
        ch1 = CourseContentTree(id=uuid.uuid4(), course_id=course_id, title="进程管理", order_index=0)
        db.add(ch1)
        await db.flush()
        ch1_sub = CourseContentTree(
            id=uuid.uuid4(), course_id=course_id, parent_id=ch1.id, title="死锁", order_index=1
        )
        db.add(ch1_sub)
        await db.flush()

        kn_deadlock = KnowledgeNode(
            id=uuid.uuid4(),
            course_id=course_id,
            content_node_id=ch1_sub.id,
            name="死锁",
            canonical_name="死锁",
        )
        kn_sched = KnowledgeNode(
            id=uuid.uuid4(),
            course_id=course_id,
            content_node_id=ch1.id,
            name="调度",
            canonical_name="调度",
        )
        db.add_all([kn_deadlock, kn_sched])
        await db.flush()

        ext_set = ProblemSet(
            id=uuid.uuid4(),
            owner_id=env.admin_id,
            title="OS扩展题库",
            organization_mode="flat",
            visibility="private",
        )
        db.add(ext_set)
        await db.flush()
        db.add(CourseProblemSet(course_id=course_id, problem_set_id=ext_set.id, is_default=False, sort_order=1))

        # 3 道死锁单选（1 道已在卷中）、2 道调度单选（1 道在外部题集）
        p1 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            content_node_id=ch1_sub.id,
            question_type="mc",
            question="死锁题1",
            options={"A": "a", "B": "b"},
            correct_answer="A",
            explanation="秘密解析1",
            knowledge_points=["死锁"],
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p2 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            content_node_id=ch1_sub.id,
            question_type="mc",
            question="死锁题2",
            options={"A": "a", "B": "b"},
            correct_answer="B",
            explanation="秘密解析2",
            knowledge_points=["死锁"],
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p3 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            content_node_id=ch1.id,
            question_type="mc",
            question="调度题1",
            options={"A": "a", "B": "b"},
            correct_answer="A",
            knowledge_points=["调度"],
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "mock"},
        )
        p4_ext = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=ext_set.id,
            question_type="mc",
            question="外部调度题2",
            options={"A": "a", "B": "b"},
            correct_answer="B",
            knowledge_points=["调度"],
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        db.add_all([p1, p2, p3, p4_ext])
        await db.commit()

    # 创建两门课的模板
    tpl_r = await env.client.post(
        f"/api/exams/{course_id}/templates",
        json={
            "title": "OS期末模板",
            "duration_minutes": 120,
            "sections": [
                {
                    "id": "sec-mc",
                    "title": "一、单选题",
                    "question_type": "mc",
                    "count": 3,
                    "points_per_question": 3.0,
                    "concept_mode": "quotas",
                    "concept_quotas": [
                        {"concept_id": str(kn_deadlock.id), "count": 2},
                        {"concept_id": str(kn_sched.id), "count": 1},
                    ],
                }
            ],
        },
        headers=env.admin_h,
    )
    assert tpl_r.status_code == 200, tpl_r.text
    tpl_id = tpl_r.json()["id"]

    other_tpl_r = await env.client.post(
        f"/api/exams/{other_course_id}/templates",
        json={
            "title": "他课模板",
            "sections": [{"title": "单选", "question_type": "mc", "count": 1, "points_per_question": 2.0}],
        },
        headers=env.admin_h,
    )
    assert other_tpl_r.status_code == 200
    other_tpl_id = other_tpl_r.json()["id"]

    # 1. 跨课程 template_id 应返回 404
    r_bad_tpl = await env.client.post(
        f"/api/exams/{course_id}/papers/workbench-autofill",
        json={
            "template_id": other_tpl_id,
            "sections": [{"id": "sec-mc", "title": "一、单选", "question_type": "mc", "target_count": 3}],
        },
        headers=env.admin_h,
    )
    assert r_bad_tpl.status_code == 404

    # 2. 模板 quotas 补齐：已有 p1(死锁)，目标 3 题，应补 1 道死锁(p2) + 1 道调度(p4_ext 或 p3)，不超 target_count
    r_fill = await env.client.post(
        f"/api/exams/{course_id}/papers/workbench-autofill",
        json={
            "template_id": tpl_id,
            "sections": [
                {
                    "id": "sec-mc",
                    "title": "一、单选题",
                    "question_type": "mc",
                    "points_per_question": 3.0,
                    "target_count": 3,
                    "existing_problem_ids": [str(p1.id)],
                }
            ],
        },
        headers=env.admin_h,
    )
    assert r_fill.status_code == 200, r_fill.text
    body = r_fill.json()
    assert body["filled_count"] == 2
    assert body["remaining_gap_total"] == 0
    added = body["sections"][0]["added_problems"]
    added_ids = {item["problem_id"] for item in added}
    assert str(p1.id) not in added_ids
    assert str(p2.id) in added_ids
    assert added[0]["points"] == 3.0
    # D23：绝不泄漏答案解析
    for item in added:
        assert "correct_answer" not in item
        assert "explanation" not in item

    # 3. content_node_ids 父章节过滤（LEFT JOIN + resolve_allowed_node_ids_multi，不丢子章节题）
    r_node = await env.client.post(
        f"/api/exams/{course_id}/papers/workbench-autofill",
        json={
            "content_node_ids": [str(ch1.id)],
            "sections": [
                {
                    "id": "s1",
                    "title": "单选",
                    "question_type": "mc",
                    "points_per_question": 2.0,
                    "target_count": 5,
                    "existing_problem_ids": [],
                }
            ],
        },
        headers=env.admin_h,
    )
    assert r_node.status_code == 200, r_node.text
    node_ids = {it["problem_id"] for it in r_node.json()["sections"][0]["added_problems"]}
    assert node_ids == {str(p1.id), str(p2.id), str(p3.id)}

    # 4. 验证全程零落库（试卷列表仍为空）
    r_papers = await env.client.get(f"/api/exams/{course_id}/papers", headers=env.admin_h)
    assert r_papers.status_code == 200
    assert r_papers.json() == []


@pytest.mark.asyncio
async def test_publish_paper_to_set_saved_and_draft_cloning_security(env):
    """验证工作台草稿与已保存课程试卷另存/发布到真题集：克隆清洗、同集复用、挂载计数与安全拒绝。"""
    course_id, default_ps_id = await _create_course_with_default_set(env.sf, env.learner_id, "数据结构")
    other_course_id, other_ps_id = await _create_course_with_default_set(env.sf, env.admin_id, "编译原理")

    async with env.sf() as db:
        p_a = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            question_type="mc",
            question="二叉树性质题",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            explanation="深度解析",
            knowledge_points=["二叉树"],
            source="imported",
            difficulty_layer=2,
            problem_metadata={
                "bank_status": "in_bank",
                "source_priority": "past_exam",
                "problem_code": "DS-001",
                "note_coverage": {"status": "covered"},
                "chapter_assignment_source": "manual",
            },
        )
        p_bad_no_ans = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course_id,
            problem_set_id=default_ps_id,
            question_type="mc",
            question="缺答案客观题",
            options={"A": "1", "B": "2"},
            correct_answer=None,
            source="imported",
            problem_metadata={"bank_status": "in_bank"},
        )
        p_other_course = PracticeProblem(
            id=uuid.uuid4(),
            course_id=other_course_id,
            problem_set_id=other_ps_id,
            question_type="mc",
            question="他人课程题",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            source="imported",
            problem_metadata={"bank_status": "in_bank"},
        )
        flat_set = ProblemSet(
            id=uuid.uuid4(),
            owner_id=env.learner_id,
            title="平铺集",
            organization_mode="flat",
            visibility="private",
        )
        db.add_all([p_a, p_bad_no_ans, p_other_course, flat_set])
        await db.commit()

    # 1. 普通用户禁止直接发布为 guest_public -> 403
    r_guest_pub = await env.client.post(
        f"/api/exams/{course_id}/papers/publish-to-set",
        json={
            "title": "草稿卷",
            "new_set_title": "违规公开真题集",
            "new_set_visibility": "guest_public",
            "sections": [{"title": "一、单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [str(p_a.id)]}],
        },
        headers=env.learner_h,
    )
    assert r_guest_pub.status_code == 403

    # 2. v0.47.0 R3 已解除 organization_mode 权限硬锁：flat 题集同样允许发布套卷（200）；空卷 -> 422；不可考题 -> 422
    r_flat = await env.client.post(
        f"/api/exams/{course_id}/papers/publish-to-set",
        json={
            "title": "草稿卷",
            "target_problem_set_id": str(flat_set.id),
            "sections": [{"title": "一、单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [str(p_a.id)]}],
        },
        headers=env.learner_h,
    )
    assert r_flat.status_code == 200

    r_empty = await env.client.post(
        f"/api/exams/{course_id}/papers/publish-to-set",
        json={
            "title": "空卷",
            "new_set_title": "空真题集",
            "sections": [{"title": "一、单选", "question_type": "mc", "points_per_question": 5, "problem_ids": []}],
        },
        headers=env.learner_h,
    )
    assert r_empty.status_code == 422

    r_inelig = await env.client.post(
        f"/api/exams/{course_id}/papers/publish-to-set",
        json={
            "title": "不可考卷",
            "new_set_title": "真题集A",
            "sections": [{"title": "一、单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [str(p_bad_no_ans.id)]}],
        },
        headers=env.learner_h,
    )
    assert r_inelig.status_code == 422

    r_cross = await env.client.post(
        f"/api/exams/{course_id}/papers/publish-to-set",
        json={
            "title": "越权卷",
            "new_set_title": "真题集B",
            "sections": [{"title": "一、单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [str(p_other_course.id)]}],
        },
        headers=env.learner_h,
    )
    assert r_cross.status_code == 422

    # 3. 草稿直发新建真题集并自动挂载到课程
    r_pub = await env.client.post(
        f"/api/exams/{course_id}/papers/publish-to-set",
        json={
            "title": "2025数据结构期末卷",
            "new_set_title": "数据结构历年真题",
            "new_set_visibility": "internal_public",
            "mount_to_course": True,
            "year": 2025,
            "duration_minutes": 120,
            "sections": [
                {
                    "title": "一、单选题",
                    "question_type": "mc",
                    "points_per_question": 5.0,
                    "problem_ids": [str(p_a.id)],
                }
            ],
        },
        headers=env.learner_h,
    )
    assert r_pub.status_code == 200, r_pub.text
    pub_data = r_pub.json()
    target_set_id = uuid.UUID(pub_data["problem_set_id"])
    assert pub_data["cloned_count"] == 1
    assert pub_data["reused_count"] == 0
    assert pub_data["total_questions"] == 1
    assert pub_data["total_points"] == 5.0
    assert pub_data["mounted_to_course"] is True

    # 验证克隆题清洗了课程私有元数据
    async with env.sf() as db:
        cloned = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.problem_set_id == target_set_id))
        ).scalars().one()
        assert cloned.course_id is None
        assert cloned.content_node_id is None
        assert cloned.locked is False
        assert "problem_code" not in (cloned.problem_metadata or {})
        assert "note_coverage" not in (cloned.problem_metadata or {})
        assert "chapter_assignment_source" not in (cloned.problem_metadata or {})
        assert cloned.problem_metadata.get("cloned_from_problem_id") == str(p_a.id)
        cloned_id = cloned.id
        # 故意把 cloned 标为 staging 并清空 section_id，测追加同集复用时自动升格 + mounting.py 计数
        cloned.problem_metadata = {**cloned.problem_metadata, "bank_status": "staging"}
        cloned.section_id = None
        await db.commit()

    # 验证 mounting.py 套卷计数读取 paper_config（即使 section_id=None 依然显示 1 题）
    r_mounted = await env.client.get(
        f"/api/courses/{course_id}/problem-sets", headers=env.learner_h
    )
    assert r_mounted.status_code == 200
    mounted_target = [m for m in r_mounted.json() if m["problem_set_id"] == str(target_set_id)][0]
    assert mounted_target["sections"][0]["problem_count"] == 1

    # 4. 保存课程试卷（含同集题 cloned_id + 课程默认集题 p_a），再发布追加到 target_set_id
    r_save = await env.client.post(
        f"/api/exams/{course_id}/papers",
        json={
            "title": "混合课程卷",
            "duration_minutes": 90,
            "sections": [
                {
                    "title": "一、单选",
                    "question_type": "mc",
                    "points_per_question": 4.0,
                    "problem_ids": [str(cloned_id), str(p_a.id)],
                }
            ],
        },
        headers=env.learner_h,
    )
    assert r_save.status_code == 200, r_save.text
    paper_id = r_save.json()["id"]

    r_pub2 = await env.client.post(
        f"/api/exams/papers/{paper_id}/publish-to-set",
        json={"target_problem_set_id": str(target_set_id), "year": 2026},
        headers=env.learner_h,
    )
    assert r_pub2.status_code == 200, r_pub2.text
    pub2 = r_pub2.json()
    assert pub2["reused_count"] == 1
    assert pub2["cloned_count"] == 1
    assert pub2["total_questions"] == 2
    assert pub2["total_points"] == 8.0

    # 验证被复用的同集题已从 staging 升格为 in_bank
    async with env.sf() as db:
        refreshed = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == cloned_id))).scalar_one()
        assert refreshed.problem_metadata.get("bank_status") == "in_bank"


@pytest.mark.asyncio
async def test_paper_section_config_validation_detail_and_export_d23(env):
    """验证真题集套卷校验加固、详情预览（含空大题与 D23）、Markdown 导出防泄题与访客保护。"""
    # 管理员建 guest_public 真题集 + 另建一个私有集用于跨集 ID 注入测试
    r_set = await env.client.post(
        "/api/problem-sets",
        json={"title": "公开真题集", "organization_mode": "past_papers", "visibility": "guest_public"},
        headers=env.admin_h,
    )
    assert r_set.status_code == 200, r_set.text
    set_id = r_set.json()["id"]

    r_other = await env.client.post(
        "/api/problem-sets",
        json={"title": "另一个集", "organization_mode": "flat", "visibility": "private"},
        headers=env.admin_h,
    )
    other_set_id = r_other.json()["id"]

    p1 = (
        await env.client.post(
            f"/api/problem-sets/{set_id}/problems",
            json={
                "question_type": "mc",
                "question": "公开真题1",
                "options": {"A": "正确项", "B": "干扰项"},
                "correct_answer": "A",
                "explanation": "保密解析",
            },
            headers=env.admin_h,
        )
    ).json()["id"]
    p_other = (
        await env.client.post(
            f"/api/problem-sets/{other_set_id}/problems",
            json={"question_type": "mc", "question": "跨集题", "options": {"A": "1", "B": "2"}, "correct_answer": "A"},
            headers=env.admin_h,
        )
    ).json()["id"]

    # 1. 跨题集 problem_id 注入拒绝 422；跨大题重复拒绝 422
    r_cross_inject = await env.client.post(
        f"/api/problem-sets/{set_id}/sections",
        json={
            "title": "非法卷",
            "section_type": "paper",
            "paper_config": {
                "sections": [{"title": "单选", "question_type": "mc", "points_per_question": 2, "problem_ids": [p_other]}]
            },
        },
        headers=env.admin_h,
    )
    assert r_cross_inject.status_code == 422

    r_dup = await env.client.post(
        f"/api/problem-sets/{set_id}/sections",
        json={
            "title": "重复题卷",
            "section_type": "paper",
            "paper_config": {
                "sections": [
                    {"title": "一、单选", "question_type": "mc", "points_per_question": 2, "problem_ids": [p1]},
                    {"title": "二、重复", "question_type": "mc", "points_per_question": 2, "problem_ids": [p1]},
                ]
            },
        },
        headers=env.admin_h,
    )
    assert r_dup.status_code == 422

    # 2. 合法建卷：含空大题 + target_count + 兼容 free_response + total_points 权威重算（忽略伪造的 999）
    r_sec = await env.client.post(
        f"/api/problem-sets/{set_id}/sections",
        json={
            "title": "2025真题卷",
            "section_type": "paper",
            "paper_config": {
                "duration_minutes": 120,
                "year": 2025,
                "total_points": 999,
                "sections": [
                    {
                        "id": "sec-1",
                        "title": "一、单选题",
                        "question_type": "mc",
                        "points_per_question": 5.0,
                        "target_count": 3,
                        "problem_ids": [p1],
                    },
                    {
                        "id": "sec-2",
                        "title": "二、解答题",
                        "question_type": "free_response",
                        "points_per_question": 10.0,
                        "target_count": 2,
                        "problem_ids": [],
                    },
                ],
            },
        },
        headers=env.admin_h,
    )
    assert r_sec.status_code == 200, r_sec.text
    sec_id = r_sec.json()["id"]
    assert r_sec.json()["paper_config"]["total_points"] == 5.0
    assert r_sec.json()["paper_config"]["sections"][1]["question_type"] == "short_answer"
    assert r_sec.json()["paper_config"]["sections"][1]["target_count"] == 2

    # 3. 详情预览（登录用户 & 访客）：保留空大题、统一主键 problem_id、D23 零答案
    for headers in (env.admin_h, env.guest_h):
        r_det = await env.client.get(
            f"/api/problem-sets/{set_id}/sections/{sec_id}/paper", headers=headers
        )
        assert r_det.status_code == 200, r_det.text
        det = r_det.json()
        assert len(det["sections"]) == 2
        assert det["sections"][0]["problems"][0]["problem_id"] == p1
        assert "correct_answer" not in det["sections"][0]["problems"][0]
        assert "explanation" not in det["sections"][0]["problems"][0]
        assert det["sections"][1]["problem_ids"] == []
        assert det["sections"][1]["target_count"] == 2

    # 4. 导出 Markdown：访客纯试题 200、访客含答案 403
    r_g_q = await env.client.get(
        f"/api/problem-sets/{set_id}/sections/{sec_id}/export?include_answers=false",
        headers=env.guest_h,
    )
    assert r_g_q.status_code == 200
    assert "公开真题1" in r_g_q.json()["markdown"]
    assert "保密解析" not in r_g_q.json()["markdown"]

    r_g_a = await env.client.get(
        f"/api/problem-sets/{set_id}/sections/{sec_id}/export?include_answers=true",
        headers=env.guest_h,
    )
    assert r_g_a.status_code == 403

    # 5. 登录用户非考中导出含答案 200；开考中 409；过期超时考试不误拦 200
    r_a_ok = await env.client.get(
        f"/api/problem-sets/{set_id}/sections/{sec_id}/export?include_answers=true",
        headers=env.learner_h,
    )
    assert r_a_ok.status_code == 200
    assert "保密解析" in r_a_ok.json()["markdown"]

    r_start = await env.client.post(
        f"/api/problem-sets/{set_id}/sections/{sec_id}/exam/start",
        json={"time_limit_minutes": 60},
        headers=env.learner_h,
    )
    assert r_start.status_code == 200, r_start.text
    round_id = uuid.UUID(r_start.json()["id"])

    r_a_block = await env.client.get(
        f"/api/problem-sets/{set_id}/sections/{sec_id}/export?include_answers=true",
        headers=env.learner_h,
    )
    assert r_a_block.status_code == 409

    # 把该考试置为已过期（超过宽限期）-> 不应误拦答案导出
    async with env.sf() as db:
        rnd = (await db.execute(select(QuizRound).where(QuizRound.id == round_id))).scalar_one()
        rnd.expires_at = datetime.now(timezone.utc) - timedelta(hours=2)
        await db.commit()

    r_a_after_exp = await env.client.get(
        f"/api/problem-sets/{set_id}/sections/{sec_id}/export?include_answers=true",
        headers=env.learner_h,
    )
    assert r_a_after_exp.status_code == 200


@pytest.mark.asyncio
async def test_problem_set_full_paper_import_text_and_file(env):
    """验证真题集整卷导入（文本 JSON 与文件上传）：自动归组、伪造 section_id 清洗、不篡改历史重复题与 0 题回滚。"""
    r_pp = await env.client.post(
        "/api/problem-sets",
        json={"title": "考研408真题集", "organization_mode": "past_papers", "visibility": "private"},
        headers=env.admin_h,
    )
    assert r_pp.status_code == 200
    pp_id = r_pp.json()["id"]

    r_flat = await env.client.post(
        "/api/problem-sets",
        json={"title": "普通题集", "organization_mode": "flat", "visibility": "private"},
        headers=env.admin_h,
    )
    flat_id = r_flat.json()["id"]

    # 1. 非 past_papers 拒绝 422
    r_wrong_mode = await env.client.post(
        f"/api/problem-sets/{flat_id}/papers/import",
        json={"title": "测试卷", "raw_text": "[]", "input_format": "json", "use_llm_parser": False},
        headers=env.admin_h,
    )
    assert r_wrong_mode.status_code == 422

    # 2. 0 有效题失败 422 且不残留空套卷
    r_zero = await env.client.post(
        f"/api/problem-sets/{pp_id}/papers/import",
        json={
            "title": "空卷测试",
            "raw_text": "[]",
            "input_format": "json",
            "use_llm_parser": False,
            "auto_complete_solutions": False,
        },
        headers=env.admin_h,
    )
    assert r_zero.status_code == 422
    det_after_zero = (await env.client.get(f"/api/problem-sets/{pp_id}", headers=env.admin_h)).json()
    assert det_after_zero["paper_count"] == 0

    # 3. 文本 JSON 整卷导入（刻意塞入不存在的伪造 section_id 验证清洗不 500）
    fake_sec_id = str(uuid.uuid4())
    payload_items = [
        {
            "question_type": "mc",
            "question": "TCP 三次握手第一次发送的标志位是什么？",
            "options": {"A": "SYN", "B": "FIN", "C": "ACK", "D": "RST"},
            "correct_answer": "A",
            "explanation": "第一次握手发送 SYN=1。",
            "section_id": fake_sec_id,
        },
        {
            "question_type": "short_answer",
            "question": "简述虚拟内存分页机制的作用。",
            "correct_answer": "支持进程非连续内存分配与按需调页。",
            "section_id": fake_sec_id,
        },
    ]
    r_imp1 = await env.client.post(
        f"/api/problem-sets/{pp_id}/papers/import",
        json={
            "title": "2024年408真题",
            "raw_text": json.dumps(payload_items, ensure_ascii=False),
            "input_format": "json",
            "duration_minutes": 180,
            "year": 2024,
            "section_points_by_type": {"mc": 2.0, "short_answer": 10.0},
            "use_llm_parser": False,
            "auto_complete_solutions": False,
        },
        headers=env.admin_h,
    )
    assert r_imp1.status_code == 200, r_imp1.text
    imp1 = r_imp1.json()
    sec1_id = imp1["section"]["id"]
    assert imp1["created_count"] == 2
    assert imp1["total_questions"] == 2
    assert imp1["total_points"] == 12.0
    assert len(imp1["section"]["paper_config"]["sections"]) == 2

    # 校验落库独立性：course_id=None 且 section_id=sec1_id
    async with env.sf() as db:
        probs = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.problem_set_id == uuid.UUID(pp_id)))
        ).scalars().all()
        assert len(probs) == 2
        for p in probs:
            assert p.course_id is None
            assert str(p.section_id) == sec1_id
        first_mc_id = [p.id for p in probs if p.question_type == "mc"][0]

    # 4. 文件上传整卷导入（含 1 道重复题 + 1 道新题）：不篡改历史重复题的 section_id
    file_items = [
        payload_items[0],
        {
            "question_type": "tf",
            "question": "UDP 是面向连接的协议。",
            "correct_answer": "False",
        },
    ]
    r_imp2 = await env.client.post(
        f"/api/problem-sets/{pp_id}/papers/import-file",
        files={"file": ("2025_paper.json", json.dumps(file_items, ensure_ascii=False).encode("utf-8"), "application/json")},
        data={
            "title": "2025年408真题",
            "duration_minutes": "150",
            "year": "2025",
            "section_points_json": json.dumps({"mc": 3.0, "tf": 2.0}),
            "use_llm_parser": "false",
            "auto_complete_solutions": "false",
        },
        headers=env.admin_h,
    )
    assert r_imp2.status_code == 200, r_imp2.text
    imp2 = r_imp2.json()
    assert imp2["created_count"] == 1
    assert imp2["skipped_duplicates"] == 1
    assert imp2["total_questions"] == 2
    assert imp2["total_points"] == 5.0

    # 确认历史重复题原 section_id 仍保持 sec1_id 未被篡改
    async with env.sf() as db:
        orig_mc = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == first_mc_id))).scalar_one()
        assert str(orig_mc.section_id) == sec1_id
