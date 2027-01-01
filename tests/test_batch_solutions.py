"""v0.9.1 批量一次性生成答案与解析测试。

覆盖：
1. 导入混合缺漏题（无答案单选/填空/判断、有答案缺解析、完整原题、数值 0 答案）：1 次 LLM 调用补全且绝不覆写原文；
2. 15 题导入分 2 批（10+5），非 15 次调用；
3. 离线 / MockLLMClient 降级：缺答案客观题移入 failed_items 且不残留于 preview_items，有答案缺解析题照常入库；
4. 非法 AI 答案守卫（非法 mc 键、无 options 的脏 mc 题、数值题非数字答案）；
5. AI 出题 _prepare_question_batch 批量 1 次修复多道不合格题 + knowledge_points 与元数据透传；
6. 对话生成题 save_generated_quiz 1 次批量补全缺漏解析 + prepare_generated_questions 默认无隐式网络副作用；
7. 课程存量题库 POST /{course_id}/batch-complete-solutions：一次性补齐、0 缺漏 0 调用、Mock 503、max_problems 截断。
"""

from __future__ import annotations

import json
import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from libs.exceptions import AppError
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from models.user import User
from routers import quiz as quiz_router
from services.auth.dependency import get_current_user
from services.llm.providers.mock_client import MockLLMClient
from services.parser.quiz import (
    _prepare_question_batch,
    extract_questions,
    prepare_generated_questions,
)
from services.practice.explanation_service import SolutionTarget, batch_complete_solutions


class _StubLLMClient:
    """可记录调用次数的假真实 LLM 客户端。"""

    provider_name = "deepseek"

    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    async def chat(self, system_prompt: str, user_message: str):
        self.calls.append((system_prompt, user_message))
        return self._handler(system_prompt, user_message, len(self.calls)), {}


@pytest_asyncio.fixture
async def batch_env(monkeypatch):
    # 默认隔离外部 LLM，避免受本地 .env 影响
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: MockLLMClient())
    monkeypatch.setattr("services.practice.note_coverage.get_llm_client", lambda: MockLLMClient())
    monkeypatch.setattr("services.content.chapter_assignment.get_llm_client", lambda: MockLLMClient())

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as seed_db:
        user = User(id=uuid.uuid4(), name="Learner", email="batch@example.com")
        seed_db.add(user)
        course = Course(id=uuid.uuid4(), user_id=user.id, name="C语言程序设计")
        seed_db.add(course)
        node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="字符串与指针",
            level=0,
            order_index=0,
            content="C语言中字符串以空字符 '\\0' 结束，ASCII 码值为 0。",
            source_file="notes/string.md",
            source_type="markdown",
            content_category="notes",
        )
        seed_db.add(node)
        await seed_db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "code": exc.code})

    app.include_router(quiz_router.router, prefix="/api/quiz")

    async def _override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "factory": factory,
            "user": user,
            "course": course,
            "node": node,
        }

    await engine.dispose()


