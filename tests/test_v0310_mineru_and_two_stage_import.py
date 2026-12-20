"""v0.31.0 MinerU Open API v4、章节题型清洗、四级同构题答匹配与无答案题保留后端测试。"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import uuid
import zipfile

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from libs.exceptions import PermissionDeniedError, ValidationError
from main import app
from models.course import Course
from models.practice import PracticeProblem
from routers import auth as auth_routes
from services import chunked_upload
from services.auth import dependency, jwt as token_service
from services.import_center import mineru_client, pipeline as import_pipeline
from services.import_center.chapter_alignment import (
    extract_chapters_from_text,
    extract_section_spans,
)
from services.import_center.qa_matcher import (
    extract_answer_entries,
    match_questions_with_answers,
)
from services.llm import local_config
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-v0310-mineru-two-stage-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "v0310_owner@example.com"
PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0310.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    auth_settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="single_user",
        guest_access_enabled=True,
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", auth_settings)
    monkeypatch.setattr(dependency, "settings", auth_settings)
    monkeypatch.setattr(token_service, "settings", auth_settings)
    monkeypatch.setattr(chunked_upload.settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(chunked_upload, "CHUNK_SIZE_BYTES", 4096)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory, upload_dir=upload_dir)
    finally:
        await import_pipeline.cancel_all_unified_import_jobs()
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _setup_owner_and_course(api) -> tuple[uuid.UUID, uuid.UUID, dict[str, str]]:
    reg = await api.client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": PASSWORD, "name": "Owner"},
    )
    assert reg.status_code == 201, reg.text
    login = await api.client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await api.client.get("/api/auth/me", headers=headers)
    user_id = uuid.UUID(me.json()["id"])

    course_id = uuid.uuid4()
    async with api.factory() as db:
        db.add(Course(id=course_id, user_id=user_id, name="高等数学"))
        await db.commit()
    return user_id, course_id, headers


async def _upload_source(
    client: AsyncClient,
    headers: dict[str, str],
    course_id: uuid.UUID,
    filename: str,
    payload: bytes,
) -> dict:
    sha = hashlib.sha256(payload).hexdigest()
    init = await client.post(
        "/api/uploads/sessions",
        headers=headers,
        json={"course_id": str(course_id), "filename": filename, "total_size": len(payload)},
    )
    assert init.status_code == 201, init.text
    sess = init.json()
    sid = sess["session_id"]
    csize = sess["chunk_size"]
    for idx in range(sess["total_chunks"]):
        part = payload[idx * csize : (idx + 1) * csize]
        put = await client.put(
            f"/api/uploads/sessions/{sid}/chunks/{idx}",
            headers=headers,
            files={"file": (f"p{idx}", part, "application/octet-stream")},
        )
        assert put.status_code == 200, put.text
    done = await client.post(
        f"/api/uploads/sessions/{sid}/complete",
        headers=headers,
        json={"sha256": sha},
    )
    assert done.status_code == 200, done.text
    return done.json()


def test_chapter_and_question_type_separation_and_four_tier_qa_matching():
    workbook_md = """
# 刷题一 函数、极限与连续/(3)
# 第一节 函数 …… (3)
# 难度: ★☆☆☆
# 正确率：/39
# 特别说明
# 一刷基础·单项选择题
1. 极限 $\\lim_{x \\to 0} \\frac{\\sin x}{x} =$
A. 0
B. 1
C. 2
D. 不存在

# 二、填空题
1. 函数 $f(x) = \\ln(x-1)$ 的定义域为 ________。

# 三、计算题
1. 求不定积分 $\\int \\cot x\\,dx$。
"""
    chapters = extract_chapters_from_text(workbook_md)
    # 必须剥离 /(3) 和 …… (3)，并过滤 难度:/正确率:/特别说明/题型标题
    assert [c.title for c in chapters] == ["刷题一 函数、极限与连续", "第一节 函数"]
    assert import_pipeline._is_noise_problem_item({"question": "![](images/cover.jpg)"}) is True
    assert import_pipeline._is_noise_problem_item({"question": "题库"}) is True
    assert import_pipeline._is_noise_problem_item({"question": "求极限 $\\lim_{x\\to 0}\\frac{\\sin x}{x}$"}) is False

    spans = extract_section_spans(workbook_md)
    assert len(spans) == 3
    assert [(s.chapter_title, s.section_type) for s in spans] == [
        ("第一节 函数", "mc"),
        ("第一节 函数", "fill_blank"),
        ("第一节 函数", "calculation"),
    ]

    # 答案本故意使用略有差异的章节名，且同样按单选 1 / 填空 1 / 计算 1 重新编号
    answer_md = """
# 第1章 函数、极限与连续
# 一刷基础·单项选择题
1. B 解析：重要极限。

# 二 填空题
1. $(1, +\\infty)$

