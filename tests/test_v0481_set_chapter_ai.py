"""测试题目集章节清洗/对齐与 AI 根据题目生成章节并归章。"""

from __future__ import annotations

import json
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base
from models.practice import PracticeProblem
from models.problem_set import ProblemSet, ProblemSetSection
from models.user import User
from services.import_center.chapter_alignment import (
    clean_chapter_title,
    infer_chapter_hierarchy_by_rules,
    normalize_chapter_key,
)
from services.import_center.pipeline import _ensure_sections_from_chapter_plan
from services.problem_sets.chapters_ai import reconcile_problem_set_chapters


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test_v0481.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def test_clean_chapter_title_strips_count_suffix_and_preserves_topic():
    assert clean_chapter_title("物理层与数据通信基础（13题）") == "物理层与数据通信基础"
    assert clean_chapter_title("物理层与数据通信基础 (11题)") == "物理层与数据通信基础"
    assert clean_chapter_title("网络层（共16道）") == "网络层"
    assert normalize_chapter_key("物理层与数据通信基础（13题）") == normalize_chapter_key(
        "物理层与数据通信基础（11题）"
    )
    # 保留 v0.39.0 既有约定：不误删「物理层计算题」
    assert normalize_chapter_key("一、物理层计算题") == "物理层计算题"


def test_infer_chapter_hierarchy_by_rules_merges_count_variants_into_aliases():
    tree = infer_chapter_hierarchy_by_rules(
        [
            "物理层与数据通信基础（13题）",
            "物理层与数据通信基础（11题）",
            "网络层（16题）",
        ]
    )
    assert len(tree) == 2
    assert tree[0]["title"] == "物理层与数据通信基础"
    assert "物理层与数据通信基础（13题）" in tree[0]["aliases"]
    assert "物理层与数据通信基础（11题）" in tree[0]["aliases"]
    assert tree[1]["title"] == "网络层"
    assert "网络层（16题）" in tree[1]["aliases"]


@pytest.mark.asyncio
async def test_ensure_sections_from_chapter_plan_reuses_matched_and_maps_aliases(db_session):
    user = User(
        id=uuid.uuid4(),
        email=f"u-{uuid.uuid4().hex[:8]}@test.local",
        name="tester",
        hashed_password="x",
        role="user",
    )
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="计网题库",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)
    existing = ProblemSetSection(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        section_type="chapter",
        title="物理层",
        order_index=0,
    )
    db_session.add(existing)
    await db_session.flush()

    plan = {
        "items": [
            {
                "file_title": "物理层与数据通信基础",
                "normalized_key": "物理层与数据通信基础",
                "action": "match",
                "matched_node_id": str(existing.id),
                "aliases": ["物理层与数据通信基础（13题）", "物理层计算题"],
            },
            {
                "file_title": "网络层",
                "normalized_key": "网络层",
                "action": "create",
                "parent_id": None,
                "parent_title": None,
                "aliases": ["网络层（16题）"],
            },
            {
                "file_title": "IP 路由与子网划分",
                "normalized_key": "ip路由与子网划分",
                "action": "create",
                "parent_id": None,
                "parent_title": "网络层",
                "aliases": [],
            },
        ]
    }

    mapping, created = await _ensure_sections_from_chapter_plan(
        db_session,
        problem_set_id=ps.id,
        organization_mode="workbook",
        chapter_plan=plan,
    )
    assert created == 2
    assert mapping["物理层与数据通信基础"] == existing.id
    assert mapping["物理层与数据通信基础（13题）"] == existing.id
    assert mapping["物理层计算题"] == existing.id
    assert mapping["网络层（16题）"] == mapping["网络层"]

    secs = list(
        (
            await db_session.execute(
                select(ProblemSetSection).where(ProblemSetSection.problem_set_id == ps.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(secs) == 3
    sub_sec = next(s for s in secs if s.title == "IP 路由与子网划分")
    net_sec = next(s for s in secs if s.title == "网络层")
    assert sub_sec.parent_id == net_sec.id


@pytest.mark.asyncio
async def test_reconcile_problem_set_chapters_rule_fallback_generates_and_assigns(db_session):
    user = User(
        id=uuid.uuid4(),
        email=f"u-{uuid.uuid4().hex[:8]}@test.local",
        name="tester",
        hashed_password="x",
        role="user",
    )
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="计算机网络综合题集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)
    probs = [
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            question_type="mc",
            question="TCP 三次握手建立连接的过程中，第二次握手发送的标志位是什么？",
            knowledge_points=["传输层"],
            order_index=0,
        ),
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            question_type="mc",
            question="UDP 协议头部长度是多少字节？",
            knowledge_points=["传输层"],
            order_index=1,
        ),
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            question_type="mc",
            question="HTTP/1.1 默认使用持久连接吗？",
            knowledge_points=["应用层"],
            order_index=2,
        ),
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            question_type="mc",
            question="DNS 域名解析默认使用哪个端口？",
            knowledge_points=["应用层"],
            order_index=3,
        ),
    ]
    db_session.add_all(probs)
    await db_session.flush()

    # allow_create_sections=False 且无已有章节时，不建章也不归章
    res_no_create = await reconcile_problem_set_chapters(
        db_session,
        problem_set_id=ps.id,
        user=user,
        allow_create_sections=False,
        mode="unassigned_only",
        use_llm=False,
    )
    assert res_no_create["sections_created"] == 0
    assert res_no_create["problems_assigned"] == 0
    assert res_no_create["problems_still_unassigned"] == 4

    # allow_create_sections=True 时自动按知识点建章并归章
    res = await reconcile_problem_set_chapters(
        db_session,
        problem_set_id=ps.id,
        user=user,
        allow_create_sections=True,
        mode="unassigned_only",
        use_llm=False,
    )
    assert res["sections_created"] == 2
    assert res["problems_assigned"] == 4
    assert res["problems_still_unassigned"] == 0
    created_titles = {s["title"] for s in res["created_sections"]}
    assert created_titles == {"传输层", "应用层"}