@pytest.mark.asyncio
async def test_import_batch_completes_missing_answers_and_explanations_in_one_call(batch_env, monkeypatch):
    """6 道混合缺漏题（含无答案单选/填空/判断、数值 0、自带答案/解析）仅 1 次 LLM 调用且绝不覆写原文。"""
    client: AsyncClient = batch_env["client"]
    course = batch_env["course"]
    factory = batch_env["factory"]

    def _handler(_sys: str, user_msg: str, _call_no: int) -> str:
        payload = json.loads(user_msg)
        # 完整原题（第 5 题）不应发给 LLM
        assert len(payload["problems"]) == 5
        responses = []
        for item in payload["problems"]:
            pid = item["id"]
            if pid == "1":
                responses.append({"id": pid, "correct_answer": "C", "explanation": "标识符不能以数字开头，因此选 C。"})
            elif pid == "2":
                responses.append({"id": pid, "correct_answer": "'\\0'", "explanation": "C 字符串末尾自动补 '\\0' 作为结束标志。"})
            elif pid == "3":
                responses.append({"id": pid, "correct_answer": False, "explanation": "字符数组不带 '\\0' 不等价于字符串。"})
            elif pid == "4":
                # 故意尝试篡改已有答案，验证系统严格不覆写
                responses.append({"id": pid, "correct_answer": "B", "explanation": "A 正确，因为指针存储的是变量地址。"})
            elif pid == "6":
                responses.append({"id": pid, "correct_answer": 0, "explanation": "空字符 '\\0' 的 ASCII 码值为 0。"})
        return json.dumps(responses, ensure_ascii=False)

    stub = _StubLLMClient(_handler)
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: stub)

    items = [
        {
            "question": "以下哪个是合法的 C 语言标识符？",
            "options": {"A": "2abc", "B": "int", "C": "_abc", "D": "a-b"},
        },
        {
            # 无显式 question_type 且无答案：必须推断为 fill_blank 而非 free_response
            "question": "C 语言中，字符串末尾会自动加上 _____ 作为结束标志。",
        },
        {
            "question_type": "tf",
            "question": "任何 char 数组都可以直接当成字符串传给 strlen。",
        },
        {
            "question_type": "mc",
            "question": "指针变量中存放的是什么？",
            "options": {"A": "内存地址", "B": "变量值", "C": "变量名", "D": "数据类型"},
            "correct_answer": "A",
        },
        {
            "question_type": "tf",
            "question": "main 函数是 C 程序的入口函数。",
            "correct_answer": "True",
            "explanation": "原题自带解析，绝不能被覆写。",
        },
        {
            "question_type": "short_answer",
            "question": "空字符 '\\0' 对应的整数 ASCII 码值是多少？",
        },
    ]

    # 先预览：不调补全 LLM，允许无答案题通过并标记 missing_answer
    dry_resp = await client.post(
        "/api/quiz/import",
        json={"course_id": str(course.id), "items": items, "dry_run": True, "check_coverage": False},
    )
    assert dry_resp.status_code == 200
    dry_data = dry_resp.json()
    assert len(stub.calls) == 0
    assert len(dry_data["preview_items"]) == 6
    assert dry_data["preview_items"][0]["missing_answer"] is True
    assert dry_data["preview_items"][1]["question_type"] == "fill_blank"
    assert dry_data["preview_items"][4]["missing_answer"] is False

    # 正式导入：1 次批量 LLM 调用补齐全部缺漏项
    resp = await client.post(
        "/api/quiz/import",
        json={"course_id": str(course.id), "items": items, "dry_run": False, "check_coverage": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(stub.calls) == 1
    assert data["created_count"] == 6
    assert data["failed_items"] == []
    assert data["solutions_completed"] == {"answers": 4, "explanations": 5}

    async with factory() as db:
        rows = list(
            (
                await db.execute(
                    select(PracticeProblem)
                    .where(PracticeProblem.course_id == course.id)
                    .order_by(PracticeProblem.order_index)
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 6
    assert rows[0].correct_answer == "C"
    assert rows[0].problem_metadata["answer_source"] == "ai_generated"
    assert rows[0].problem_metadata["explanation_source"] == "ai_cached"

    assert rows[1].question_type == "fill_blank"
    assert rows[1].correct_answer == "'\\0'"

    # bool False 必须规范化为 "False" 不被吞噬
    assert rows[2].correct_answer == "False"

    # 原文自带答案 A 严格不被模型返回的 B 覆写
    assert rows[3].correct_answer == "A"
    assert rows[3].problem_metadata["answer_source"] == "provided"
    assert rows[3].problem_metadata["explanation_source"] == "ai_cached"

    # 完整原题严格不被覆写
    assert rows[4].explanation == "原题自带解析，绝不能被覆写。"
    assert rows[4].problem_metadata["answer_source"] == "provided"
    assert rows[4].problem_metadata["explanation_source"] == "provided"

    # 数值 0 必须保留为 "0" 不被吞噬
    assert rows[5].correct_answer == "0"


@pytest.mark.asyncio
async def test_import_15_missing_explanations_uses_two_batches(batch_env, monkeypatch):
    """15 道缺解析题按每批 10 题拆分，仅触发 2 次 LLM 调用而非 15 次。"""
    client: AsyncClient = batch_env["client"]
    course = batch_env["course"]

    def _handler(_sys: str, user_msg: str, _call_no: int) -> str:
        payload = json.loads(user_msg)
        return json.dumps(
            [
                {"id": item["id"], "correct_answer": None, "explanation": f"第 {item['id']} 题的标准解析说明。"}
                for item in payload["problems"]
            ],
            ensure_ascii=False,
        )

    stub = _StubLLMClient(_handler)
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: stub)

    distinct_topics = [
        "局部变量在离开作用域后栈帧会被回收，不能返回其地址",
        "sizeof 运算符在编译阶段求值，不会执行操作数中的副作用表达式",
        "const 修饰的只读变量不能作为左值直接重新赋值",
        "指针加一移动的字节数取决于所指向类型的字节大小",
        "字符数组以空字符作为字符串结束标志而非保存长度前缀",
        "结构体成员在内存中按自然对齐规则排布，可能产生填充字节",
        "联合体所有成员共享同一段起始内存空间",
        "递归函数必须包含明确的终止条件以防止调用栈溢出",
        "静态局部变量仅在首次执行初始化一次并保留至程序结束",
        "位运算符左移一位在无溢出前提下等价于乘以二",
        "动态分配的堆内存需要显式释放以避免长期运行产生泄漏",
        "函数参数采用值传递时形参修改不会影响实参原值",
        "二维数组在内存中按行主序连续排布存储",
        "预处理宏在编译前执行纯文本替换而不做类型检查",
        "枚举常量默认从零开始依次递增编号",
    ]
    items = [
        {
            "question_type": "tf",
            "question": f"{topic}。",
            "correct_answer": "True",
        }
        for topic in distinct_topics
    ]
    total_items = len(items)
    resp = await client.post(
        "/api/quiz/import",
        json={"course_id": str(course.id), "items": items, "dry_run": False, "check_coverage": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(stub.calls) == 2
    assert data["created_count"] == total_items
    assert data["solutions_completed"] == {"answers": 0, "explanations": total_items}


@pytest.mark.asyncio
async def test_import_offline_degrades_gracefully_and_separates_preview_from_failed(batch_env):
    """Mock LLM 环境下：无答案客观题安全进入 failed_items 且不出现在 preview_items；有答案缺解析题照常入库。"""
    client: AsyncClient = batch_env["client"]
    course = batch_env["course"]

    resp = await client.post(
        "/api/quiz/import",
        json={
            "course_id": str(course.id),
            "dry_run": False,
            "check_coverage": False,
            "items": [
                {
                    "question": "无答案单选题在离线环境下应被复检拦截？",
                    "options": {"A": "选项1", "B": "选项2"},
                },
                {
                    "question_type": "tf",
                    "question": "有答案但缺解析的判断题在离线环境下可照常入库。",
                    "correct_answer": "True",
                },
            ],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["created_count"] == 1
    assert len(data["failed_items"]) == 1
    assert data["failed_items"][0]["index"] == 1
    assert len(data["preview_items"]) == 1
    assert data["preview_items"][0]["index"] == 2
    assert data["problems"][0]["has_explanation"] is False
    assert "batch_solutions_llm_unavailable" in data["warnings"]


@pytest.mark.asyncio
async def test_batch_complete_rejects_invalid_mc_empty_options_and_bad_number(monkeypatch):
    """强校验：非法 mc 选项键、options 为空的脏 mc 题、数值题非数字答案均被丢弃不写脏数据。"""

    def _handler(_sys: str, _user_msg: str, _call_no: int) -> str:
        return json.dumps(
            {
                "solutions": [
                    {"id": "bad-mc", "correct_answer": "Z", "explanation": "有效解析文本长度足够。"},
                    {"id": "no-opts-mc", "correct_answer": "A", "explanation": "有效解析文本长度足够。"},
                    {"id": "bad-num", "correct_answer": "about five", "explanation": "有效解析文本长度足够。"},
                    {"id": "good-num", "correct_answer": 0, "explanation": "结果为数值零，完全合法。"},
                ]
            },
            ensure_ascii=False,
        )

    stub = _StubLLMClient(_handler)
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: stub)

    outcome = await batch_complete_solutions(
        [
            SolutionTarget(
                item_id="bad-mc",
                question_type="mc",
                question="单选题",
                options={"A": "一", "B": "二"},
                need_answer=True,
                need_explanation=True,
            ),
            SolutionTarget(
                item_id="no-opts-mc",
                question_type="mc",
                question="脏无选项单选题",
                options=None,
                need_answer=True,
                need_explanation=True,
            ),
            SolutionTarget(
                item_id="bad-num",
                question_type="short_answer",
                question="数值题一",
                need_answer=True,
                need_explanation=True,
                answer_type="number",
            ),
            SolutionTarget(
                item_id="good-num",
                question_type="short_answer",
                question="数值题二",
                need_answer=True,
                need_explanation=True,
                answer_type="number",
            ),
        ]
    )
    assert outcome.llm_calls == 1
    assert outcome.patches["bad-mc"].correct_answer is None
    assert outcome.patches["no-opts-mc"].correct_answer is None
    assert outcome.patches["bad-num"].correct_answer is None
    assert outcome.patches["good-num"].correct_answer == "0"


@pytest.mark.asyncio
async def test_prepare_question_batch_repairs_multiple_invalid_questions_in_one_call(monkeypatch):
    """AI 出题 3 道校验失败题只发起 1 次批量修复调用，且落库透传 knowledge_points 与来源元数据。"""
    course_id = uuid.uuid4()

    def _handler(_sys: str, user_msg: str, call_no: int) -> str:
        if call_no == 1:
            # 初次出题：3 道题故意缺少 explanation 触发校验失败
            return json.dumps(
                [
                    {
                        "question_type": "mc",
                        "question": "关于栈的数据结构特点，下列说法正确的是？",
                        "options": {"A": "先进先出", "B": "后进先出", "C": "随机访问", "D": "无顺序"},
                        "correct_answer": "B",
                        "explanation": "",
                        "knowledge_points": ["栈", "LIFO"],
                        "difficulty_layer": 1,
                    },
                    {
                        "question_type": "tf",
                        "question": "队列遵循先进先出（FIFO）的原则。",
                        "options": None,
                        "correct_answer": "True",
                        "explanation": "",
                        "knowledge_points": ["队列"],
                        "difficulty_layer": 1,
                    },
                    {
                        "question_type": "fill_blank",
                        "question": "二叉树中度为 0 的节点称为 _____ 节点。",
                        "options": None,
                        "correct_answer": "叶子",
                        "explanation": "",
                        "knowledge_points": ["二叉树"],
                        "difficulty_layer": 1,
                    },
                ],
                ensure_ascii=False,
            )
        # 第 2 次调用（批量修复）：一次性修好 3 道题
        payload = json.loads(user_msg)
        assert len(payload["invalid_questions"]) == 3
        repaired = []
        for entry in payload["invalid_questions"]:
            q = dict(entry["question"])
            q["id"] = entry["id"]
            q["explanation"] = f"完整详细解析：针对题目 {entry['id']} 的原理解释。"
            repaired.append(q)
        return json.dumps(repaired, ensure_ascii=False)

    stub = _StubLLMClient(_handler)
    monkeypatch.setattr("services.parser.quiz.get_llm_client", lambda: stub)

    outcome = await extract_questions("栈是后进先出结构，队列是先进先出结构，二叉树度为0的是叶子节点。" * 5, "数据结构基础", course_id)
    # 1 次出题 + 1 次批量修复 = 总计 2 次（绝不是 1 + 3 = 4 次）
    assert len(stub.calls) == 2
    assert len(outcome.problems) == 3
    assert outcome.repaired_count == 3
    assert outcome.problems[0].knowledge_points == ["栈", "LIFO"]
    assert outcome.problems[0].problem_metadata["answer_source"] == "ai_generated"
    assert outcome.problems[0].problem_metadata["explanation_source"] == "ai_cached"


@pytest.mark.asyncio
async def test_save_generated_quiz_batch_completes_missing_explanation_and_preserves_metadata(batch_env, monkeypatch):
    """对话生成题保存时一次性补全缺失解析并保留来源元数据；直接调 prepare_generated_questions 默认无网络副作用。"""
    client: AsyncClient = batch_env["client"]
    course = batch_env["course"]
    factory = batch_env["factory"]

    raw_payload = json.dumps(
        [
            {
                "question_type": "tf",
                "question": "C 语言中字符串常量存储在只读区且以空字符结尾。",
                "options": None,
                "correct_answer": "True",
                "explanation": "",
                "knowledge_points": ["字符串常量"],
                "difficulty_layer": 1,
            }
        ],
        ensure_ascii=False,
    )

    def _handler(_sys: str, user_msg: str, _call_no: int) -> str:
        payload = json.loads(user_msg)
        return json.dumps(
            [
                {
                    "id": item["id"],
                    "correct_answer": None,
                    "explanation": "字符串字面量末尾自带 '\\0' 并位于只读数据区。",
                }
                for item in payload["problems"]
            ],
            ensure_ascii=False,
        )

    stub = _StubLLMClient(_handler)
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: stub)

    # 默认 auto_complete_solutions=False：纯校验，0 次网络调用
    pure = await prepare_generated_questions(raw_content=raw_payload, title="字符串")
    assert len(stub.calls) == 0
    assert len(pure.questions) == 0

    # 走保存路由（auto_complete_solutions=True）：1 次批量补全后成功落库
    resp = await client.post(
        "/api/quiz/save-generated",
        json={"course_id": str(course.id), "raw_content": raw_payload, "title": "字符串练习"},
    )
    assert resp.status_code == 200
    assert len(stub.calls) == 1
    assert resp.json()["saved"] == 1

    async with factory() as db:
        saved = (await db.execute(select(PracticeProblem).where(PracticeProblem.course_id == course.id))).scalar_one()
    assert saved.explanation == "字符串字面量末尾自带 '\\0' 并位于只读数据区。"
    assert saved.knowledge_points == ["字符串常量"]
    assert saved.problem_metadata["answer_source"] == "ai_generated"
    assert saved.problem_metadata["explanation_source"] == "ai_cached"


@pytest.mark.asyncio
async def test_course_batch_complete_solutions_endpoint_end_to_end(batch_env, monkeypatch):
    """存量题库端点：Mock 时有缺漏返回 503；真 LLM 时 1 次调用补齐（含大题）；二次调用 0 缺漏 0 调用；支持 max_problems 截断。"""
    client: AsyncClient = batch_env["client"]
    course = batch_env["course"]
    factory = batch_env["factory"]

    async with factory() as db:
        p1 = PracticeProblem(
            course_id=course.id,
            question_type="mc",
            question="存量缺解析单选题",
            options={"A": "一", "B": "二"},
            correct_answer="A",
            explanation=None,
            source="imported",
            problem_metadata={"answer_source": "provided"},
            order_index=1,
        )
        p2 = PracticeProblem(
            course_id=course.id,
            question_type="free_response",
            question="存量缺答案与解析大题：请推导牛顿-莱布尼茨公式。",
            options=None,
            correct_answer=None,
            explanation=None,
            source="imported",
            problem_metadata={},
            order_index=2,
        )
        p3 = PracticeProblem(
            course_id=course.id,
            question_type="tf",
            question="存量已完整判断题",
            options=None,
            correct_answer="True",
            explanation="已有解析。",
            source="imported",
            problem_metadata={"answer_source": "provided", "explanation_source": "provided"},
            order_index=3,
        )
        db.add_all([p1, p2, p3])
        await db.commit()

    # 1. MockLLMClient + 存在缺漏 → 503
    mock_resp = await client.post(f"/api/quiz/{course.id}/batch-complete-solutions", json={})
    assert mock_resp.status_code == 503

    # 2. 切真 LLM + max_problems=1 截断 → 只处理 1 题且 remaining_missing == 1
    def _handler(_sys: str, user_msg: str, _call_no: int) -> str:
        payload = json.loads(user_msg)
        return json.dumps(
            [
                {
                    "id": item["id"],
                    "correct_answer": "参考推导步骤：构造变上限积分函数并求导。" if item["need_answer"] else None,
                    "explanation": "批量补全的详细解析文本。",
                }
                for item in payload["problems"]
            ],
            ensure_ascii=False,
        )

    stub = _StubLLMClient(_handler)
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: stub)

    part_resp = await client.post(
        f"/api/quiz/{course.id}/batch-complete-solutions",
        json={"max_problems": 1},
    )
    assert part_resp.status_code == 200
    part_data = part_resp.json()
    assert part_data["missing_found"] == 2
    assert part_data["checked"] == 1
    assert part_data["updated_problems"] == 1
    assert part_data["remaining_missing"] == 1
    assert part_data["llm_calls"] == 1

    # 3. 补完剩余 1 题（free_response 补齐答案与解析）
    rest_resp = await client.post(f"/api/quiz/{course.id}/batch-complete-solutions", json={})
    assert rest_resp.status_code == 200
    rest_data = rest_resp.json()
    assert rest_data["missing_found"] == 1
    assert rest_data["updated_problems"] == 1
    assert rest_data["filled_answers"] == 1
    assert rest_data["filled_explanations"] == 1
    assert rest_data["remaining_missing"] == 0
    assert len(stub.calls) == 2

    # 4. 再次调用（即使切回 MockLLMClient）：0 缺漏直接 200 且 0 次 LLM 调用
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: MockLLMClient())
    noop_resp = await client.post(f"/api/quiz/{course.id}/batch-complete-solutions", json={})
    assert noop_resp.status_code == 200
    noop_data = noop_resp.json()
    assert noop_data["missing_found"] == 0
    assert noop_data["checked"] == 0
    assert noop_data["skipped_complete"] == 3
    assert noop_data["llm_calls"] == 0
