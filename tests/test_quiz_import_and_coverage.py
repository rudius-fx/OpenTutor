"""阶段 2A 后端测试：原题导入、文件安全校验、题源权重/分页筛选、笔记覆盖核对与 Obsidian 保护。"""

from __future__ import annotations

import io
import uuid
import zipfile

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
from services.ingestion.dispatch import replace_markdown_content_nodes
from services.practice.importer import MAX_IMPORT_FILE_BYTES, extract_text_from_upload_bytes


@pytest_asyncio.fixture
async def quiz_env(monkeypatch):
    from services.llm.providers.mock_client import MockLLMClient

    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: MockLLMClient())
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
        user = User(id=uuid.uuid4(), name="Learner", email="learner@example.com")
        seed_db.add(user)
        course = Course(id=uuid.uuid4(), user_id=user.id, name="高等数学与408")
        seed_db.add(course)
        # 知识节点
        note_node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="第3章 微分中值定理",
            level=0,
            order_index=0,
            content="洛必达法则适用于 0/0 和 ∞/∞ 型未定式。拉格朗日中值定理是导数应用的核心。",
            source_file="notes/ch3.md",
            source_type="markdown",
            content_category="notes",
        )
        # 非知识类考纲节点（必须被覆盖核对排除，不能误判为已覆盖）
        syllabus_node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="考试大纲",
            level=0,
            order_index=1,
            content="本学期考核范围：斯托克斯公式、红黑树旋转。",
            source_file="syllabus.md",
            source_type="markdown",
            content_category="syllabus",
        )
        seed_db.add_all([note_node, syllabus_node])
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
            "note_node": note_node,
        }

    await engine.dispose()


@pytest.mark.asyncio
async def test_import_items_dry_run_dedupe_and_coverage_audit(quiz_env):
    client: AsyncClient = quiz_env["client"]
    course = quiz_env["course"]

    payload = {
        "course_id": str(course.id),
        "dry_run": True,
        "items": [
            {
                "question": "应用洛必达法则求极限时，原式必须满足什么型？",
                "question_type": "mc",
                "options": {"A": "0/0或∞/∞", "B": "1+1", "C": "仅0/1", "D": "任意型"},
                "correct_answer": "A",
                "knowledge_points": ["洛必达法则"],
            },
            # 批内重复项应被跳过
            {
                "question": "应用洛必达法则求极限时，原式必须满足什么型？",
                "question_type": "mc",
                "options": {"A": "0/0或∞/∞", "B": "1+1"},
                "correct_answer": "A",
                "knowledge_points": ["洛必达法则"],
            },
            # 仅在考纲节点出现、未出现在知识笔记中 → 必须判为 uncovered
            {
                "question": "请证明斯托克斯公式在三维曲面上的成立条件。",
                "question_type": "free_response",
                "correct_answer": "使用格林公式与参数曲面变换。",
                "knowledge_points": ["斯托克斯公式"],
            },
        ],
    }

    # 1. dry_run=True 不落库
    preview_res = await client.post("/api/quiz/import", json=payload)
    assert preview_res.status_code == 200
    preview = preview_res.json()
    assert preview["dry_run"] is True
    assert preview["parsed_count"] == 3
    assert preview["created_count"] == 0
    assert preview["skipped_duplicates"] == 1
    assert len(preview["preview_items"]) == 2

    list_before = await client.get(f"/api/quiz/{course.id}")
    assert list_before.status_code == 200
    assert list_before.json() == []

    # 2. 正式导入
    payload["dry_run"] = False
    commit_res = await client.post("/api/quiz/import", json=payload)
    assert commit_res.status_code == 200
    data = commit_res.json()
    assert data["created_count"] == 2
    assert data["skipped_duplicates"] == 1
    assert data["coverage_summary"] == {"covered": 1, "uncovered": 1}

    by_q = {p["question"]: p for p in data["problems"]}
    q_cov = by_q["应用洛必达法则求极限时，原式必须满足什么型？"]
    q_uncov = by_q["请证明斯托克斯公式在三维曲面上的成立条件。"]

    # 题源权重与安全字段验证（ProblemResponse 不暴露 explanation 原文）
    assert q_cov["source"] == "imported"
    assert q_cov["source_category"] == "imported"
    assert q_cov["source_weight"] == 1.5
    assert q_cov["has_explanation"] is False
    assert "explanation" not in q_cov
    assert q_cov["note_coverage"]["status"] == "covered"
    assert "第3章 微分中值定理" in q_cov["note_coverage"]["matched_node_titles"]

    # 考纲节点被排除，斯托克斯公式标记为 uncovered（v0.38.0 free_response 归一化为 short_answer）
    assert q_uncov["question_type"] == "short_answer"
    assert q_uncov["note_coverage"]["status"] == "uncovered"
    assert "斯托克斯公式" in q_uncov["note_coverage"]["missing_concepts"]

    # 3. 再次导入相同题目应全部去重跳过
    dup_res = await client.post("/api/quiz/import", json=payload)
    assert dup_res.status_code == 200
    assert dup_res.json()["created_count"] == 0
    assert dup_res.json()["skipped_duplicates"] == 3


