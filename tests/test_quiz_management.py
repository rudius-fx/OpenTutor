"""验证 v0.6.0 章节子树过滤、父节点递归聚合出题、单题编辑/删除/批量归档及下游全链路移除。"""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.exceptions import AppError
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.user import User
from routers.quiz import router as quiz_router
from routers.today import router as today_router
from routers.wrong_answers import router as wrong_answers_router
from services.auth.dependency import get_current_user
from services.parser.quiz import QuizExtractionOutcome


@pytest_asyncio.fixture
async def quiz_mgmt_env(tmp_path):
    db_path = tmp_path / "quiz_mgmt.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    course_id = uuid.uuid4()
    root_node_id = uuid.uuid4()
    child_a_id = uuid.uuid4()
    child_b_id = uuid.uuid4()
    empty_branch_id = uuid.uuid4()
    prob_a_id = uuid.uuid4()
    prob_b_id = uuid.uuid4()
    prob_tf_id = uuid.uuid4()
    prob_sa_id = uuid.uuid4()

    async with session_factory() as db:
        db.add_all([
            User(id=owner_id, email="owner@test.local", name="Owner"),
            User(id=other_user_id, email="other@test.local", name="Other"),
            Course(id=course_id, user_id=owner_id, name="C 语言"),
            # 父节点仅含短前言（<100字），正文都在子章节
            CourseContentTree(
                id=root_node_id,
                course_id=course_id,
                parent_id=None,
                title="C基础.md",
                level=0,
                order_index=0,
                content="本章简介：指针与数组。",
            ),
            CourseContentTree(
                id=child_a_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="1. 指针基础",
                level=1,
                order_index=0,
                content="指针变量用于保存另一个变量的内存地址。" * 10,
            ),
            CourseContentTree(
                id=child_b_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="2. 数组基础",
                level=1,
                order_index=1,
                content="数组是一段连续的内存空间，数组名在多数表达式中退化为首元素指针。" * 8,
            ),
            CourseContentTree(
                id=empty_branch_id,
                course_id=course_id,
                parent_id=None,
                title="空白章节",
                level=0,
                order_index=1,
                content="",
            ),
            PracticeProblem(
                id=prob_a_id,
                course_id=course_id,
                content_node_id=child_a_id,
                question_type="mc",
                question="指针保存的是什么？",
                options={"A": "变量值", "B": "内存地址", "C": "变量名", "D": "字节数"},
                correct_answer="B",
                explanation="指针保存内存地址。",
                difficulty_layer=1,
                order_index=1,
                source_owner="ai",
            ),
            PracticeProblem(
                id=prob_b_id,
                course_id=course_id,
                content_node_id=child_b_id,
                question_type="select_all",
                question="关于数组正确的有？",
                options={"A": "内存连续", "B": "下标从0开始", "C": "可动态扩容"},
                correct_answer="A,B",
                explanation="静态数组内存连续且下标从0开始。",
                difficulty_layer=2,
                order_index=2,
                source_owner="ai",
            ),
            PracticeProblem(
                id=prob_tf_id,
                course_id=course_id,
                content_node_id=child_a_id,
                question_type="tf",
                question="未初始化的局部指针可以直接解引用。",
                options=None,
                correct_answer="False",
                explanation="野指针解引用会导致未定义行为。",
                difficulty_layer=1,
                order_index=3,
                source_owner="ai",
            ),
            PracticeProblem(
                id=prob_sa_id,
                course_id=course_id,
                content_node_id=child_a_id,
                question_type="short_answer",
                question="32位系统中指针通常占多少字节？",
                options=None,
                correct_answer="4",
                explanation="32位地址空间占4字节。",
                difficulty_layer=1,
                order_index=4,
                problem_metadata={"answer_type": "number"},
                source_owner="ai",
            ),
            WrongAnswer(
                user_id=owner_id,
                problem_id=prob_a_id,
                course_id=course_id,
                user_answer="A",
                correct_answer="B",
                explanation="指针保存地址",
                error_category="conceptual",
                mastered=False,
            ),
            ProblemSRS(
                user_id=owner_id,
                problem_id=prob_a_id,
                course_id=course_id,
                next_review_at=datetime.now(timezone.utc) - timedelta(hours=2),
                fsrs_stability=1.0,
                fsrs_difficulty=5.0,
                fsrs_state="review",
                total_reviews=1,
                total_correct=0,
            ),
        ])
        await db.commit()

    current_user_holder = {"user": SimpleNamespace(id=owner_id)}

    async def override_db():
        async with session_factory() as session:
            yield session

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())
    app.include_router(quiz_router, prefix="/api/quiz")
    app.include_router(wrong_answers_router, prefix="/api/wrong-answers")
    app.include_router(today_router, prefix="/api/today")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: current_user_holder["user"]

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "owner_id": owner_id,
            "other_user_id": other_user_id,
            "set_user": lambda uid: current_user_holder.__setitem__("user", SimpleNamespace(id=uid)),
            "course_id": course_id,
            "root_node_id": root_node_id,
            "child_a_id": child_a_id,
            "child_b_id": child_b_id,
            "empty_branch_id": empty_branch_id,
            "prob_a_id": prob_a_id,
            "prob_b_id": prob_b_id,
            "prob_tf_id": prob_tf_id,
            "prob_sa_id": prob_sa_id,
        }

    await engine.dispose()