@pytest.mark.asyncio
async def test_reconcile_problem_set_chapters_with_mocked_llm_and_problem_ids(db_session):
    user = User(
        id=uuid.uuid4(),
        email=f"u-{uuid.uuid4().hex[:8]}@test.local",
        name="tester",
        hashed_password="x",
        role="user",
    )
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="操作系统题集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)
    p1 = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="short_answer",
        question="简述进程与线程的区别",
        knowledge_points=[],
        order_index=0,
    )
    p2 = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="short_answer",
        question="什么是虚拟内存与缺页中断？",
        knowledge_points=[],
        order_index=1,
    )
    db_session.add_all([p1, p2])
    await db_session.flush()

    class _FakeLLM:
        provider_name = "fake_real"

        def __init__(self):
            self.calls = 0

        async def extract(self, system_prompt: str, user_msg: str):
            self.calls += 1
            if self.calls == 1:
                return (
                    json.dumps(
                        [
                            {"title": "进程管理", "parent_title": None},
                            {"title": "内存管理", "parent_title": None},
                        ],
                        ensure_ascii=False,
                    ),
                    {},
                )
            return (
                json.dumps(
                    {"assignments": [{"i": 0, "chapter_index": 0}]},
                    ensure_ascii=False,
                ),
                {},
            )

    with patch("services.problem_sets.chapters_ai._get_optional_llm_client", return_value=_FakeLLM()):
        res = await reconcile_problem_set_chapters(
            db_session,
            problem_set_id=ps.id,
            user=user,
            allow_create_sections=True,
            problem_ids=[p1.id],
            use_llm=True,
        )

    assert res["used_llm"] is True
    assert res["sections_created"] == 2
    assert res["problems_assigned"] == 1
    assert p1.section_id is not None
    assert p2.section_id is None