@pytest.mark.asyncio
async def test_import_csv_with_bom_and_numbered_text(quiz_env):
    client: AsyncClient = quiz_env["client"]
    course = quiz_env["course"]

    csv_content = (
        "\ufeff题干,题型,选项A,选项B,选项C,选项D,答案,解析,知识点\n"
        "拉格朗日中值定理要求函数在闭区间上连续且开区间上可导？,判断,,,,,对,定理基本条件,拉格朗日中值定理\n"
        "下列哪项用于处理 0/0 型极限？,单选,洛必达法则,牛顿法,冒泡排序,哈希表,A,,洛必达法则\n"
    )
    res_csv = await client.post(
        "/api/quiz/import-file",
        data={"course_id": str(course.id), "dry_run": "false"},
        files={"file": ("bank.csv", csv_content.encode("utf-8"), "text/csv")},
    )
    assert res_csv.status_code == 200
    body = res_csv.json()
    assert body["detected_format"] == "csv"
    assert body["created_count"] == 2
    assert body["coverage_summary"] == {"covered": 2, "uncovered": 0}

    md_text = (
        "1. 在虚拟内存系统中，页面置换算法中会出现 Belady 异常的是？\n"
        "A. LRU\n"
        "B. FIFO\n"
        "C. OPT\n"
        "D. Clock\n"
        "答案：B\n"
        "知识点：页面置换算法\n\n"
        "2. 设 f(x) 在 [a,b] 连续，求 f(x) 积分上限函数导数。\n"
        "答案：f(x)\n"
        "解析：微积分基本定理。\n"
    )
    res_md = await client.post(
        "/api/quiz/import",
        json={"course_id": str(course.id), "raw_text": md_text, "format": "text"},
    )
    assert res_md.status_code == 200
    assert res_md.json()["created_count"] == 2


@pytest.mark.asyncio
async def test_coverage_decision_and_batch_recheck_after_notes_added(quiz_env):
    client: AsyncClient = quiz_env["client"]
    course = quiz_env["course"]
    factory = quiz_env["factory"]

    res = await client.post(
        "/api/quiz/import",
        json={
            "course_id": str(course.id),
            "items": [
                {
                    "question": "红黑树插入后最多需要几次旋转？",
                    "question_type": "short_answer",
                    "correct_answer": "2",
                    "knowledge_points": ["红黑树旋转"],
                },
                {
                    "question": "勒贝格积分与黎曼积分的区别是什么？",
                    "question_type": "free_response",
                    "correct_answer": "测度论定义。",
                    "knowledge_points": ["勒贝格积分"],
                },
            ],
        },
    )
    assert res.status_code == 200
    probs = {p["question"]: p for p in res.json()["problems"]}
    p_rb = probs["红黑树插入后最多需要几次旋转？"]
    p_leb = probs["勒贝格积分与黎曼积分的区别是什么？"]

    # 用户裁决：红黑树 → 漏记（missing_note），勒贝格积分 → 超纲（out_of_scope）
    r1 = await client.patch(
        f"/api/quiz/problems/{p_rb['id']}/coverage",
        json={"status": "missing_note"},
    )
    assert r1.status_code == 200
    assert r1.json()["note_coverage"]["status"] == "missing_note"

    r2 = await client.patch(
        f"/api/quiz/problems/{p_leb['id']}/coverage",
        json={"status": "out_of_scope", "note": "考研数一不考测度论"},
    )
    assert r2.status_code == 200
    assert r2.json()["note_coverage"]["status"] == "out_of_scope"

    # 用户补写了一篇红黑树笔记后触发批量重检
    async with factory() as db:
        db.add(
            CourseContentTree(
                id=uuid.uuid4(),
                course_id=course.id,
                title="数据结构-红黑树",
                level=0,
                order_index=2,
                content="红黑树旋转包括左旋与右旋，插入修复最多 2 次旋转。",
                source_file="notes/rbtree.md",
                source_type="markdown",
                content_category="notes",
            )
        )
        await db.commit()

    recheck = await client.post(f"/api/quiz/{course.id}/check-note-coverage", json={})
    assert recheck.status_code == 200
    report = recheck.json()
    assert report["checked"] == 1
    assert report["covered"] == 1
    assert report["skipped_out_of_scope"] == 1

    # 确认红黑树已转为 covered，勒贝格积分仍保留 out_of_scope
    listed_out = await client.get(f"/api/quiz/{course.id}", params={"coverage_status": "out_of_scope"})
    assert len(listed_out.json()) == 1
    assert listed_out.json()[0]["id"] == p_leb["id"]