# 三 计算题
1. $\\ln|\\sin x| + C$ 解析：令 $u = \\sin x$。
"""
    answers = extract_answer_entries(answer_md)
    assert len(answers) == 3
    assert [a.section_type for a in answers] == ["mc", "fill_blank", "calculation"]

    problems = [
        {"question": "极限题", "question_type": "mc", "chapter_hint": "刷题一 函数、极限与连续", "section_type": "mc", "question_no": "1"},
        {"question": "填空题", "question_type": "fill_blank", "chapter_hint": "刷题一 函数、极限与连续", "section_type": "fill_blank", "question_no": "1"},
        {"question": "计算题", "question_type": "calculation", "chapter_hint": "刷题一 函数、极限与连续", "section_type": "calculation", "question_no": "1"},
    ]
    updated, report, _ = match_questions_with_answers(problems, answers)
    assert report["matched_count"] == 3
    assert updated[0]["correct_answer"] == "B"
    assert updated[1]["correct_answer"] == "$(1, +\\infty)$"
    assert updated[2]["correct_answer"] == "$\\ln|\\sin x| + C$"


@pytest.mark.asyncio
async def test_mineru_client_full_flow_security_and_cache(tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    src_dir = upload_dir / "sources" / "c1"
    src_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = src_dir / "abc123_book.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 dummy content")

    monkeypatch.setattr(mineru_client.settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(mineru_client.settings, "mineru_api_token", "test-mineru-token")
    monkeypatch.setattr(mineru_client.settings, "mineru_api_base", "https://mineru.net/api/v4")
    monkeypatch.setattr(mineru_client.settings, "mineru_model_version", "vlm")
    monkeypatch.setattr(mineru_client, "_POLL_INTERVAL_SECONDS", 0.01)

    # 构造模拟结果 ZIP（含 full.md）
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("full.md", "# 第1章 极限\n1. 求 $\\lim_{x\\to 0}\\frac{\\sin x}{x}$")
    zip_bytes = zbuf.getvalue()

    put_headers_seen: dict[str, str] = {}
    calls = {"post": 0, "put": 0, "poll": 0, "dl": 0}

    class _FakeStreamResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_bytes(self, chunk_size=1024):
            yield zip_bytes

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers=None, json=None):
            calls["post"] += 1
            assert url.endswith("/file-urls/batch")
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "batch_id": "b-001",
                        "file_urls": ["https://oss.example.com/presigned-upload"],
                    },
                },
            )

        async def put(self, url, content=None, headers=None):
            calls["put"] += 1
            put_headers_seen.update(headers or {})
            # 消费异步流
            received = b""
            async for chunk in content:
                received += chunk
            assert received == b"%PDF-1.4 dummy content"
            return _FakeResp(200)

        async def get(self, url, headers=None):
            calls["poll"] += 1
            state = "running" if calls["poll"] == 1 else "done"
            return _FakeResp(
                200,
                {
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {
                                "state": state,
                                "extract_progress": {"extracted_pages": 1, "total_pages": 2},
                                "full_zip_url": "https://cdn.example.com/result.zip" if state == "done" else "",
                            }
                        ]
                    },
                },
            )

        def stream(self, method, url):
            calls["dl"] += 1
            return _FakeStreamResp()

    monkeypatch.setattr(mineru_client, "_create_async_client", lambda timeout=60.0: _FakeAsyncClient())

    md1 = await mineru_client.parse_pdf_via_mineru(pdf_path, "book.pdf", page_start=1, page_end=2, total_pages=10)
    assert "# 第1章 极限" in md1
    assert calls == {"post": 1, "put": 1, "poll": 2, "dl": 1}
    # 严禁在 PUT 请求带 Authorization 或 Content-Type
    lower_keys = {k.lower() for k in put_headers_seen}
    assert "authorization" not in lower_keys
    assert "content-type" not in lower_keys

    # 二次调用应直接命中原子磁盘缓存，不再发起任何网络请求
    md2 = await mineru_client.parse_pdf_via_mineru(pdf_path, "book.pdf", page_start=1, page_end=2, total_pages=10)
    assert md2 == md1
    assert calls["post"] == 1

    # 非 https URL 必须被拒绝
    with pytest.raises(ValidationError):
        mineru_client._validate_https_url("http://127.0.0.1/evil", "test")


@pytest.mark.asyncio
async def test_unmatched_problems_are_preserved_with_pending_answer_source(api):
    _, course_id, headers = await _setup_owner_and_course(api)

    # 题库中有 2 道无答案题，无答案文件 -> apply 时 2 道题都必须保留入库且标记 answer_source="pending"
    q_md = (
        "# 第1章 极限\n"
        "# 一、单项选择题\n"
        "1. 当 $x \\to 0$ 时，$\\sin x$ 与 $x$ 是\n"
        "A. 等价无穷小\n"
        "B. 高阶无穷小\n"
        "C. 低阶无穷小\n"
        "D. 同阶非等价\n\n"
        "# 二、填空题\n"
        "1. $\\lim_{x \\to 0} \\frac{\\sin x}{x} =$ ________。\n"
    ).encode("utf-8")
    src = await _upload_source(api.client, headers, course_id, "no_ans.md", q_md)

    start = await api.client.post(
        "/api/import-center/jobs",
        headers=headers,
        json={
            "course_id": str(course_id),
            "sources": [{"source_id": src["source_id"], "role": "questions"}],
            "use_llm_parser": False,
            "auto_complete_solutions": False,
        },
    )
    assert start.status_code == 201, start.text
    job_id = uuid.UUID(start.json()["job_id"])
    await import_pipeline.wait_for_unified_import_job(job_id, timeout=10.0)

    apply_resp = await api.client.post(
        f"/api/import-center/jobs/{job_id}/apply",
        headers=headers,
        json={"apply_chapters": True, "apply_problems": True, "auto_complete_solutions": False},
    )
    assert apply_resp.status_code == 200, apply_resp.text
    res = apply_resp.json()["apply_result"]
    assert res["problems_created"] == 2

    async with api.factory() as db:
        probs = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.course_id == course_id))
        ).scalars().all()
        assert len(probs) == 2
        assert all(p.correct_answer is None for p in probs)
        assert all((p.problem_metadata or {}).get("answer_source") == "pending" for p in probs)


def test_local_config_mineru_token_masking_and_single_user_guard(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("LLM_PROVIDER=deepseek\n", encoding="utf-8")
    monkeypatch.setenv("LOCAL_ENV_FILE", str(env_file))

    fake_settings = SimpleNamespace(
        deployment_mode="single_user",
        llm_provider="deepseek",
        llm_model="deepseek-chat",
        llm_required=False,
        openai_api_key="",
        anthropic_api_key="",
        deepseek_api_key="",
        openrouter_api_key="",
        gemini_api_key="",
        groq_api_key="",
        mineru_api_token="",
        mineru_model_version="vlm",
    )
    monkeypatch.setattr(local_config, "settings", fake_settings)
    reload_called = {"n": 0}
    monkeypatch.setattr(local_config, "_refresh_llm_registry", lambda: reload_called.__setitem__("n", reload_called["n"] + 1))

    # 1. 保存 MinerU Token 不应触发 LLM registry 重载，且读取仅返回掩码
    cfg = local_config.update_llm_runtime_config({"mineru_api_token": "secret-mineru-123", "mineru_model_version": "pipeline"})
    assert reload_called["n"] == 0
    assert cfg["mineru_configured"] is True
    assert cfg["mineru_masked_token"] == "********"
    assert cfg["mineru_model_version"] == "pipeline"
    assert fake_settings.mineru_api_token == "secret-mineru-123"

    # 2. 传入掩码 "********" 必须忽略不覆写
    local_config.update_llm_runtime_config({"mineru_api_token": "********"})
    assert fake_settings.mineru_api_token == "secret-mineru-123"

    # 3. 传入空串清空
    cfg_cleared = local_config.update_llm_runtime_config({"mineru_api_token": ""})
    assert cfg_cleared["mineru_configured"] is False
    assert cfg_cleared["mineru_masked_token"] is None
    assert fake_settings.mineru_api_token == ""

    # 4. 非 single_user 模式拒绝
    fake_settings.deployment_mode = "multi_user"
    with pytest.raises(PermissionDeniedError):
        local_config.get_llm_runtime_config()


@pytest.mark.asyncio
async def test_llm_empty_array_skips_non_question_text_without_rule_fallback(api, monkeypatch):
    from services.practice import importer as practice_importer

    _, course_id, _ = await _setup_owner_and_course(api)

    cover_text = (
        "聚焦真题解锁考情\n\n"
        "真题考点全面夯实基础\n\n"
        "分阶段刷题前期积累+后期提升分阶段合理规划\n\n"
        "## CONTENTS\n\n"
        "易考题型: 单项选择题、填空题、计算题."
    )

    class _FakeEmptyLLM:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_prompt: str, **_kwargs):
            return "[]", {}

    monkeypatch.setattr(practice_importer, "get_llm_client", lambda *a, **kw: _FakeEmptyLLM())

    async with api.factory() as db:
        res = await practice_importer.import_practice_problems(
            db,
            course_id=course_id,
            raw_text=cover_text,
            input_format="auto",
            dry_run=True,
            check_coverage=False,
            use_llm_parser=True,
            auto_complete_solutions=False,
        )
    assert res.parser_used == "llm"
    assert res.preview_items == []
    assert "llm_parser_returned_empty_fallback_to_rules" not in res.warnings
    assert "llm_parser_unavailable_fallback_to_rules" not in res.warnings

    # 当 LLM 返回非 JSON 乱码时，仍应视为失败并走 rules_fallback
    class _FakeGarbledLLM:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_prompt: str, **_kwargs):
            return "not valid json at all", {}

    monkeypatch.setattr(practice_importer, "get_llm_client", lambda *a, **kw: _FakeGarbledLLM())
    monkeypatch.setattr(practice_importer, "LLM_CHUNK_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(practice_importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)

    async with api.factory() as db:
        res2 = await practice_importer.import_practice_problems(
            db,
            course_id=course_id,
            raw_text="1. 1+1=？\nA. 1\nB. 2\n答案：B",
            input_format="auto",
            dry_run=True,
            check_coverage=False,
            use_llm_parser=True,
            auto_complete_solutions=False,
        )
    assert res2.parser_used == "rules_fallback"
    assert "llm_parser_unavailable_fallback_to_rules" in res2.warnings
    assert len(res2.preview_items) == 1


@pytest.mark.asyncio
async def test_chapter_tree_llm_cleaning_hierarchy_and_same_name_sections_apply(api, monkeypatch):
    from models.content import CourseContentTree
    from services.import_center import chapter_alignment as ca

    _, course_id, _ = await _setup_owner_and_course(api)

    # 1. _PREFIX_STRIP_RE 修复：不再把 第一部分 / 第1单元 截断出 "分" / "元"
    assert ca.normalize_chapter_key("第一部分 一元函数微积分学") == "一元函数微积分学"
    assert ca.normalize_chapter_key("第1单元 集合与映射") == "集合与映射"
    assert ca.normalize_chapter_key("刷题一 函数、极限与连续") == "函数、极限与连续"

    # 2. 规则层级推导：自动构建 0/1/2 三级树
    raw_titles = [
        "福建省专升本 必刷2000题 高等数学",
        "第一部分 一元函数微积分学",
        "刷题一 函数、极限与连续",
        "第一节 基本概念",
        "第二节 极限",
        "刷题二 一元函数导数与微分",
        "第一节 基本概念",
        "函数、极限与连续",
    ]
    rule_tree = ca.infer_chapter_hierarchy_by_rules(raw_titles)
    by_t = {(n["parent_title"], n["title"]): n["level"] for n in rule_tree}
    assert by_t[(None, "第一部分 一元函数微积分学")] == 0
    assert by_t[("第一部分 一元函数微积分学", "刷题一 函数、极限与连续")] == 1
    assert by_t[("刷题一 函数、极限与连续", "第一节 基本概念")] == 2
    assert by_t[("刷题二 一元函数导数与微分", "第一节 基本概念")] == 2

    # 3. LLM 清洗（剔除封面书名、合并换行碎片为 aliases、保留两章同名节）
    class _FakeFastLLM:
        provider_name = "deepseek"

        async def extract(self, system_prompt: str, user_prompt: str):
            return (
                json.dumps(
                    [
                        {"title": "第一部分 一元函数微积分学", "parent_title": None, "aliases": []},
                        {
                            "title": "刷题一 函数、极限与连续",
                            "parent_title": "第一部分 一元函数微积分学",
                            "aliases": ["刷题一", "函数、极限与连续"],
                        },
                        {"title": "第一节 基本概念", "parent_title": "刷题一 函数、极限与连续", "aliases": []},
                        {"title": "刷题二 一元函数导数与微分", "parent_title": "第一部分 一元函数微积分学", "aliases": []},
                        {"title": "第一节 基本概念", "parent_title": "刷题二 一元函数导数与微分", "aliases": []},
                    ],
                    ensure_ascii=False,
                ),
                {},
            )

    import services.llm.router as llm_router

    monkeypatch.setattr(llm_router, "get_llm_client", lambda *a, **kw: _FakeFastLLM())
    llm_tree = await ca.clean_and_structure_chapters_with_llm(raw_titles)
    assert len(llm_tree) == 5
    assert all("必刷2000题" not in n["title"] for n in llm_tree)

    # 4. 首次落库：验证 parent_id / level / 同名节不串节点 / aliases 注册
    plan1 = ca.build_chapter_alignment_plan(llm_tree, [], reorder_by_file=False)
    assert plan1["new_count"] == 5
    async with api.factory() as db:
        res1 = await ca.apply_chapter_alignment_plan(
            db,
            course_id=course_id,
            plan=plan1,
            reorder_by_file=False,
            create_new_chapters=True,
        )
        await db.commit()
        assert res1["created_count"] == 5
        # aliases 必须注册到 title_to_node_id 且无空串键
        assert "" not in res1["title_to_node_id"]
        assert res1["title_to_node_id"]["函数、极限与连续"] == res1["title_to_node_id"]["刷题一 函数、极限与连续"]

        nodes = (
            await db.execute(select(CourseContentTree).where(CourseContentTree.course_id == course_id))
        ).scalars().all()
        assert len(nodes) == 5
        nodes_by_id = {n.id: n for n in nodes}
        basic_nodes = [n for n in nodes if n.title == "第一节 基本概念"]
        assert len(basic_nodes) == 2
        parent_titles = {nodes_by_id[n.parent_id].title for n in basic_nodes if n.parent_id}
        assert parent_titles == {"刷题一 函数、极限与连续", "刷题二 一元函数导数与微分"}
        assert all(n.level == 2 for n in basic_nodes)

        # 5. 二次导入：level=2 节点也能被正常 match 复用，不会重复创建
        plan2 = ca.build_chapter_alignment_plan(llm_tree, nodes, reorder_by_file=False)
        assert plan2["matched_count"] == 5
        assert plan2["new_count"] == 0


def test_v0314_answer_headings_subgroups_type_guard_and_external_override():
    from services.import_center import chapter_alignment as ca
    from services.import_center import pipeline as pl
    from services.import_center import qa_matcher as qm

    # 1. 答案本 `## 1. [答案] A` + 多行 `【精析】` 不被当章节标题吞掉，且合法章节 `## 1.1 函数` / `# 1. 极限的定义` 保留
    answer_md = (
        "## 第一节 函数\n"
        "## 刷真题\n"
        "## 1. [答案] A\n"
        "【精析】真题第1题精析。\n\n"
        "2.[答案] e\n"
        "【精析】自然常数 e。\n\n"
        "## 刷基础\n"
        "## 1. [答案] C\n"
        "【精析】基础第1题精析。\n\n"
        "## 2. [答案] D\n"
        "【精析】基础第2题精析。\n\n"
        "## 刷拔高\n"
        "## 1. [答案] B\n"
        "【精析】拔高第1题精析。\n\n"
        "## 第二节 极限\n"
        "## 1. [答案] A\n"
        "【精析】极限第1题精析。\n"
    )
    ans_chapters = [c.title for c in ca.extract_chapters_from_text(answer_md)]
    assert ans_chapters == ["第一节 函数", "第二节 极限"]
    entries = qm.extract_answer_entries(answer_md)
    assert len(entries) == 6
    assert entries[0].answer == "A" and "真题第1题精析" in (entries[0].explanation or "")
    assert entries[0].sub_group == "real_exam"
    assert entries[2].answer == "C" and entries[2].sub_group == "basic"
    assert entries[4].answer == "B" and entries[4].sub_group == "advanced"

    # 合法数字章节不被误杀
    legit_md = "# 1. 极限的定义\n内容\n## 1.1 函数\n内容\n"
    assert [c.title for c in ca.extract_chapters_from_text(legit_md)] == ["1. 极限的定义", "1.1 函数"]

    # 2. `## 刷真题\n![](images/x.jpg)\n难度: ★★☆☆` 不误清 real_exam；
    #    但上一组已有实质正文后遇到 `## 难度: ★☆☆☆`（OCR 漏掉 `## 刷基础`）应重置 sub_group=None
    q_md = (
        "## 第一节 函数\n"
        "## 刷真题\n"
        "![](images/cover.jpg)\n"
        "难度: ★★☆☆ 正确率: /2\n"
        "1. 真题第1题题干？\nA. 1 B. 2 C. 3 D. 4\n"
        "2. 真题第2题填空题 ______。\n"
        "## 难度: ★☆☆☆\n"
        "## 单项选择题\n"
        "1. 基础第1题题干？\nA. 1 B. 2 C. 3 D. 4\n"
        "2. 基础第2题题干？\nA. 1 B. 2 C. 3 D. 4\n"
        "## 刷拔高\n"
        "1. 拔高第1题题干？\nA. 1 B. 2 C. 3 D. 4\n"
    )
    spans = ca.extract_section_spans(q_md)
    assert len(spans) == 3
    assert spans[0].sub_group == "real_exam"
    assert spans[1].sub_group is None and spans[1].section_type == "mc"
    assert spans[2].sub_group == "advanced"

    # 3. 构造题目列表测试：子分组 1:1 匹配 + 漏标题基础组匹配 + 数学小写 e 不误杀 + 覆盖 LLM 幻觉答案 + 不跨题型/不跨章错配
    probs = [
        {"chapter_hint": "第一节 函数", "sub_group": "real_exam", "section_type": "mc", "question_type": "mc", "question_no": "1", "question": "真题1", "options": {"A": "1", "B": "2", "C": "3", "D": "4"}, "correct_answer": "D", "explanation": None, "_source_role": "questions"},
        {"chapter_hint": "第一节 函数", "sub_group": "real_exam", "section_type": "fill_blank", "question_type": "fill_blank", "question_no": "2", "question": "真题2 ______", "options": None, "correct_answer": None, "explanation": None, "_source_role": "questions"},
        {"chapter_hint": "第一节 函数", "sub_group": None, "section_type": "mc", "question_type": "mc", "question_no": "1", "question": "基础1", "options": {"A": "1", "B": "2", "C": "3", "D": "4"}, "correct_answer": "A", "explanation": "LLM幻觉解析", "_source_role": "questions"},
        {"chapter_hint": "第一节 函数", "sub_group": None, "section_type": "mc", "question_type": "mc", "question_no": "2", "question": "基础2", "options": {"A": "1", "B": "2", "C": "3", "D": "4"}, "correct_answer": None, "explanation": None, "_source_role": "questions"},
        {"chapter_hint": "第一节 函数", "sub_group": "advanced", "section_type": "mc", "question_type": "mc", "question_no": "1", "question": "拔高1", "options": {"A": "1", "B": "2", "C": "3", "D": "4"}, "correct_answer": None, "explanation": None, "_source_role": "questions"},
        # 故意放入第三章无选项计算题第1题：绝不能通过 unique_no 错配到第二节极限的单选题答案 A
        {"chapter_hint": "第三节 连续", "sub_group": None, "section_type": "calculation", "question_type": "calculation", "question_no": "1", "question": "计算积分", "options": None, "correct_answer": None, "explanation": None, "_source_role": "questions"},
    ]
    merged, report, _ = qm.match_questions_with_answers(probs, entries, prefer_external_answers=True)
    assert merged[0]["correct_answer"] == "A" and "真题第1题精析" in (merged[0]["explanation"] or "")
    assert merged[1]["correct_answer"] == "e"  # 数学小写 e 填空答案不被误杀
    assert merged[2]["correct_answer"] == "C" and "基础第1题精析" in (merged[2]["explanation"] or "")  # 覆盖幻觉答案与解析
    assert merged[3]["correct_answer"] == "D"
    assert merged[4]["correct_answer"] == "B"
    assert merged[5]["correct_answer"] is None  # 严禁跨章/跨题型错配
    assert report["matched_count"] == 5
    assert report["overwritten_llm_answers"] == 2

    # 4. _detect_auto_role：纯题本（有章节+有选项，无答案段）返回 "questions" 而非 "mixed"
    assert pl._detect_auto_role("2026库克数学2000.pdf", q_md) == "questions"

    # 5. prefer_external_answers=True 不误覆盖 _source_role="mixed" 自带答案+解析的题目
    mixed_probs = [
        {
            "chapter_hint": "第一节 函数",
            "sub_group": "real_exam",
            "section_type": "mc",
            "question_type": "mc",
            "question_no": "1",
            "question": "混合文件自带答案题",
            "options": {"A": "1", "B": "2", "C": "3", "D": "4"},
            "correct_answer": "D",
            "explanation": "原混合文件自带解析",
            "_source_role": "mixed",
        }
    ]
    mixed_merged, mixed_report, _ = qm.match_questions_with_answers(
        mixed_probs, entries, prefer_external_answers=True
    )
    assert mixed_merged[0]["correct_answer"] == "D"
    assert mixed_merged[0]["explanation"] == "原混合文件自带解析"
    assert mixed_report["overwritten_llm_answers"] == 0

    # 6. importer.py 全链路透传 question_no
    from services.practice import importer as imp

    plain_parsed = imp._parse_plain_text_items("9. 求极限值\n答案：1")
    assert len(plain_parsed) == 1 and plain_parsed[0]["question_no"] == "9"
    norm_item, err = imp._normalize_single_item(plain_parsed[0], index=1, default_node_id=None, allow_missing_answer=True)
    assert err is None and norm_item is not None and norm_item.question_no == "9"
    previews = imp._build_preview_items([norm_item])
    assert previews[0]["question_no"] == "9"


@pytest.mark.asyncio
async def test_v0320_llm_heading_classifier_whitelist_and_quick_answer_dedupe(monkeypatch):
    from services.import_center import chapter_alignment as ca
    from services.import_center import qa_matcher as qm
    import services.llm.router as llm_router

    answer_md = (
        "## 福建省专升本 必刷2000题\n"
        "## 刷题一 函数、极限与连续（一刷基础·单项选择题）\n"
        "## 第一节 函数\n"
        "## 刷基础\n"
        "## 答案速查\n"
        "1 - 5 DBDBD\n"
        "1-5: D B D B D\n"
        "1. D  2. B\n"
        "## 单项选择题\n"
        "## 1. [答案] D\n"
        "【精析】分母不为0，故 x != 2。\n"
        "## 技巧点拨\n"
        "求定义域先看分母与偶次根号。\n"
        "## 2. [答案] B\n"
        "【精析】根号下非负。\n"
        "## 避坑指南\n"
        "注意定义域端点开闭区间。\n"
        "## 第二节 极限\n"
        "## 1. [答案] A\n"
        "【精析】重要极限。\n"
    )

    raw_headings = ca.collect_raw_headings(answer_md)
    assert "第一节 函数" in raw_headings
    assert "答案速查" in raw_headings
    assert "技巧点拨" in raw_headings
    assert "避坑指南" in raw_headings
    assert all(not h.startswith("#") for h in raw_headings)

    class _FakeHeadingLLM:
        provider_name = "deepseek"

        async def extract(self, system_prompt: str, user_prompt: str):
            # 故意漏掉 "第二节 极限" 以验证 unknown 回退确定性规则不丢章
            return (
                json.dumps(
                    [
                        {"raw": "福建省专升本 必刷2000题", "kind": "ignore", "chapter": None, "sub_group": None, "section_type": None},
                        {
                            "raw": "刷题一 函数、极限与连续（一刷基础·单项选择题）",
                            "kind": "chapter",
                            "chapter": "刷题一 函数、极限与连续",
                            "sub_group": "basic",
                            "section_type": "mc",
                        },
                        {"raw": "第一节 函数", "kind": "chapter", "chapter": "第一节 函数", "sub_group": None, "section_type": None},
                        {"raw": "刷基础", "kind": "sub_group", "chapter": None, "sub_group": "basic", "section_type": None},
                        {"raw": "答案速查", "kind": "ignore", "chapter": None, "sub_group": None, "section_type": None},
                        {"raw": "单项选择题", "kind": "section_type", "chapter": None, "sub_group": None, "section_type": "mc"},
                        {"raw": "技巧点拨", "kind": "ignore", "chapter": None, "sub_group": None, "section_type": None},
                        {"raw": "避坑指南", "kind": "ignore", "chapter": None, "sub_group": None, "section_type": None},
                    ],
                    ensure_ascii=False,
                ),
                {},
            )

    monkeypatch.setattr(llm_router, "get_llm_client", lambda *a, **kw: _FakeHeadingLLM())
    hmap = await ca.classify_headings_with_llm(raw_headings)
    assert hmap is not None

    # 验证次级索引剥离了复合维度：纯章节标题 "刷题一 函数、极限与连续" 不会错误继承 basic/mc
    pure_hit = hmap.lookup("刷题一 函数、极限与连续")
    assert pure_hit is not None and pure_hit.kind == "chapter"
    assert pure_hit.sub_group is None and pure_hit.section_type is None

    # 验证白名单抽取章节：封面/答案速查/技巧点拨/避坑指南全部过滤，漏标的 "第二节 极限" 回退规则保留
    chs = [c.title for c in ca.extract_chapters_from_text(answer_md, heading_map=hmap)]
    assert chs == ["刷题一 函数、极限与连续", "第一节 函数", "第二节 极限"]

    # 验证 extract_section_spans 不被装饰栏目劫持且 block_start <= end_offset
    spans = ca.extract_section_spans(answer_md, heading_map=hmap)
    assert all(sp.start_offset <= sp.end_offset for sp in spans)
    assert all(sp.chapter_title in {"第一节 函数", "第二节 极限"} for sp in spans)

    # 验证区间速查正则：精准命中范围速查串且不误杀 "1-2 Base definition of domain."
    assert qm._RANGE_QUICK_ANSWER_RE.match("1 - 5 DBDBD")
    assert qm._RANGE_QUICK_ANSWER_RE.match("1-5: D B D B D")
    assert not qm._RANGE_QUICK_ANSWER_RE.match("1-2 Base definition of domain.")

    # 验证答案抽取：区间速查 1-5 DBDBD 跳过，
    # 且速查表 (section_type=None) 的 "1. D  2. B" 与详答 (section_type="mc") 成功两阶段去重合并保留解析
    entries = qm.extract_answer_entries(answer_md, heading_map=hmap)
    assert len(entries) == 3
    assert entries[0].chapter_hint == "第一节 函数" and entries[0].sub_group == "basic" and entries[0].section_type == "mc"
    assert entries[0].question_no == "1" and entries[0].answer == "D"
    assert "分母不为0" in (entries[0].explanation or "")
    assert entries[1].question_no == "2" and entries[1].answer == "B" and "根号下非负" in (entries[1].explanation or "")
    assert entries[2].chapter_hint == "第二节 极限" and entries[2].question_no == "1" and entries[2].answer == "A"

    # 验证答案实质矛盾时不盲合并
    conflict_entries = [
        qm.AnswerEntry(chapter_hint="第一节 函数", chapter_key="函数", question_no="1", answer="A", explanation="解析A", section_type="mc", sub_group="basic"),
        qm.AnswerEntry(chapter_hint="第一节 函数", chapter_key="函数", question_no="1", answer="C", explanation="解析C", section_type="mc", sub_group="basic"),
    ]
    assert len(qm._dedupe_quick_and_detailed_entries(conflict_entries)) == 2

    # 验证 LLM 不可用时返回 None 降级规则模式
    class _BrokenLLM:
        provider_name = "deepseek"

        async def extract(self, *a, **kw):
            raise RuntimeError("boom")

    monkeypatch.setattr(llm_router, "get_llm_client", lambda *a, **kw: _BrokenLLM())
    assert await ca.classify_headings_with_llm(raw_headings) is None


@pytest.mark.asyncio
async def test_v0330_llm_answer_extraction_calculation_and_fallback(monkeypatch):
    from services.import_center import qa_matcher as qm
    from services.practice import importer as practice_importer

    monkeypatch.setattr(qm, "ANSWER_LLM_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(qm, "ANSWER_LLM_CHUNK_MAX_ATTEMPTS", 2)

    calc_answer_md = (
        "## 第二节 极限\n"
        "## 刷基础\n"
        "## 计算题\n"
        "1.【精析】 原式 $= \\lim_{x\\to 2}\\frac{x(x-2)}{x-2} = 2.$\n"
        "3.【精析】 原式 $= \\frac{1}{2}.$ 4.【精析】 原式 $= \\frac{1}{4}.$\n\n"
        "## 刷拔高\n"
        "## 单项选择题\n"
        "1. [答案] C\n"
        "【精析】拔高第1题精析。\n"
    )

    seen_temps: list[float | None] = []

    class _FakeAnswerLLM:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_prompt: str, temperature=None, **_kwargs):
            seen_temps.append(temperature)
            if "原式" in user_prompt:
                return (
                    json.dumps(
                        [
                            {"question_no": "1", "answer": "2", "explanation": "原式 = 2."},
                            {"question_no": "3", "answer": "$\\frac{1}{2}$", "explanation": "原式 = 1/2."},
                            {"question_no": "4", "answer": "$\\frac{1}{4}$", "explanation": "原式 = 1/4."},
                        ],
                        ensure_ascii=False,
                    ),
                    {},
                )
            # 模拟第 2 块（刷拔高·单选）失败，验证局部降级完整保留 sub_group="advanced" 与 section_type="mc"
            raise RuntimeError("chunk 2 transient failure")

    monkeypatch.setattr(qm, "get_llm_client", lambda *a, **kw: _FakeAnswerLLM())
    entries, warns = await qm.extract_answer_entries_with_llm(calc_answer_md)
    assert seen_temps and all(t == 0.0 for t in seen_temps)
    assert len(entries) == 4
    # 计算题 1/3/4 经 LLM 精准拆出（无 [答案] 标签 + 同行拼多题均成功）
    by_no = {(e.sub_group, e.section_type, e.question_no): e for e in entries}
    assert by_no[("basic", "calculation", "1")].answer == "2"
    assert by_no[("basic", "calculation", "3")].answer == "$\\frac{1}{2}$"
    assert by_no[("basic", "calculation", "4")].answer == "$\\frac{1}{4}$"
    # 失败块局部降级后仍完整保留 sub_group="advanced" 与 section_type="mc"，且仅产生 1 条汇总告警
    assert by_no[("advanced", "mc", "1")].answer == "C"
    assert len(warns) == 1 and warns[0].startswith("llm_answer_chunk_fallback_to_rules")

    # 端到端计算题匹配
    probs = [
        {"chapter_hint": "第二节 极限", "sub_group": "basic", "section_type": "calculation", "question_type": "calculation", "question_no": "1", "question": "求极限1", "options": None, "correct_answer": None, "explanation": None},
        {"chapter_hint": "第二节 极限", "sub_group": "basic", "section_type": "calculation", "question_type": "calculation", "question_no": "3", "question": "求极限3", "options": None, "correct_answer": None, "explanation": None},
        {"chapter_hint": "第二节 极限", "sub_group": "basic", "section_type": "calculation", "question_type": "calculation", "question_no": "4", "question": "求极限4", "options": None, "correct_answer": None, "explanation": None},
    ]
    merged, report, _ = qm.match_questions_with_answers(probs, entries, prefer_external_answers=True)
    assert report["matched_count"] == 3
    assert merged[0]["correct_answer"] == "2"
    assert merged[1]["correct_answer"] == "$\\frac{1}{2}$"
    assert merged[2]["correct_answer"] == "$\\frac{1}{4}$"

    # 全块失败时整篇降级且仅 1 条告警
    class _AlwaysFailAnswerLLM:
        provider_name = "deepseek"

        async def chat(self, *a, **kw):
            raise RuntimeError("down")

    monkeypatch.setattr(qm, "get_llm_client", lambda *a, **kw: _AlwaysFailAnswerLLM())
    fb_entries, fb_warns = await qm.extract_answer_entries_with_llm(calc_answer_md)
    assert fb_warns == ["llm_answer_parser_unavailable_fallback_to_rules"]
    assert any(e.question_no == "1" and e.answer == "C" for e in fb_entries)

    # 合法返回 [] 不触发降级
    class _EmptyAnswerLLM:
        provider_name = "deepseek"

        async def chat(self, *a, **kw):
            return "[]", {}

    monkeypatch.setattr(qm, "get_llm_client", lambda *a, **kw: _EmptyAnswerLLM())
    empty_entries, empty_warns = await qm.extract_answer_entries_with_llm(calc_answer_md)
    assert empty_entries == [] and empty_warns == []

    # 验证 importer.py 拆题透传 temperature=0.0
    imp_temps: list[float | None] = []

    class _CaptureTempImporterLLM:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_prompt: str, temperature=None, **_kwargs):
            imp_temps.append(temperature)
            return json.dumps([{"question_no": "1", "question": "1+1=?", "question_type": "short_answer", "correct_answer": "2"}]), {}

    monkeypatch.setattr(practice_importer, "get_llm_client", lambda *a, **kw: _CaptureTempImporterLLM())
    items = await practice_importer._parse_text_with_llm_fallback("1. 1+1=?")
    assert len(items) == 1 and imp_temps == [0.0]


@pytest.mark.asyncio
async def test_v0340_llm_semantic_remaining_qa_match_and_guard(monkeypatch):
    from services.import_center import qa_matcher as qm

    # 模拟第一节函数因艺术字被 OCR 成图片导致 sub_group=None，答案本同时存在 basic 与 advanced 同号候选
    probs = [
        {
            "chapter_hint": "第一节 函数",
            "sub_group": None,
            "section_type": "mc",
            "question_type": "mc",
            "question_no": "1",
            "question": "函数 $y = \\sqrt{x - 3}$ 的定义域为",
            "options": {"A": "[-3,+∞)", "B": "[3,+∞)", "C": "(3,+∞)", "D": "(-3,+∞)"},
            "correct_answer": None,
            "explanation": None,
        },
        {
            "chapter_hint": "第一节 函数",
            "sub_group": None,
            "section_type": "mc",
            "question_type": "mc",
            "question_no": "1",
            "question": "函数 $y = \\frac{1}{x - 2}$ 的定义域为",
            "options": {"A": "x!=0", "B": "x!=1", "C": "x!=-2", "D": "x!=2"},
            "correct_answer": None,
            "explanation": None,
        },
        {
            "chapter_hint": "第一节 函数",
            "sub_group": "basic",
            "section_type": "calculation",
            "question_type": "calculation",
            "question_no": "5",
            "question": "计算积分 $\\int x dx$",
            "options": None,
            "correct_answer": None,
            "explanation": None,
        },
    ]
    answers = [
        qm.AnswerEntry(
            chapter_hint="第一节 函数",
            chapter_key="函数",
            question_no="1",
            answer="B",
            explanation="由根号下 x - 3 >= 0 得 x >= 3。",
            section_type=None,
            sub_group="basic",
        ),
        qm.AnswerEntry(
            chapter_hint="第一节 函数",
            chapter_key="函数",
            question_no="1",
            answer="D",
            explanation="分母 x - 2 != 0，故 x != 2。",
            section_type=None,
            sub_group="advanced",
        ),
    ]

    # 先跑前 5 级确定性匹配：前两题因 basic/advanced 同号歧义被保守跳过
    det_probs, det_report, det_pairs = qm.match_questions_with_answers(probs, answers, prefer_external_answers=True)
    assert det_report["matched_count"] == 0
    assert det_report["matched_by_llm_semantic"] == 0

    class _FakeSemanticLLM:
        provider_name = "deepseek"

        async def chat(self, system_prompt: str, user_prompt: str, temperature=None, **_kwargs):
            assert temperature == 0.0
            # 返回 2 条合法配对 + 1 条非法跨题型配对（计算题配单选答案）+ 1 条重复消费 a_idx=0
            return (
                json.dumps(
                    [
                        {"p_idx": 0, "a_idx": 0},
                        {"p_idx": 1, "a_idx": 1},
                        {"p_idx": 2, "a_idx": 1},  # 重复且跨题型且跨 sub_group，必须拦截
                    ]
                ),
                {},
            )

    monkeypatch.setattr(qm, "get_llm_client", lambda *a, **kw: _FakeSemanticLLM())
    orig_snapshot = json.dumps(det_probs, ensure_ascii=False)
    sem_probs, sem_report, sem_pairs = await qm.match_remaining_with_llm(
        det_probs, answers, det_report, det_pairs, prefer_external_answers=True
    )
    # 确认不原地修改入参
    assert json.dumps(det_probs, ensure_ascii=False) == orig_snapshot
    assert sem_report["matched_by_llm_semantic"] == 2
    assert sem_report["matched_count"] == 2
    assert sem_report["unmatched_problems"] == 1
    assert sem_report["unmatched_answers"] == 0
    assert sem_probs[0]["correct_answer"] == "B" and sem_probs[0]["_qa_match_strategy"] == "llm_semantic_chapter"
    assert sem_probs[1]["correct_answer"] == "D" and sem_probs[1]["_qa_match_strategy"] == "llm_semantic_chapter"
    assert sem_probs[2]["correct_answer"] is None
    assert len(sem_pairs) == 2

    # LLM 不可用时静默保留原结果不报错
    class _DownLLM:
        provider_name = "deepseek"

        async def chat(self, *a, **kw):
            raise RuntimeError("offline")

    monkeypatch.setattr(qm, "get_llm_client", lambda *a, **kw: _DownLLM())
    fb_probs, fb_report, _ = await qm.match_remaining_with_llm(
        det_probs, answers, det_report, det_pairs, prefer_external_answers=True
    )
    assert fb_report["matched_count"] == 0 and fb_probs[0]["correct_answer"] is None