@pytest.mark.asyncio
async def test_get_problem_set_detail_rolls_up_child_chapter_counts(db_session):
    from services.problem_sets.service import get_problem_set_detail

    user = User(
        id=uuid.uuid4(),
        email=f"u-{uuid.uuid4().hex[:8]}@test.local",
        name="tester",
        hashed_password="x",
        role="user",
    )
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="计网层级计数测试",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)
    parent_sec = ProblemSetSection(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        section_type="chapter",
        title="第3章 数据链路层",
        order_index=0,
    )
    child_a = ProblemSetSection(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        parent_id=parent_sec.id,
        section_type="chapter",
        title="差错控制与流量控制",
        order_index=1,
    )
    child_b = ProblemSetSection(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        parent_id=parent_sec.id,
        section_type="chapter",
        title="介质访问控制",
        order_index=2,
    )
    db_session.add_all([parent_sec, child_a, child_b])
    probs = [
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            section_id=parent_sec.id,
            question_type="mc",
            question=f"父章综合题 {i}",
            order_index=i,
        )
        for i in range(2)
    ] + [
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            section_id=child_a.id,
            question_type="mc",
            question=f"子章A题 {i}",
            order_index=10 + i,
        )
        for i in range(3)
    ] + [
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            section_id=child_b.id,
            question_type="mc",
            question=f"子章B题 {i}",
            order_index=20 + i,
        )
        for i in range(4)
    ]
    db_session.add_all(probs)
    await db_session.flush()

    detail = await get_problem_set_detail(db_session, problem_set_id=ps.id, user=user)
    count_by_title = {s["title"]: s["problem_count"] for s in detail["sections"]}
    assert count_by_title["差错控制与流量控制"] == 3
    assert count_by_title["介质访问控制"] == 4
    # 父章节汇总自身 2 + 子章节 3 + 4 = 9，与点击父章节子树筛选口径一致
    assert count_by_title["第3章 数据链路层"] == 9


def test_docx_visual_emphasis_preserves_color_and_highlight_and_strips_on_normalize():
    import io
    from docx import Document
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import RGBColor
    from services.practice.annotation import normalize_question_options, strip_visual_mark_tags
    from services.upload_utils import extract_docx_text_from_bytes

    doc = Document()
    p1 = doc.add_paragraph("1. 首次提出软件工程概念的会议是（ ）。")
    p2 = doc.add_paragraph()
    p2.add_run("A. 1958 年 ACM 会议　")
    r_red = p2.add_run("B. 1968 年 ")
    r_red.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
    r_red2 = p2.add_run("NATO 会议")
    r_red2.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
    p3 = doc.add_paragraph()
    r_hi = p3.add_run("C. 高亮标答选项")
    r_hi.font.highlight_color = WD_COLOR_INDEX.YELLOW

    buf = io.BytesIO()
    doc.save(buf)
    extracted = extract_docx_text_from_bytes(buf.getvalue())

    assert "<mark>B. 1968 年 NATO 会议</mark>" in extracted
    assert "<mark>C. 高亮标答选项</mark>" in extracted
    assert "<mark>A." not in extracted
    assert strip_visual_mark_tags("<mark>B. 1968 年 NATO 会议</mark>") == "B. 1968 年 NATO 会议"
    opts = normalize_question_options({"A": "普通选项", "B": "<mark>标红选项</mark>"})
    assert opts == {"A": "普通选项", "B": "标红选项"}


def test_indefinite_choice_and_error_correction_headings_not_chapters():
    from services.import_center.chapter_alignment import (
        extract_chapters_from_text,
        extract_section_spans,
        is_question_type_group_heading,
    )

    assert is_question_type_group_heading("三、不定项选择题")
    assert is_question_type_group_heading("四、用例图改错题")
    assert is_question_type_group_heading("五、综合应用题")

    sample = (
        "《软件工程导论》期末复习\n"
        "一、单项选择题\n1. 题干A\n"
        "三、不定项选择题\n1. 下列正确的有（ABCDEFG）。\n"
        "四、用例图改错题\n"
        "五、综合应用题\n"
    )
    assert extract_chapters_from_text(sample) == []
    spans = extract_section_spans(sample)
    sel_spans = [s for s in spans if "ABCDEFG" in s.text]
    assert len(sel_spans) == 1
    assert sel_spans[0].section_type == "select_all"
    assert sel_spans[0].chapter_title is None