@pytest.mark.asyncio
async def test_list_problems_coverage_filter_pagination_does_not_truncate(quiz_env):
    client: AsyncClient = quiz_env["client"]
    course = quiz_env["course"]
    factory = quiz_env["factory"]

    # 构造 15 题：前 8 题 AI/covered，后 7 题 imported/uncovered（验证 SQL 不提前 limit 截断）
    async with factory() as db:
        for i in range(15):
            is_uncov = i >= 8
            db.add(
                PracticeProblem(
                    id=uuid.uuid4(),
                    course_id=course.id,
                    question_type="tf",
                    question=f"测试分页题目 #{i}",
                    correct_answer="True",
                    order_index=i,
                    source="imported" if is_uncov else "generated",
                    problem_metadata={
                        "note_coverage": {
                            "status": "uncovered" if is_uncov else "covered",
                            "matched_node_ids": [],
                            "matched_node_titles": [],
                            "matched_keywords": [],
                            "missing_concepts": ["未知考点"] if is_uncov else [],
                        }
                    },
                )
            )
        await db.commit()

    res = await client.get(
        f"/api/quiz/{course.id}",
        params={"coverage_status": "uncovered", "offset": 2, "limit": 3},
    )
    assert res.status_code == 200
    items = res.json()
    assert [item["order_index"] for item in items] == [10, 11, 12]

    res_ai = await client.get(f"/api/quiz/{course.id}", params={"source": "ai_generated"})
    assert len(res_ai.json()) == 8


@pytest.mark.asyncio
async def test_file_import_security_guards():
    # 1. 伪装 PDF 签名被拒
    with pytest.raises(AppError) as exc_pdf:
        await extract_text_from_upload_bytes("fake.pdf", b"PK\x03\x04not-a-pdf")
    assert exc_pdf.value.status == 422

    # 2. 非法 .docx 结构（缺少 word/ 目录）被拒
    bad_zip = io.BytesIO()
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("evil.txt", "hello")
    with pytest.raises(AppError) as exc_docx:
        await extract_text_from_upload_bytes("bad.docx", bad_zip.getvalue())
    assert exc_docx.value.status == 422

    # 3. 超过 10MB 直接拦截
    with pytest.raises(AppError) as exc_big:
        await extract_text_from_upload_bytes("big.txt", b"a" * (MAX_IMPORT_FILE_BYTES + 1))
    assert exc_big.value.status == 422


@pytest.mark.asyncio
async def test_obsidian_markdown_replace_preserves_and_relinks_imported_problems(quiz_env):
    factory = quiz_env["factory"]
    course = quiz_env["course"]
    note_node = quiz_env["note_node"]

    imported_id = uuid.uuid4()
    ai_id = uuid.uuid4()

    async with factory() as db:
        db.add_all(
            [
                PracticeProblem(
                    id=imported_id,
                    course_id=course.id,
                    content_node_id=note_node.id,
                    question_type="tf",
                    question="用户导入真题：洛必达法则条件",
                    correct_answer="True",
                    source="imported",
                    source_owner="user",
                    locked=True,
                ),
                PracticeProblem(
                    id=ai_id,
                    course_id=course.id,
                    content_node_id=note_node.id,
                    question_type="tf",
                    question="AI 生成题：可归档旧题",
                    correct_answer="True",
                    source="generated",
                    source_owner="ai",
                    locked=False,
                ),
            ]
        )
        await db.commit()

    # 触发 Obsidian 同名 Markdown 替换并开启 archive_old_problems=True
    async with factory() as db:
        result = await replace_markdown_content_nodes(
            db,
            course_id=course.id,
            source_file="notes/ch3.md",
            normalized_content="# 第3章 微分中值定理\n\n更新后的洛必达法则笔记。",
            archive_old_problems=True,
        )
        await db.commit()

        assert result["archived_problems"] == 1
        assert result["nodes_updated"] == 1

        imported_row = await db.get(PracticeProblem, imported_id)
        ai_row = await db.get(PracticeProblem, ai_id)

        # AI 题已归档，用户导入原题未归档且原地保留原节点 ID（M1a 身份稳定 Upsert）
        assert ai_row.is_archived is True
        assert ai_row.content_node_id is None
        assert imported_row.is_archived is False
        assert imported_row.content_node_id == note_node.id
        new_node = await db.get(CourseContentTree, imported_row.content_node_id)
        assert new_node is not None
        assert new_node.title == "第3章 微分中值定理"
        assert new_node.retired_at is None


