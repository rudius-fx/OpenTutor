"""v0.21.0 题库页多维组合练习模式后端测试。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem, PracticeResult
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-bank-practice-test-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'bank_practice.db'}",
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
        deployment_mode="single_user",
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


async def _register_owner(api) -> tuple[dict[str, str], uuid.UUID]:
    r = await api.client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD, "name": "Owner"},
    )
    assert r.status_code == 201, r.text
    login = await api.client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await api.client.get("/api/auth/me", headers=headers)
    return headers, uuid.UUID(me.json()["id"])


async def _seed_bank(api, owner_id: uuid.UUID):
    async with api.factory() as session:
        course = Course(
            id=uuid.uuid4(),
            user_id=owner_id,
            name="C Programming",
            metadata_={"guest_accessible": True},
        )
        other_course = Course(
            id=uuid.uuid4(),
            user_id=owner_id,
            name="Other Course",
            metadata_={},
        )
        session.add_all([course, other_course])
        await session.flush()

        ch1 = CourseContentTree(id=uuid.uuid4(), course_id=course.id, title="Ch1 Struct", level=1, order_index=0)
        ch1_sub = CourseContentTree(
            id=uuid.uuid4(), course_id=course.id, parent_id=ch1.id, title="Ch1.1 Init", level=2, order_index=1
        )
        ch2 = CourseContentTree(id=uuid.uuid4(), course_id=course.id, title="Ch2 Pointer", level=1, order_index=2)
        session.add_all([ch1, ch1_sub, ch2])
        await session.flush()

        # p1: mc, exercise, L1, ch1_sub, label="课后习题", 未答
        p1 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=ch1_sub.id,
            question_type="mc",
            question="Struct init question",
            options=["opt1", "opt2"],
            correct_answer="A",
            explanation="secret explanation",
            difficulty_layer=1,
            order_index=0,
            source="imported",
            knowledge_points=["结构体"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise", "source_label": "课后习题"},
        )
        # p2: tf, past_exam, difficulty_layer=None (应视作 L2), ch2, label="2024真题", 1错1对 (50%)
        p2 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=ch2.id,
            question_type="tf",
            question="Pointer address check",
            options={"True": "True", "False": "False"},
            correct_answer="True",
            explanation="pointer exp",
            difficulty_layer=None,
            order_index=1,
            source="imported",
            knowledge_points=["指针"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam", "source_label": "2024真题"},
        )
        # p3: fill_blank, mock, L3, ch2, 1对 (100%)
        p3 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=ch2.id,
            question_type="fill_blank",
            question="Keyword for structure is ____",
            correct_answer="struct",
            explanation="struct exp",
            difficulty_layer=3,
            order_index=2,
            source="imported",
            knowledge_points=["结构体", "指针"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "mock", "source_label": "模拟卷A"},
        )
        # p4: 缺参考答案的客观题 (应被 exclude_ungradable=True 排除)
        p4 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=ch1.id,
            question_type="mc",
            question="Explain struct vs array",
            options={"A": "Value copy", "B": "Reference"},
            correct_answer=None,
            explanation="free exp",
            difficulty_layer=2,
            order_index=3,
            source="imported",
            knowledge_points=["结构体"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        # p5: staging AI draft
        p5 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=ch1.id,
            question_type="mc",
            question="Staging AI draft",
            options={"A": "yes", "B": "no"},
            correct_answer="A",
            explanation="ai exp",
            difficulty_layer=2,
            order_index=4,
            source="generated",
            knowledge_points=["结构体"],
            problem_metadata={"bank_status": "staging", "source_priority": "ai_generated"},
        )
        # p_other: 另一门课的题（用于测 problem_ids 防跨课越权）
        p_other = PracticeProblem(
            id=uuid.uuid4(),
            course_id=other_course.id,
            question_type="mc",
            question="Other course problem",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            difficulty_layer=1,
            order_index=0,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        session.add_all([p1, p2, p3, p4, p5, p_other])
        await session.flush()

        # p2: 1错1对 -> accuracy 0.5; p3: 1对 -> accuracy 1.0
        session.add_all([
            PracticeResult(problem_id=p2.id, user_id=owner_id, user_answer="False", is_correct=False),
            PracticeResult(problem_id=p2.id, user_id=owner_id, user_answer="True", is_correct=True),
            PracticeResult(problem_id=p3.id, user_id=owner_id, user_answer="struct", is_correct=True),
        ])
        await session.commit()
        return SimpleNamespace(
            course=course,
            other_course=other_course,
            ch1=ch1,
            ch1_sub=ch1_sub,
            ch2=ch2,
            p1=p1,
            p2=p2,
            p3=p3,
            p4=p4,
            p5=p5,
            p_other=p_other,
        )


@pytest.mark.asyncio
async def test_bank_practice_set_combined_filters_and_zero_leak(api):
    owner_headers, owner_id = await _register_owner(api)
    s = await _seed_bank(api, owner_id)

    # 1. 空列表筛选项等价于不限；默认排除 free_response 与 staging
    res_all = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"question_types": [], "source_priorities": [], "difficulty_layers": [], "content_node_ids": []},
        headers=owner_headers,
    )
    assert res_all.status_code == 200, res_all.text
    body_all = res_all.json()
    assert body_all["total_matched"] == 3
    assert body_all["excluded_ungradable_count"] == 1
    assert {it["id"] for it in body_all["items"]} == {str(s.p1.id), str(s.p2.id), str(s.p3.id)}

    # D23 零泄露 + options 归一化验证
    for it in body_all["items"]:
        assert "correct_answer" not in it
        assert "explanation" not in it
    p1_item = next(it for it in body_all["items"] if it["id"] == str(s.p1.id))
    assert p1_item["options"] == {"A": "opt1", "B": "opt2"}

    # 2. 多选组合：题型(mc + tf) + 来源(exercise + past_exam) + 章节子树(ch1 应包含 ch1_sub)
    res_combo = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={
            "question_types": ["mc", "tf"],
            "source_priorities": ["exercise", "past_exam"],
            "content_node_ids": [str(s.ch1.id)],
            "include_descendants": True,
        },
        headers=owner_headers,
    )
    assert res_combo.status_code == 200
    assert [it["id"] for it in res_combo.json()["items"]] == [str(s.p1.id)]

    # 3. difficulty_layer IS NULL 应归为 2（命中 p2）
    res_l2 = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"difficulty_layers": [2]},
        headers=owner_headers,
    )
    assert res_l2.status_code == 200
    assert [it["id"] for it in res_l2.json()["items"]] == [str(s.p2.id)]

    # 4. 多出处标签 + 知识点过滤
    res_lbl = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"source_labels": ["课后习题", "模拟卷A"], "concepts": ["结构体"]},
        headers=owner_headers,
    )
    assert res_lbl.status_code == 200
    assert {it["id"] for it in res_lbl.json()["items"]} == {str(s.p1.id), str(s.p3.id)}


@pytest.mark.asyncio
async def test_bank_practice_set_attempt_status_order_preview_and_security(api):
    owner_headers, owner_id = await _register_owner(api)
    s = await _seed_bank(api, owner_id)

    # 1. 四种作答状态
    for status_val, expected_ids in [
        ("unanswered", {str(s.p1.id)}),
        ("wrong_ever", {str(s.p2.id)}),
        ("low_accuracy", {str(s.p2.id)}),
        ("attempted", {str(s.p2.id), str(s.p3.id)}),
    ]:
        r = await api.client.post(
            f"/api/question-bank/{s.course.id}/practice-set",
            json={"attempt_status": status_val, "accuracy_threshold": 0.6},
            headers=owner_headers,
        )
        assert r.status_code == 200
        assert {it["id"] for it in r.json()["items"]} == expected_ids

    # 2. lowest_accuracy 排序：已答升序在前（p2 0.5 -> p3 1.0），未答在后（p1 None）
    r_ord = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"order": "lowest_accuracy"},
        headers=owner_headers,
    )
    assert r_ord.status_code == 200
    assert [it["id"] for it in r_ord.json()["items"]] == [str(s.p2.id), str(s.p3.id), str(s.p1.id)]

    # 3. preview_only=True 返回空 items 但 selected_count = min(total_matched, limit)
    r_prev = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"limit": 2, "preview_only": True},
        headers=owner_headers,
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["total_matched"] == 3
    assert r_prev.json()["selected_count"] == 2
    assert r_prev.json()["items"] == []

    # 4. problem_ids 显式传 [] 返回 0 题；传跨课题不泄露；传含草稿题 + include_staging=True 命中
    r_empty_pids = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"problem_ids": []},
        headers=owner_headers,
    )
    assert r_empty_pids.status_code == 200
    assert r_empty_pids.json()["total_matched"] == 0

    r_pids = await api.client.post(
        f"/api/question-bank/{s.course.id}/practice-set",
        json={"problem_ids": [str(s.p5.id), str(s.p_other.id)], "include_staging": True},
        headers=owner_headers,
    )
    assert r_pids.status_code == 200
    assert [it["id"] for it in r_pids.json()["items"]] == [str(s.p5.id)]


@pytest.mark.asyncio
async def test_guest_bank_practice_zero_llm_isolation_and_anti_leak(api, monkeypatch):
    """v0.45.0：访客访问课程题库端点一律 403，改走题目工坊 guest_public 题集练习且零 LLM / 零写库。"""
    from sqlalchemy import func, select
    from models.ingestion import WrongAnswer
    from models.knowledge_graph import ConceptMastery
    from models.problem_set import ProblemSet
    from models.progress import LearningProgress

    owner_headers, owner_id = await _register_owner(api)
    s = await _seed_bank(api, owner_id)

    # 创建一个 guest_public 工坊题集，包含普通题、coding 题、诊断题、staging 题
    async with api.factory() as session:
        pub_ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Guest Public C Set",
            organization_mode="flat",
            visibility="guest_public",
        )
        priv_ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Private Set",
            organization_mode="flat",
            visibility="private",
        )
        session.add_all([pub_ps, priv_ps])
        await session.flush()

        gp1 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=pub_ps.id,
            question_type="mc",
            question="Struct init question",
            options={"A": "opt1", "B": "opt2"},
            correct_answer="A",
            difficulty_layer=1,
            order_index=0,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        gp_fill = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=pub_ps.id,
            question_type="fill_blank",
            question="Keyword is ____",
            correct_answer="struct",
            difficulty_layer=2,
            order_index=1,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        gp_code = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=pub_ps.id,
            question_type="coding",
            question="Write swap",
            correct_answer="void swap() {}",
            difficulty_layer=2,
            order_index=2,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "exercise"},
        )
        gp_diag = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=pub_ps.id,
            question_type="mc",
            question="Diagnostic pair",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            difficulty_layer=2,
            order_index=3,
            source="generated",
            is_diagnostic=True,
            problem_metadata={"bank_status": "in_bank", "source_priority": "ai_generated"},
        )
        gp_staging = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=pub_ps.id,
            question_type="mc",
            question="Staging AI draft",
            options={"A": "yes", "B": "no"},
            correct_answer="A",
            difficulty_layer=2,
            order_index=4,
            source="generated",
            problem_metadata={"bank_status": "staging", "source_priority": "ai_generated"},
        )
        gp_priv = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=priv_ps.id,
            question_type="mc",
            question="Private Q",
            options={"A": "1", "B": "2"},
            correct_answer="A",
            difficulty_layer=1,
            order_index=0,
            source="imported",
            problem_metadata={"bank_status": "in_bank"},
        )
        session.add_all([gp1, gp_fill, gp_code, gp_diag, gp_staging, gp_priv])
        await session.commit()
        pub_ps_id, priv_ps_id = pub_ps.id, priv_ps.id

    await api.client.put("/api/auth/guest-settings", json={"enabled": True}, headers=owner_headers)
    g_login = await api.client.post("/api/auth/guest")
    assert g_login.status_code == 200
    guest_headers = {"Authorization": f"Bearer {g_login.json()['access_token']}"}
    guest_me = await api.client.get("/api/auth/me", headers=guest_headers)
    guest_id = uuid.UUID(guest_me.json()["id"])

    # 禁止一切 LLM 调用
    async def _forbid_llm(*args, **kwargs):
        raise AssertionError("LLM must NEVER be called in guest practice mode!")

    monkeypatch.setattr("services.diagnosis.coding_grader.grade_coding_answer", _forbid_llm)
    monkeypatch.setattr("services.diagnosis.text_grader.grade_text_answer_semantic", _forbid_llm)
    monkeypatch.setattr("services.diagnosis.classifier.classify_error", _forbid_llm)

    # 1. 访客调用课程题库端点一律 403
    assert (
        await api.client.post(f"/api/question-bank/{s.course.id}/practice-set", json={}, headers=guest_headers)
    ).status_code == 403
    assert (
        await api.client.get(f"/api/question-bank/{s.course.id}", headers=guest_headers)
    ).status_code == 403
    # 访客对私有题集返回 404
    assert (
        await api.client.post(f"/api/problem-sets/{priv_ps_id}/practice-set", json={}, headers=guest_headers)
    ).status_code == 404

    # 2. 访客对 guest_public 题集调用 practice-set，零答案泄露且排除诊断题与私有题
    r_pub = await api.client.post(
        f"/api/problem-sets/{pub_ps_id}/practice-set",
        json={},
        headers=guest_headers,
    )
    assert r_pub.status_code == 200, r_pub.text
    pub_items = r_pub.json()["items"]
    pub_ids = {it["id"] for it in pub_items}
    assert {str(gp1.id), str(gp_fill.id)}.issubset(pub_ids)
    assert str(gp_diag.id) not in pub_ids
    assert str(gp_priv.id) not in pub_ids
    for it in pub_items:
        assert "correct_answer" not in it

    # 3. 访客提交答案（含未精确匹配的填空 + staging 题）：零 LLM、零服务端写库、零污染
    r_sub_ok = await api.client.post(
        "/api/quiz/submit",
        json={"problem_id": str(gp1.id), "user_answer": "A", "context": "problem_set", "problem_set_id": str(pub_ps_id)},
        headers=guest_headers,
    )
    assert r_sub_ok.status_code == 200, r_sub_ok.text
    assert r_sub_ok.json()["is_correct"] is True

    r_sub_wrong_fill = await api.client.post(
        "/api/quiz/submit",
        json={"problem_id": str(gp_fill.id), "user_answer": "wrong_keyword", "context": "problem_set", "problem_set_id": str(pub_ps_id)},
        headers=guest_headers,
    )
    assert r_sub_wrong_fill.status_code == 200, r_sub_wrong_fill.text
    assert r_sub_wrong_fill.json()["is_correct"] is False

    r_sub_staging = await api.client.post(
        "/api/quiz/submit",
        json={"problem_id": str(gp_staging.id), "user_answer": "A", "context": "problem_set", "problem_set_id": str(pub_ps_id)},
        headers=guest_headers,
    )
    assert r_sub_staging.status_code == 200

    async with api.factory() as session:
        assert (await session.execute(select(func.count()).select_from(WrongAnswer))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(LearningProgress))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(ConceptMastery))).scalar_one() == 0
        guest_pr = (
            await session.execute(
                select(func.count()).select_from(PracticeResult).where(PracticeResult.user_id == guest_id)
            )
        ).scalar_one()
        assert guest_pr == 0
        p5_row = (await session.execute(select(PracticeProblem).where(PracticeProblem.id == gp_staging.id))).scalar_one()
        assert p5_row.problem_metadata.get("bank_status") == "staging"

    # 4. 边界拦截：诊断题 404、私有题 404、coding 422、带 round_id 422
    assert (
        await api.client.post(
            "/api/quiz/submit",
            json={"problem_id": str(gp_diag.id), "user_answer": "A"},
            headers=guest_headers,
        )
    ).status_code == 404
    assert (
        await api.client.post(
            "/api/quiz/submit",
            json={"problem_id": str(gp_priv.id), "user_answer": "A"},
            headers=guest_headers,
        )
    ).status_code == 404
    assert (
        await api.client.post(
            "/api/quiz/submit",
            json={"problem_id": str(gp_code.id), "user_answer": "int main(){}"},
            headers=guest_headers,
        )
    ).status_code == 422
    assert (
        await api.client.post(
            "/api/quiz/submit",
            json={"problem_id": str(gp1.id), "user_answer": "A", "round_id": str(uuid.uuid4())},
            headers=guest_headers,
        )
    ).status_code == 422