def test_dedupe_key_and_fingerprint_normalize_cjk_spaces_and_fullwidth_parens():
    from services.practice.annotation import (
        build_problem_content_fingerprint,
        build_question_dedupe_key,
    )

    q1 = "以下关于 HTTP 特点的描述中错误的是(    )"
    q2 = "以下关于HTTP特点的描述中错误的是（）"
    opts1 = {"A": "HTTP1.0 默认非持续连接", "B": "需要建立 TCP 连接"}
    opts2 = {"A": "HTTP1.0默认非持续连接", "B": "需要建立TCP连接"}

    assert build_question_dedupe_key(q1) == build_question_dedupe_key(q2)
    assert build_problem_content_fingerprint(q1, opts1) == build_problem_content_fingerprint(
        q2, opts2
    )

    # 下划线长度与全半角括号差异也应归一化为同一指纹，但数值差异绝不能碰撞
    s1 = "如果一个C类网络用掩码255.255.255.192划分子网，那么会有____个可用的子网。(    )"
    s2 = "如果一个C类网络用掩码255.255.255.192划分子网，那么会有______个可用的子网。（ ）"
    s3 = "如果一个C类网络用掩码255.255.255.224划分子网，那么会有____个可用的子网。(    )"
    assert build_problem_content_fingerprint(s1) == build_problem_content_fingerprint(s2)
    assert build_problem_content_fingerprint(s1) != build_problem_content_fingerprint(s3)


@pytest.mark.asyncio
async def test_batch_manage_chapter_sections_reparent_merge_delete_and_guards(db_session):
    from libs.exceptions import ValidationError
    from services.problem_sets.service import batch_manage_chapter_sections

    user = User(
        id=uuid.uuid4(),
        email=f"batch-{uuid.uuid4().hex[:8]}@test.local",
        name="tester",
        hashed_password="x",
        role="user",
    )
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="章节批量管理测试集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)

    sec_a = ProblemSetSection(
        id=uuid.uuid4(), problem_set_id=ps.id, section_type="chapter", title="章A", order_index=0
    )
    sec_b = ProblemSetSection(
        id=uuid.uuid4(), problem_set_id=ps.id, section_type="chapter", title="章B", order_index=1
    )
    sec_c = ProblemSetSection(
        id=uuid.uuid4(), problem_set_id=ps.id, section_type="chapter", title="章C", order_index=2
    )
    sec_d = ProblemSetSection(
        id=uuid.uuid4(), problem_set_id=ps.id, section_type="chapter", title="章D", order_index=3
    )
    paper_sec = ProblemSetSection(
        id=uuid.uuid4(), problem_set_id=ps.id, section_type="paper", title="试卷1", order_index=4
    )
    db_session.add_all([sec_a, sec_b, sec_c, sec_d, paper_sec])
    await db_session.flush()

    p_active = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        section_id=sec_a.id,
        question_type="mc",
        question="章A 活跃题",
        order_index=0,
    )
    p_archived = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        section_id=sec_a.id,
        question_type="mc",
        question="章A 归档题",
        is_archived=True,
        order_index=1,
    )
    p_d = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        section_id=sec_d.id,
        question_type="mc",
        question="章D 活跃题",
        order_index=2,
    )
    db_session.add_all([p_active, p_archived, p_d])
    await db_session.flush()

    # 1. 禁止操作 paper 套卷
    with pytest.raises(ValidationError):
        await batch_manage_chapter_sections(
            db_session,
            problem_set_id=ps.id,
            user=user,
            action="delete",
            section_ids=[paper_sec.id],
        )

    # 2. reparent：建立 A -> B -> C，随后拦截把 A 移到 C 下（防环）
    res_rep1 = await batch_manage_chapter_sections(
        db_session,
        problem_set_id=ps.id,
        user=user,
        action="reparent",
        section_ids=[sec_b.id],
        target_parent_id=sec_a.id,
    )
    assert res_rep1["affected_sections"] == 1
    res_rep2 = await batch_manage_chapter_sections(
        db_session,
        problem_set_id=ps.id,
        user=user,
        action="reparent",
        section_ids=[sec_c.id],
        target_parent_id=sec_b.id,
    )
    assert res_rep2["affected_sections"] == 1

    with pytest.raises(ValidationError):
        await batch_manage_chapter_sections(
            db_session,
            problem_set_id=ps.id,
            user=user,
            action="reparent",
            section_ids=[sec_a.id],
            target_parent_id=sec_c.id,
        )

    # 3. merge：把祖先 A 合并到孙子 C（A -> B -> C，B 为存活子节点），应无环：C 提顶层、B 挂到 C 下、A 的活跃与归档题全迁入 C
    res_merge = await batch_manage_chapter_sections(
        db_session,
        problem_set_id=ps.id,
        user=user,
        action="merge",
        section_ids=[sec_a.id, sec_c.id],
        target_section_id=sec_c.id,
    )
    assert res_merge["affected_sections"] == 1
    assert res_merge["reassigned_problems"] == 1
    assert res_merge["target_section_id"] == sec_c.id

    await db_session.refresh(sec_b)
    await db_session.refresh(sec_c)
    await db_session.refresh(p_active)
    await db_session.refresh(p_archived)
    assert sec_c.parent_id is None
    assert sec_b.parent_id == sec_c.id
    assert p_active.section_id == sec_c.id
    assert p_archived.section_id == sec_c.id
    assert (
        await db_session.execute(select(ProblemSetSection).where(ProblemSetSection.id == sec_a.id))
    ).scalar_one_or_none() is None

    # 4. delete：删掉 C（含子章节 B）和 D，删章不删题，存活子章节 B 提升为顶层
    res_del = await batch_manage_chapter_sections(
        db_session,
        problem_set_id=ps.id,
        user=user,
        action="delete",
        section_ids=[sec_c.id, sec_d.id],
    )
    assert res_del["affected_sections"] == 2
    assert res_del["reassigned_problems"] == 2

    await db_session.refresh(sec_b)
    await db_session.refresh(p_active)
    await db_session.refresh(p_d)
    assert sec_b.parent_id is None
    assert p_active.section_id is None
    assert p_d.section_id is None