@pytest.mark.asyncio
async def test_plain_text_import_defaults_to_llm_and_falls_back_cleanly_to_rules(quiz_env, monkeypatch):
    import json
    from services.llm.providers.mock_client import MockLLMClient

    client: AsyncClient = quiz_env["client"]
    course = quiz_env["course"]

    sample_text = (
        "一、选择题（基础语法与程序阅读）\n"
        "1. 标识符与基础概念\n"
        "以下选项中不合法的用户标识符是（ ）。\n"
        "A. _abc　　B. abc123　　C. 123abc　　D. Abc\n\n"
        "答案：C。C语言标识符不能以数字开头。\n\n"
        "三、编程题（算法与综合应用）\n"
        "题型1：循环与递归（基础算法）\n"
        "题目：求 1 到 100 的累加和。\n"
        "参考代码（循环）：\n"
        "int main() { return 0; }\n"
    )

    # 1. 真实 LLM 可用时，纯文本导入默认优先走 LLM，完整提取解析与考点
    class _StubImportLLM:
        provider_name = "deepseek"

        async def chat(self, _sys: str, _user: str, images=None, **_kwargs):
            return json.dumps(
                [
                    {
                        "question_type": "mc",
                        "question": "以下选项中不合法的用户标识符是（ ）。",
                        "options": {"A": "_abc", "B": "abc123", "C": "123abc", "D": "Abc"},
                        "correct_answer": "C",
                        "explanation": "C语言标识符不能以数字开头。",
                        "knowledge_points": ["标识符"],
                        "difficulty_layer": 1,
                    },
                    {
                        "question_type": "coding",
                        "question": "求 1 到 100 的累加和。",
                        "options": None,
                        "correct_answer": "int main() { return 0; }",
                        "explanation": "使用 for 循环遍历累加。",
                        "knowledge_points": ["循环与递归"],
                        "difficulty_layer": 1,
                    },
                ],
                ensure_ascii=False,
            ), {"input_tokens": 50, "output_tokens": 80}

    monkeypatch.setattr("services.practice.importer.get_llm_client", lambda: _StubImportLLM())
    res_llm = await client.post(
        "/api/quiz/import",
        json={"course_id": str(course.id), "raw_text": sample_text, "dry_run": True},
    )
    assert res_llm.status_code == 200
    body_llm = res_llm.json()
    assert body_llm["parser_used"] == "llm"
    assert len(body_llm["preview_items"]) == 2
    assert body_llm["preview_items"][0]["correct_answer"] == "C"
    assert body_llm["preview_items"][0]["explanation"] == "C语言标识符不能以数字开头。"
    assert body_llm["preview_items"][0]["knowledge_points"] == ["标识符"]
    assert body_llm["preview_items"][1]["question_type"] == "coding"

    # 2. LLM 为 Mock 时，自动降级到加固后的规则切分器：不把「一、选择题」当题，正确拆出解析与题型1
    monkeypatch.setattr("services.practice.importer.get_llm_client", lambda: MockLLMClient())
    res_fallback = await client.post(
        "/api/quiz/import",
        json={"course_id": str(course.id), "raw_text": sample_text, "dry_run": True},
    )
    assert res_fallback.status_code == 200
    body_fb = res_fallback.json()
    assert body_fb["parser_used"] == "rules_fallback"
    assert "llm_parser_unavailable_fallback_to_rules" in body_fb["warnings"]
    assert len(body_fb["preview_items"]) == 2
    assert all("一、选择题" not in item["question"] for item in body_fb["preview_items"])
    assert body_fb["preview_items"][0]["correct_answer"] == "C"
    assert body_fb["preview_items"][0]["explanation"] == "C语言标识符不能以数字开头。"
    assert body_fb["preview_items"][1]["question_type"] == "coding"