@pytest.mark.asyncio
async def test_list_problems_filters_by_subtree_and_self(quiz_mgmt_env):
    client = quiz_mgmt_env["client"]
    cid = quiz_mgmt_env["course_id"]

    # 父节点含子章节 -> 4 题
    res_tree = await client.get(f"/api/quiz/{cid}", params={"content_node_id": str(quiz_mgmt_env["root_node_id"]), "include_descendants": "true"})
    assert res_tree.status_code == 200
    assert len(res_tree.json()) == 4

    # 父节点仅自身 -> 0 题
    res_self = await client.get(f"/api/quiz/{cid}", params={"content_node_id": str(quiz_mgmt_env["root_node_id"]), "include_descendants": "false"})
    assert res_self.status_code == 200
    assert res_self.json() == []

    # 子章节 A -> 3 题
    res_a = await client.get(f"/api/quiz/{cid}", params={"content_node_id": str(quiz_mgmt_env["child_a_id"])})
    assert res_a.status_code == 200
    assert {item["id"] for item in res_a.json()} == {
        str(quiz_mgmt_env["prob_a_id"]),
        str(quiz_mgmt_env["prob_tf_id"]),
        str(quiz_mgmt_env["prob_sa_id"]),
    }
    assert all(item["content_node_id"] == str(quiz_mgmt_env["child_a_id"]) for item in res_a.json())

    # 不存在节点 -> 404
    res_missing = await client.get(f"/api/quiz/{cid}", params={"content_node_id": str(uuid.uuid4())})
    assert res_missing.status_code == 404


@pytest.mark.asyncio
async def test_extract_parent_node_aggregates_descendants_and_empty_returns_422(quiz_mgmt_env):
    client = quiz_mgmt_env["client"]
    cid = quiz_mgmt_env["course_id"]
    called_node_ids: list[uuid.UUID] = []

    async def fake_extract(content, title, course_id, content_node_id, **kwargs):
        called_node_ids.append(content_node_id)
        return QuizExtractionOutcome(
            problems=[
                PracticeProblem(
                    course_id=course_id,
                    content_node_id=content_node_id,
                    question_type="tf",
                    question=f"关于{title}的测试题？",
                    options=None,
                    correct_answer="True",
                    explanation="测试解析",
                    difficulty_layer=1,
                )
            ],
            validated_count=1,
        )

    with (
        patch("routers.quiz_generation.ensure_llm_ready", new=AsyncMock()),
        patch("routers.quiz_generation.extract_questions", side_effect=fake_extract),
    ):
        # 短前言父节点 -> 自动聚合 child_a 和 child_b 出题
        res_parent = await client.post(
            "/api/quiz/extract",
            json={"course_id": str(cid), "content_node_id": str(quiz_mgmt_env["root_node_id"])},
        )
        assert res_parent.status_code == 200
        assert res_parent.json()["problems_created"] == 2
        assert called_node_ids == [quiz_mgmt_env["child_a_id"], quiz_mgmt_env["child_b_id"]]

        # 全空子树 -> 422 ValidationError
        res_empty = await client.post(
            "/api/quiz/extract",
            json={"course_id": str(cid), "content_node_id": str(quiz_mgmt_env["empty_branch_id"])},
        )
        assert res_empty.status_code == 422

        # 不存在节点 -> 404
        res_404 = await client.post(
            "/api/quiz/extract",
            json={"course_id": str(cid), "content_node_id": str(uuid.uuid4())},
        )
        assert res_404.status_code == 404