@pytest.mark.asyncio
async def test_llm_chunk_failure_retries_half_split_and_never_silently_falls_back(monkeypatch):
    from libs.exceptions import LLMUnavailableError
    from services.practice import importer

    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_ATTEMPTS", 2)

    # 1. 大分片首次 2 次失败后，自动对半拆块重跑成功，绝不触发规则降级
    big_left = "1. " + ("左侧长题干内容测试" * 80) + "\nA. 1 B. 2\n"
    big_right = "2. " + ("右侧长题干内容测试" * 80) + "\nA. 3 B. 4\n"
    big_chunk = big_left + big_right
    assert len(big_chunk) > 1200

    class _HalfSplitRecoverLLM:
        provider_name = "fake_real"

        async def chat(self, system_prompt: str, user_msg: str, temperature: float = 0.0):
            # 整块请求（同时含左和右）模拟截断失败；拆成单半块后成功返回
            if "左侧长题干内容测试" in user_msg and "右侧长题干内容测试" in user_msg:
                raise ValueError("simulated truncated json")
            if "左侧长题干内容测试" in user_msg:
                return json.dumps([{"question_type": "mc", "question": "左题", "options": {"A": "1", "B": "2"}, "correct_answer": "A"}], ensure_ascii=False), {}
            return json.dumps([{"question_type": "mc", "question": "右题", "options": {"A": "3", "B": "4"}, "correct_answer": "B"}], ensure_ascii=False), {}

    monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: _HalfSplitRecoverLLM())
    warnings: list[str] = []
    items = await importer._parse_text_with_llm_fallback(
        big_chunk,
        warnings=warnings,
        raise_on_llm_unavailable=True,
    )
    assert len(items) == 2
    assert not warnings

    # 2. 当某个分片在重试与对半拆块后仍失败，且 raise_on_llm_unavailable=True 时，必须抛 LLMUnavailableError 暂停待用户确认，绝不静默降级
    class _PartialAlwaysFailLLM:
        provider_name = "fake_real"

        async def chat(self, system_prompt: str, user_msg: str, temperature: float = 0.0):
            if "CHUNK_BAD" in user_msg:
                raise RuntimeError("transient error")
            return json.dumps([{"question_type": "tf", "question": "好题", "correct_answer": "True"}], ensure_ascii=False), {}

    monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: _PartialAlwaysFailLLM())
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_CHARS", 80)
    two_chunks = "1. CHUNK_GOOD 第一块测试内容用于验证成功\n\n" + ("2. CHUNK_BAD 第二块测试内容用于验证禁止静默降级" * 3)
    with pytest.raises(LLMUnavailableError):
        await importer._parse_text_with_llm_fallback(
            two_chunks,
            warnings=[],
            raise_on_llm_unavailable=True,
        )