@pytest.mark.asyncio
async def test_semantic_and_offline_coverage_recognizes_string_null_terminator(quiz_env, monkeypatch):
    import json
    from services.llm.providers.mock_client import MockLLMClient

    client: AsyncClient = quiz_env["client"]
    course = quiz_env["course"]
    factory = quiz_env["factory"]

    # 模拟用户真实的 C 语言《字符串》笔记（未直写“字符串结束符”五字，但明确讲了 '\0'）
    async with factory() as db:
        db.add(
            CourseContentTree(
                id=uuid.uuid4(),
                course_id=course.id,
                title="字符串",
                level=0,
                order_index=10,
                content="在c当中没有所谓的字符串类型，当一个字符数组的最后一项为 0 或 '\\0' 时意味着这个字符数组为字符串。",
                source_file="notes/c_basic.md",
                source_type="markdown",
                content_category="notes",
            )
        )
        await db.commit()

    # 1. 离线兜底（Mock LLM）：考点为「字符串结束符」「字符串存储」+ 答案 '\0' → 词干+代码锚点共现命中《字符串》
    monkeypatch.setattr("services.practice.note_coverage.get_llm_client", lambda: MockLLMClient())
    imp_res = await client.post(
        "/api/quiz/import",
        json={
            "course_id": str(course.id),
            "items": [
                {
                    "question": "C语言中，字符串在内存中存储时，末尾会被系统自动加上字符 _____ 作为结束标志。",
                    "question_type": "fill_blank",
                    "correct_answer": "'\\0'",
                    "knowledge_points": ["字符串结束符", "字符串存储"],
                },
                {
                    "question": "全局变量存放在内存的 _____。",
                    "question_type": "fill_blank",
                    "correct_answer": "静态存储区",
                    "knowledge_points": ["全局变量", "存储区域"],
                },
            ],
        },
    )
    assert imp_res.status_code == 200
    probs = {p["correct_answer"] if "correct_answer" in p else p["question"]: p for p in imp_res.json()["problems"]}
    p_str = next(p for p in probs.values() if "字符串" in p["question"])
    p_glob = next(p for p in probs.values() if "全局变量" in p["question"])

    assert p_str["note_coverage"]["status"] == "covered"
    assert "字符串" in p_str["note_coverage"]["matched_node_titles"]
    assert p_glob["note_coverage"]["status"] == "uncovered"

    # 2. 真实 LLM 语义核对：校验短编号映射与幻觉防护（编造 N999 不应被判 covered）
    class _StubCoverageLLM:
        provider_name = "deepseek"

        async def chat(self, _sys: str, user_msg: str, images=None):
            import re

            m = re.search(r"\[(N\d+)\][^\n]*字符串", _sys + "\n" + user_msg)
            str_ref = m.group(1) if m else "N1"
            return json.dumps(
                [
                    {
                        "problem_id": p_str["id"],
                        "status": "covered",
                        "matched_node_refs": [str_ref],
                        "matched_keywords": ["字符串结束符"],
                        "missing_concepts": [],
                        "reason": "笔记《字符串》已说明字符数组末尾 '\\0' 为字符串结束标志。",
                    },
                    {
                        "problem_id": p_glob["id"],
                        "status": "covered",  # 故意测试幻觉：引用不存在的 N999 必须被强制回退为 uncovered
                        "matched_node_refs": ["N999"],
                        "matched_keywords": ["全局变量"],
                        "missing_concepts": [],
                        "reason": "幻觉测试",
                    },
                ],
                ensure_ascii=False,
            ), {"input_tokens": 100, "output_tokens": 80}

    monkeypatch.setattr("services.practice.note_coverage.get_llm_client", lambda: _StubCoverageLLM())
    recheck = await client.post(f"/api/quiz/{course.id}/check-note-coverage", json={"use_llm": True})
    assert recheck.status_code == 200
    by_id = {item["problem_id"]: item["note_coverage"] for item in recheck.json()["items"]}
    assert by_id[p_str["id"]]["status"] == "covered"
    assert "字符串" in by_id[p_str["id"]]["matched_node_titles"]
    assert "结束标志" in (by_id[p_str["id"]]["note"] or "")
    # 幻觉 N999 被拦截，强制回退为 uncovered
    assert by_id[p_glob["id"]]["status"] == "uncovered"
    assert by_id[p_glob["id"]]["matched_node_ids"] == []