@pytest.mark.asyncio
async def test_problem_detail_patch_validation_and_ownership(quiz_mgmt_env):
    client = quiz_mgmt_env["client"]
    prob_a = quiz_mgmt_env["prob_a_id"]
    prob_b = quiz_mgmt_env["prob_b_id"]
    prob_tf = quiz_mgmt_env["prob_tf_id"]
    prob_sa = quiz_mgmt_env["prob_sa_id"]

    # GET 单题详情包含答案与解析
    detail_res = await client.get(f"/api/quiz/problems/{prob_a}")
    assert detail_res.status_code == 200
    assert detail_res.json()["correct_answer"] == "B"
    assert detail_res.json()["explanation"] == "指针保存内存地址。"

    # 仅改解析不触发 options 校验，且不清空其他字段
    patch_exp = await client.patch(f"/api/quiz/problems/{prob_a}", json={"explanation": "已修订解析"})
    assert patch_exp.status_code == 200
    assert patch_exp.json()["explanation"] == "已修订解析"
    assert patch_exp.json()["correct_answer"] == "B"

    # 显式传 question: null -> 422
    assert (await client.patch(f"/api/quiz/problems/{prob_a}", json={"question": None})).status_code == 422
    # mc 答案不在选项中 -> 422
    assert (await client.patch(f"/api/quiz/problems/{prob_a}", json={"correct_answer": "Z"})).status_code == 422
    # select_all 重复或非法选项 -> 422，合法大小写自动归一
    assert (await client.patch(f"/api/quiz/problems/{prob_b}", json={"correct_answer": "A,A"})).status_code == 422
    ok_sa = await client.patch(f"/api/quiz/problems/{prob_b}", json={"correct_answer": "b, a"})
    assert ok_sa.status_code == 200
    assert ok_sa.json()["correct_answer"] == "B,A"
    # tf 支持中文归一，非法值 422
    ok_tf = await client.patch(f"/api/quiz/problems/{prob_tf}", json={"correct_answer": "正确"})
    assert ok_tf.status_code == 200
    assert ok_tf.json()["correct_answer"] == "True"
    assert (await client.patch(f"/api/quiz/problems/{prob_tf}", json={"correct_answer": "maybe"})).status_code == 422
    # 数值题传非数字 -> 422
    assert (await client.patch(f"/api/quiz/problems/{prob_sa}", json={"correct_answer": "not-a-num"})).status_code == 422
    assert (await client.patch(f"/api/quiz/problems/{prob_sa}", json={"correct_answer": "8"})).status_code == 200

    # 跨用户不可读/改/删
    quiz_mgmt_env["set_user"](quiz_mgmt_env["other_user_id"])
    assert (await client.get(f"/api/quiz/problems/{prob_a}")).status_code == 404
    assert (await client.patch(f"/api/quiz/problems/{prob_a}", json={"explanation": "hack"})).status_code == 404
    assert (await client.delete(f"/api/quiz/problems/{prob_a}")).status_code == 404


@pytest.mark.asyncio
async def test_archive_and_batch_archive_remove_problem_from_all_downstream_views(quiz_mgmt_env):
    client = quiz_mgmt_env["client"]
    cid = quiz_mgmt_env["course_id"]
    prob_a = quiz_mgmt_env["prob_a_id"]
    prob_b = quiz_mgmt_env["prob_b_id"]
    prob_tf = quiz_mgmt_env["prob_tf_id"]

    # 归档前：今日队列和错题本均可见 prob_a
    assert len((await client.get(f"/api/wrong-answers/{cid}")).json()) == 1
    assert (await client.get(f"/api/wrong-answers/{cid}/stats")).json()["total"] == 1
    today_before = (await client.get("/api/today")).json()
    assert any(item.get("problem_id") == str(prob_a) for item in today_before["due"])

    # 单题归档（且第二次调用幂等）
    del_res = await client.delete(f"/api/quiz/problems/{prob_a}")
    assert del_res.status_code == 200
    assert del_res.json()["archived"] is True
    assert (await client.delete(f"/api/quiz/problems/{prob_a}")).status_code == 200

    # 归档后：详情/编辑/提交返回 404，且从题库、今日队列、错题本、错题统计全部消失
    assert (await client.get(f"/api/quiz/problems/{prob_a}")).status_code == 404
    assert (await client.post("/api/quiz/submit", json={"problem_id": str(prob_a), "user_answer": "B"})).status_code == 404
    assert all(item["id"] != str(prob_a) for item in (await client.get(f"/api/quiz/{cid}")).json())
    assert (await client.get(f"/api/wrong-answers/{cid}")).json() == []
    assert (await client.get(f"/api/wrong-answers/{cid}/stats")).json()["total"] == 0
    today_after = (await client.get("/api/today")).json()
    assert all(item.get("problem_id") != str(prob_a) for item in today_after["due"])

    # 批量归档 2 道题
    batch_res = await client.post(
        "/api/quiz/problems/batch-archive",
        json={"problem_ids": [str(prob_b), str(prob_tf)]},
    )
    assert batch_res.status_code == 200
    assert batch_res.json()["archived_count"] == 2
    remaining = (await client.get(f"/api/quiz/{cid}")).json()
    assert len(remaining) == 1
    assert remaining[0]["id"] == str(quiz_mgmt_env["prob_sa_id"])
