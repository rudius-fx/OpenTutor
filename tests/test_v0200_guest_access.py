"""v0.20.0 访客账号（只读浏览开放课程 + 零 LLM 做卷）端到端安全测试。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from main import app
from models.chat_session import ChatSession
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.progress import LearningProgress
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.auth.guest import GUEST_USER_EMAIL
from services.practice.exam_papers import ASSET_TYPE_EXAM_PAPER
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-guest-test-secret-at-least-32-bytes"  # pragma: allowlist secret
OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'guest.db'}",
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
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    me = await api.client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["role"] == "admin"
    return headers, uuid.UUID(me.json()["id"])


async def _enable_guest_and_login(api, owner_headers: dict[str, str]) -> dict[str, str]:
    upd = await api.client.put(
        "/api/auth/guest-settings",
        json={"enabled": True},
        headers=owner_headers,
    )
    assert upd.status_code == 200, upd.text
    assert upd.json() == {"enabled": True}

    login = await api.client.post("/api/auth/guest")
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["access_token"]
    return {
        "Authorization": f"Bearer {body['access_token']}",
        "X-Refresh-Token": body["refresh_token"],
    }


async def _seed_course_bundle(
    api,
    *,
    owner_id: uuid.UUID,
    name: str,
    guest_accessible: bool,
) -> SimpleNamespace:
    async with api.factory() as session:
        course = Course(
            id=uuid.uuid4(),
            user_id=owner_id,
            name=name,
            description=f"{name} desc",
            metadata_={"guest_accessible": guest_accessible} if guest_accessible else {},
        )
        session.add(course)
        await session.flush()

        node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="Chapter 1",
            content="Pointers and structs",
            level=1,
            order_index=0,
        )
        session.add(node)

        session.add(
            ChatSession(
                id=uuid.uuid4(),
                user_id=owner_id,
                course_id=course.id,
                scene_id="owner-private-scene",
                title="Private Chat",
            )
        )

        concept = KnowledgeNode(
            id=uuid.uuid4(),
            course_id=course.id,
            name="Pointers",
            description="C pointers",
        )
        session.add(concept)

        note_asset = GeneratedAsset(
            id=uuid.uuid4(),
            user_id=owner_id,
            course_id=course.id,
            asset_type="notes",
            title="AI Note Ch1",
            content={"markdown": "# Summary\nPointers"},
            metadata_={"source_node_id": str(node.id)},
            batch_id=uuid.uuid4(),
            version=1,
            is_archived=False,
        )
        session.add(note_asset)

        p_mc = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=node.id,
            question_type="mc",
            question="Which operator takes address?",
            options={"A": "&", "B": "*"},
            correct_answer="A",
            explanation="Use & to take address.",
            order_index=0,
            source="generated",
            knowledge_points=["Pointers"],
            problem_metadata={"bank_status": "staging", "source_priority": "ai_generated"},
        )
        p_fill = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=node.id,
            question_type="fill_blank",
            question="The keyword for struct is ____.",
            correct_answer="struct",
            explanation="struct keyword",
            order_index=1,
            source="imported",
            knowledge_points=["Pointers"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p_code = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=node.id,
            question_type="coding",
            question="Write a C swap function.",
            correct_answer="void swap(int *a, int *b) { int t=*a; *a=*b; *b=t; }",
            explanation="Use pointers.",
            order_index=2,
            source="imported",
            knowledge_points=["Pointers"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p_free = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=node.id,
            question_type="free_response",
            question="Explain struct vs array assignment.",
            correct_answer="Struct copies by value; array cannot be assigned directly.",
            explanation="Key distinction.",
            order_index=3,
            source="imported",
            knowledge_points=["Pointers"],
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        session.add_all([p_mc, p_fill, p_code, p_free])

        paper = GeneratedAsset(
            id=uuid.uuid4(),
            user_id=owner_id,
            course_id=course.id,
            asset_type=ASSET_TYPE_EXAM_PAPER,
            title=f"{name} Midterm",
            content={
                "duration_minutes": 60,
                "sections": [
                    {
                        "id": "sec-1",
                        "title": "一、选择题",
                        "question_type": "mc",
                        "points_per_question": 10.0,
                        "target_count": 1,
                        "gap_count": 0,
                        "concept_ids": [],
                        "problem_ids": [str(p_mc.id)],
                    },
                    {
                        "id": "sec-2",
                        "title": "二、填空与编程",
                        "question_type": "fill_blank",
                        "points_per_question": 10.0,
                        "target_count": 3,
                        "gap_count": 0,
                        "concept_ids": [],
                        "problem_ids": [str(p_fill.id), str(p_code.id), str(p_free.id)],
                    },
                ],
            },
            metadata_={"origin": "manual", "total_points": 40.0, "total_questions": 4, "gap_total": 0},
            batch_id=uuid.uuid4(),
            version=1,
            is_archived=False,
        )
        session.add(paper)
        await session.commit()

        return SimpleNamespace(
            course=course,
            node=node,
            paper=paper,
            p_mc=p_mc,
            p_fill=p_fill,
            p_code=p_code,
            p_free=p_free,
        )


@pytest.mark.asyncio
async def test_guest_toggle_auth_and_instant_revocation(api):
    # 尚未注册管理员时，访客登录被拒
    r0 = await api.client.post("/api/auth/guest")
    assert r0.status_code == 403

    # 保留邮箱不可注册（EmailStr 或业务层拦截）
    reg_reserved = await api.client.post(
        "/api/auth/register",
        json={"email": GUEST_USER_EMAIL, "password": OWNER_PASSWORD, "name": "Fake"},
    )
    assert reg_reserved.status_code in (403, 422)

    owner_headers, _ = await _register_owner(api)

    # 默认关闭
    status_off = await api.client.get("/api/auth/status")
    assert status_off.status_code == 200
    assert status_off.json()["guest_enabled"] is False

    r_disabled = await api.client.post("/api/auth/guest")
    assert r_disabled.status_code == 403

    # 开启总开关并登录访客
    guest_tokens = await _enable_guest_and_login(api, owner_headers)
    guest_headers = {"Authorization": guest_tokens["Authorization"]}

    status_on = await api.client.get("/api/auth/status")
    assert status_on.json()["guest_enabled"] is True

    me = await api.client.get("/api/auth/me", headers=guest_headers)
    assert me.status_code == 200
    assert me.json()["role"] == "guest"

    # refresh 保持 guest 角色
    ref = await api.client.post(
        "/api/auth/refresh",
        json={"refresh_token": guest_tokens["X-Refresh-Token"]},
    )
    assert ref.status_code == 200
    ref_headers = {"Authorization": f"Bearer {ref.json()['access_token']}"}
    me2 = await api.client.get("/api/auth/me", headers=ref_headers)
    assert me2.status_code == 200
    assert me2.json()["role"] == "guest"

    # 管理员关闭总开关 -> 已签发访客 JWT 立即失效
    off = await api.client.put(
        "/api/auth/guest-settings",
        json={"enabled": False},
        headers=owner_headers,
    )
    assert off.status_code == 200
    assert off.json() == {"enabled": False}

    revoked = await api.client.get("/api/auth/me", headers=guest_headers)
    assert revoked.status_code in (401, 403)
    revoked_courses = await api.client.get("/api/courses/", headers=ref_headers)
    assert revoked_courses.status_code in (401, 403)


@pytest.mark.asyncio
async def test_guest_course_isolation_and_strict_bool_metadata(api):
    """v0.45.0 公共课程退役后：课程接口全面拒绝访客（403），访客仅可通过题目工坊访问 guest_public 题集。"""
    owner_headers, owner_id = await _register_owner(api)
    pub = await _seed_course_bundle(api, owner_id=owner_id, name="Public C", guest_accessible=True)
    priv = await _seed_course_bundle(api, owner_id=owner_id, name="Private OS", guest_accessible=False)

    # metadata.guest_accessible 严格拒绝（无论 true 还是字符串 "false" 均返回 422）
    bad_patch = await api.client.patch(
        f"/api/courses/{priv.course.id}",
        json={"metadata": {"guest_accessible": "false"}},
        headers=owner_headers,
    )
    assert bad_patch.status_code == 422
    pub_patch = await api.client.patch(
        f"/api/courses/{priv.course.id}",
        json={"metadata": {"guest_accessible": True}},
        headers=owner_headers,
    )
    assert pub_patch.status_code == 422

    guest_tokens = await _enable_guest_and_login(api, owner_headers)
    guest_headers = {"Authorization": guest_tokens["Authorization"]}

    # 即使旧库课程行带有 legacy guest_accessible=True，所有课程/题库/模考/笔记/进度端点一律 403
    for path in (
        "/api/courses/",
        "/api/courses/overview",
        f"/api/courses/{pub.course.id}",
        f"/api/courses/{pub.course.id}/content-tree",
        f"/api/courses/{pub.course.id}/concepts",
        f"/api/progress/courses/{pub.course.id}/knowledge-graph",
        f"/api/notes/generated/{pub.course.id}",
        f"/api/question-bank/{pub.course.id}",
        f"/api/question-bank/{pub.course.id}/summary",
        f"/api/question-bank/{pub.course.id}/source-labels",
        f"/api/exams/{pub.course.id}/papers",
        f"/api/exams/papers/{pub.paper.id}",
        f"/api/courses/{priv.course.id}",
    ):
        resp = await api.client.get(path, headers=guest_headers)
        assert resp.status_code == 403, f"Expected 403 for {path}, got {resp.status_code}"

    # 私有课程题目对访客不可读（404）
    assert (await api.client.get(f"/api/quiz/problems/{priv.p_mc.id}", headers=guest_headers)).status_code == 404
    # 工坊公开发现页仍可正常 200 访问
    assert (await api.client.get("/api/problem-sets?scope=discover", headers=guest_headers)).status_code == 200


@pytest.mark.asyncio
async def test_guest_fail_closed_route_whitelist(api):
    owner_headers, owner_id = await _register_owner(api)
    pub = await _seed_course_bundle(api, owner_id=owner_id, name="Public C", guest_accessible=True)
    guest_tokens = await _enable_guest_and_login(api, owner_headers)
    guest_headers = {"Authorization": guest_tokens["Authorization"]}

    forbidden_calls = [
        ("POST", "/api/courses/", {"name": "Hacked"}),
        ("PATCH", f"/api/courses/{pub.course.id}", {"name": "Hacked"}),
        ("DELETE", f"/api/courses/{pub.course.id}", None),
        ("GET", "/api/auth/guest-settings", None),
        ("PUT", "/api/auth/guest-settings", {"enabled": False}),
        ("GET", "/api/preferences/", None),
        ("GET", f"/api/progress/courses/{pub.course.id}/learning-path", None),
        ("GET", f"/api/wrong-answers/{pub.course.id}", None),
        ("GET", f"/api/flashcards/due/{pub.course.id}", None),
        ("POST", f"/api/courses/{pub.course.id}/concepts/extract", {}),
        ("POST", f"/api/quiz/problems/{pub.p_mc.id}/explanation", {}),
        ("PATCH", f"/api/quiz/problems/{pub.p_mc.id}", {"question": "tampered"}),
        ("POST", f"/api/exams/{pub.course.id}/start", {}),
        ("POST", f"/api/exams/papers/{pub.paper.id}/fill-gaps", None),
        ("POST", "/api/chat/", {"course_id": str(pub.course.id), "message": "hi"}),
    ]
    for method, path, payload in forbidden_calls:
        resp = await api.client.request(method, path, json=payload, headers=guest_headers)
        assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_guest_zero_llm_exam_isolation_anti_leak_and_revocation(api, monkeypatch):
    """访客通过题目工坊 guest_public 真题套卷开考与无状态判分：零 LLM、零写库、撤回立即生效。"""
    from models.problem_set import ProblemSet, ProblemSetSection

    owner_headers, owner_id = await _register_owner(api)
    guest_tokens = await _enable_guest_and_login(api, owner_headers)
    guest_headers = {"Authorization": guest_tokens["Authorization"]}

    # 构造 1 个 guest_public 真题集及 1 套 4 题试卷（含单选、填空、编程、解答）
    async with api.factory() as session:
        ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Public C Past Papers",
            organization_mode="past_papers",
            visibility="guest_public",
            is_featured=True,
        )
        session.add(ps)
        await session.flush()

        p_mc = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=ps.id,
            question_type="mc",
            question="Which operator takes address?",
            options={"A": "&", "B": "*"},
            correct_answer="A",
            explanation="Use & to take address.",
            order_index=0,
            source="generated",
            problem_metadata={"bank_status": "staging", "source_priority": "ai_generated"},
        )
        p_fill = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=ps.id,
            question_type="fill_blank",
            question="The keyword for struct is ____.",
            correct_answer="struct",
            explanation="struct keyword",
            order_index=1,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p_code = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=ps.id,
            question_type="coding",
            question="Write a C swap function.",
            correct_answer="void swap(int *a, int *b) { int t=*a; *a=*b; *b=t; }",
            explanation="Use pointers.",
            order_index=2,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        p_free = PracticeProblem(
            id=uuid.uuid4(),
            course_id=None,
            problem_set_id=ps.id,
            question_type="free_response",
            question="Explain struct vs array assignment.",
            correct_answer="Struct copies by value; array cannot be assigned directly.",
            explanation="Key distinction.",
            order_index=3,
            source="imported",
            problem_metadata={"bank_status": "in_bank", "source_priority": "past_exam"},
        )
        session.add_all([p_mc, p_fill, p_code, p_free])
        await session.flush()

        sec = ProblemSetSection(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            title="Public C Midterm",
            section_type="paper",
            order_index=0,
            paper_config={
                "duration_minutes": 60,
                "sections": [
                    {
                        "id": "sec-1",
                        "title": "一、选择题",
                        "question_type": "mc",
                        "points_per_question": 10.0,
                        "problem_ids": [str(p_mc.id)],
                    },
                    {
                        "id": "sec-2",
                        "title": "二、填空与编程",
                        "question_type": "fill_blank",
                        "points_per_question": 10.0,
                        "problem_ids": [str(p_fill.id), str(p_code.id), str(p_free.id)],
                    },
                ],
            },
        )
        session.add(sec)
        await session.commit()
        ps_id, sec_id = ps.id, sec.id

    # 强制断言零 LLM 调用
    async def _forbid_llm(*args, **kwargs):
        raise AssertionError("LLM grader must NEVER be called for guest exams!")

    monkeypatch.setattr("services.diagnosis.coding_grader.grade_coding_answer", _forbid_llm)
    monkeypatch.setattr("services.diagnosis.text_grader.grade_text_answer_semantic", _forbid_llm)

    # 1. 无状态开考（支持两位访客并发开考，服务端零 QuizRound 写入）
    start = await api.client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={},
        headers=guest_headers,
    )
    assert start.status_code == 200, start.text
    start_body = start.json()
    round_id = start_body["id"]
    assert start_body["total_count"] == 4

    start_2 = await api.client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
        json={},
        headers=guest_headers,
    )
    assert start_2.status_code == 200, start_2.text
    assert start_2.json()["id"] != round_id

    # 2. 访客读单题详情正常（非课程内隐藏）且旧课程 /exams/rounds/* 全部 403
    prob_during = await api.client.get(
        f"/api/quiz/problems/{p_mc.id}",
        headers=guest_headers,
    )
    assert prob_during.status_code == 200
    assert prob_during.json()["correct_answer"] == "A"

    for method, path, payload in [
        ("GET", f"/api/exams/rounds/{round_id}", None),
        ("POST", f"/api/exams/rounds/{round_id}/submit", {"answers": []}),
        ("POST", f"/api/exams/rounds/{round_id}/abandon", None),
        ("PATCH", f"/api/exams/rounds/{round_id}/scores", {"overrides": []}),
    ]:
        r_forbid = await api.client.request(method, path, json=payload, headers=guest_headers)
        assert r_forbid.status_code == 403, f"Expected 403 for {method} {path}, got {r_forbid.status_code}"

    # 3. 无状态交卷判分（包含未精确匹配的填空、编程题、解答题 -> 必须零 LLM 调用、零落库）
    submit = await api.client.post(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/grade-guest",
        json={
            "round_id": round_id,
            "started_at": start_body["created_at"],
            "duration_minutes": start_body["time_limit_minutes"],
            "answers": [
                {"problem_id": str(p_mc.id), "user_answer": "A"},
                {"problem_id": str(p_fill.id), "user_answer": "wrong_text"},
                {"problem_id": str(p_code.id), "user_answer": "int main() {}"},
                {"problem_id": str(p_free.id), "user_answer": "Struct copies values"},
            ],
        },
        headers=guest_headers,
    )
    assert submit.status_code == 200, submit.text
    report = submit.json()
    assert report["id"] == round_id
    assert report["status"] == "completed"
    assert report["correct_count"] == 1  # 仅 mc 正确
    code_item = next(it for it in report["items"] if it["problem_id"] == str(p_code.id))
    free_item = next(it for it in report["items"] if it["problem_id"] == str(p_free.id))
    assert code_item["needs_manual_grading"] is True
    assert free_item["needs_manual_grading"] is True

    # 4. 数据绝对零写入验证
    from models.quiz_round import QuizRound, QuizRoundItem

    async with api.factory() as session:
        assert (await session.execute(select(func.count()).select_from(WrongAnswer))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(LearningProgress))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(ConceptMastery))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(PracticeResult))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(QuizRound))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(QuizRoundItem))).scalar_one() == 0
        mc_row = (await session.execute(select(PracticeProblem).where(PracticeProblem.id == p_mc.id))).scalar_one()
        assert mc_row.problem_metadata.get("bank_status") == "staging"

    # 5. 实时吊销题集开放权限 -> 开考与无状态交卷立即 404
    close_ps = await api.client.patch(
        f"/api/problem-sets/{ps_id}",
        json={"visibility": "private"},
        headers=owner_headers,
    )
    assert close_ps.status_code == 200

    assert (
        await api.client.post(
            f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/start",
            json={},
            headers=guest_headers,
        )
    ).status_code == 404
    assert (
        await api.client.post(
            f"/api/problem-sets/{ps_id}/sections/{sec_id}/exam/grade-guest",
            json={"answers": []},
            headers=guest_headers,
        )
    ).status_code == 404
