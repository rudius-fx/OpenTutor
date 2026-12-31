"""v0.51.1：查重客观题答案/选项语义硬护栏、Step 1 通用题干防撞车与灰区严判回归测试。"""

from __future__ import annotations

import json
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from models.course import Course
from models.practice import PracticeProblem
from models.user import User
from services.practice import importer
from services.practice import question_similarity as qs
from services.sqlite_migrations import upgrade_sqlite


class _AlwaysMergeLLM:
    """模拟激进误判的 LLM：无论输入什么都返回 duplicate=true, match_index=1。"""

    provider_name = "deepseek"

    def __init__(self, *, batch: bool = False):
        self.batch = batch
        self.calls: list[tuple[str, str]] = []

    async def chat(self, system_prompt: str, user_message: str, **_kwargs):
        self.calls.append((system_prompt, user_message))
        if self.batch:
            import re

            cids = [int(m) for m in re.findall(r"case_id=(\d+)", user_message)]
            return json.dumps(
                [{"case_id": cid, "duplicate": True, "match_index": 1} for cid in cids]
            ), {}
        return '{"duplicate": true, "match_index": 1}', {}


# ── 1. 生产回归：JavaWeb 单选 132 vs 单选 61 / 单选 64 / 单选 121 ──


def test_real_javaweb_mc_132_blocked_while_121_remains_dedupable():
    q61 = qs.DedupeCandidate.build(
        question_type="mc",
        question="在Java Web的Servlet开发中，用于封装HTTP请求的所有信息，包括请求参数、请求头、请求方法等的内置对象是(   )。",
        options={
            "A": "session内置对象",
            "B": "out内置对象",
            "C": "application内置对象",
            "D": "request内置对象",
        },
        correct_answer="D",
    )
    q64 = qs.DedupeCandidate.build(
        question_type="mc",
        question="在Servlet技术中，用于处理客户端HTTP请求并生成响应的核心接口是（  ）。",
        options={
            "A": "ServletContext",
            "B": "ServletRequest",
            "C": "Servlet",
            "D": "ServletConfig",
        },
        correct_answer="C",
    )
    q121 = qs.DedupeCandidate.build(
        question_type="mc",
        question="在Servlet技术中，用于处理客户端请求并生成响应的核心接口是(  )。",
        options={
            "A": "ServletConfig",
            "B": "ServletContext",
            "C": "Servlet",
            "D": "GenericServlet",
        },
        correct_answer="C",
    )
    q132 = qs.DedupeCandidate.build(
        question_type="mc",
        question="在Servlet中，用于封装客户端HTTP请求所有信息的对象是（  ）。",
        options={
            "A": "ServletContext",
            "B": "ServletConfig",
            "C": "HttpServletRequest",
            "D": "HttpServletResponse",
        },
        correct_answer="C",
    )

    # 132 与 61（不同选项池 + request内置对象 vs HttpServletRequest）及 64（同为字母 C，但内容 Servlet vs HttpServletRequest）均不可兼容
    assert qs.are_objective_answers_compatible(q132, q61) is False
    assert qs.are_objective_answers_compatible(q132, q64) is False
    assert qs.top_similar_candidates(q132, [q61, q64]) == []

    # 121 与 64（正确选项均为 Servlet，且 3/4 选项一致）仍应进入灰区候选池
    assert qs.are_objective_answers_compatible(q121, q64) is True
    ranked = qs.top_similar_candidates(q121, [q61, q64])
    assert [idx for idx, _ in ranked] == [1]


def test_mc_shuffled_options_compatible_but_twin_and_all_above_blocked():
    # (a) 选项顺序打乱（A <-> C），正确选项文本同为 Servlet -> 兼容
    a = qs.DedupeCandidate.build(
        question_type="mc",
        question="处理客户端HTTP请求并生成响应的核心接口是（ ）。",
        options={"A": "Servlet", "B": "ServletContext", "C": "ServletRequest", "D": "ServletConfig"},
        correct_answer="A",
    )
    b = qs.DedupeCandidate.build(
        question_type="mc",
        question="处理客户端请求并生成响应的核心接口是（ ）。",
        options={"A": "ServletConfig", "B": "ServletContext", "C": "Servlet", "D": "ServletRequest"},
        correct_answer="C",
    )
    assert qs.are_objective_answers_compatible(a, b) is True

    # (b) 共享完全相同选项池的孪生对比题：HttpServletRequest vs HttpServletResponse（字符相似度高达 0.81）-> 拦截
    req_q = qs.DedupeCandidate.build(
        question_type="mc",
        question="在Servlet中，用于封装客户端HTTP请求信息的对象是（ ）。",
        options={"A": "ServletContext", "B": "ServletConfig", "C": "HttpServletRequest", "D": "HttpServletResponse"},
        correct_answer="C",
    )
    resp_q = qs.DedupeCandidate.build(
        question_type="mc",
        question="在Servlet中，用于封装服务端HTTP响应信息的对象是（ ）。",
        options={"A": "ServletContext", "B": "ServletConfig", "C": "HttpServletRequest", "D": "HttpServletResponse"},
        correct_answer="D",
    )
    assert qs.are_objective_answers_compatible(req_q, resp_q) is False
    assert qs.top_similar_candidates(resp_q, [req_q]) == []

    # (c) 两题答案均为「以上都是」但其余 3 个选项完全不同 -> 选项池重合不足拦截
    all1 = qs.DedupeCandidate.build(
        question_type="mc",
        question="关于Servlet生命周期，以下说法正确的是（ ）。",
        options={"A": "init只执行一次", "B": "service每次请求执行", "C": "destroy销毁前执行", "D": "以上都是"},
        correct_answer="D",
    )
    all2 = qs.DedupeCandidate.build(
        question_type="mc",
        question="关于JSP生命周期，以下说法正确的是（ ）。",
        options={"A": "翻译阶段生成Servlet", "B": "编译阶段生成class", "C": "执行阶段调用_jspService", "D": "以上都是"},
        correct_answer="D",
    )
    assert qs.are_objective_answers_compatible(all1, all2) is False


def test_tf_select_all_fill_blank_and_subjective_compatibility():
    # tf 正反互斥阻断；中英文同义兼容；单边缺答案兼容
    tf_t = qs.DedupeCandidate.build(question_type="tf", question="TCP是面向连接的协议。", options=None, correct_answer="正确")
    tf_t_en = qs.DedupeCandidate.build(question_type="tf", question="TCP 是面向连接的传输层协议。", options=None, correct_answer="True")
    tf_f = qs.DedupeCandidate.build(question_type="tf", question="TCP不是面向连接的协议。", options=None, correct_answer="False")
    tf_empty = qs.DedupeCandidate.build(question_type="tf", question="TCP是面向连接的协议。", options=None, correct_answer=None)
    assert qs.are_objective_answers_compatible(tf_t, tf_t_en) is True
    assert qs.are_objective_answers_compatible(tf_t, tf_f) is False
    assert qs.are_objective_answers_compatible(tf_t, tf_empty) is True

    # select_all：顺序无关兼容，个数或选项不同拦截
    sa_opts1 = {"A": "Servlet", "B": "Filter", "C": "Listener", "D": "JSP"}
    sa_opts2 = {"A": "Filter", "B": "Servlet", "C": "Listener", "D": "JSP"}
    sa1 = qs.DedupeCandidate.build(question_type="select_all", question="JavaWeb三大组件包括？", options=sa_opts1, correct_answer="A,B,C")
    sa2 = qs.DedupeCandidate.build(question_type="select_all", question="JavaWeb的三大核心组件有哪些？", options=sa_opts2, correct_answer="BAC")
    sa_diff_len = qs.DedupeCandidate.build(question_type="select_all", question="JavaWeb常用组件包括？", options=sa_opts1, correct_answer="A,B")
    sa_diff_item = qs.DedupeCandidate.build(question_type="select_all", question="JavaWeb常用组件包括？", options=sa_opts1, correct_answer="A,B,D")
    assert qs.are_objective_answers_compatible(sa1, sa2) is True
    assert qs.are_objective_answers_compatible(sa1, sa_diff_len) is False
    assert qs.are_objective_answers_compatible(sa1, sa_diff_item) is False

    # fill_blank：单 ASCII 标识/数字冲突拦截，合理措辞/中文数字兼容
    fb_req = qs.DedupeCandidate.build(question_type="fill_blank", question="封装请求对象为____", options=None, correct_answer="HttpServletRequest")
    fb_resp = qs.DedupeCandidate.build(question_type="fill_blank", question="封装响应对象为____", options=None, correct_answer="HttpServletResponse")
    fb_80 = qs.DedupeCandidate.build(question_type="fill_blank", question="HTTP默认端口是____", options=None, correct_answer="80")
    fb_443 = qs.DedupeCandidate.build(question_type="fill_blank", question="HTTPS默认端口是____", options=None, correct_answer="443")
    fb_tcp1 = qs.DedupeCandidate.build(question_type="fill_blank", question="互联网核心协议族是____", options=None, correct_answer="TCP/IP")
    fb_tcp2 = qs.DedupeCandidate.build(question_type="fill_blank", question="互联网的核心协议族称为____", options=None, correct_answer="TCP/IP协议")
    fb_num1 = qs.DedupeCandidate.build(question_type="fill_blank", question="TCP建立连接需要____握手", options=None, correct_answer="3次")
    fb_num2 = qs.DedupeCandidate.build(question_type="fill_blank", question="TCP建连需要____握手", options=None, correct_answer="三次")
    assert qs.are_objective_answers_compatible(fb_req, fb_resp) is False
    assert qs.are_objective_answers_compatible(fb_80, fb_443) is False
    assert qs.are_objective_answers_compatible(fb_tcp1, fb_tcp2) is True
    assert qs.are_objective_answers_compatible(fb_num1, fb_num2) is True

    # 主观题/编程题不因参考解答表述不同被拦截
    sa_s1 = qs.DedupeCandidate.build(question_type="short_answer", question="简述转发与重定向的区别。", options=None, correct_answer="转发是服务器内部跳转，URL不变。")
    sa_s2 = qs.DedupeCandidate.build(question_type="short_answer", question="请说明forward和redirect的差异。", options=None, correct_answer="1. 请求次数不同；2. 浏览器地址栏变化不同。")
    assert qs.are_objective_answers_compatible(sa_s1, sa_s2) is True


# ── 2. Prompt 展示与 Post-LLM 硬复核（单题 + 批量） ──


@pytest.mark.asyncio
async def test_post_llm_guard_rejects_conflicting_merge_and_formats_resolved_answer(monkeypatch):
    # Prompt 仍保留 (空) 规则且包含宁漏不误杀严判约束
    assert "(空)" in importer._LLM_DEDUPE_PROMPT
    assert "(空)" in importer._LLM_DEDUPE_BATCH_PROMPT
    assert "宁漏不误杀" in importer._LLM_DEDUPE_PROMPT
    assert "宁漏不误杀" in importer._LLM_DEDUPE_BATCH_PROMPT

    # _format_dedupe_block 显式展开选择题对应选项内容
    block = importer._format_dedupe_block(
        "【待导入题目】",
        question_type="mc",
        question="在Servlet中，用于封装客户端HTTP请求所有信息的对象是（  ）。",
        options={"A": "ServletContext", "B": "ServletConfig", "C": "HttpServletRequest", "D": "HttpServletResponse"},
        correct_answer="C",
    )
    assert "对应选项内容：HttpServletRequest" in block

    # 单题 LLM 强制误判 duplicate=true -> 后置护栏拦截，返回 (None, True)
    single_llm = _AlwaysMergeLLM(batch=False)
    idx, ok = await importer._llm_adjudicate_duplicate_with_status(
        item_question_type="mc",
        item_question="在Servlet中，用于封装客户端HTTP请求所有信息的对象是（  ）。",
        item_options={"A": "ServletContext", "B": "ServletConfig", "C": "HttpServletRequest", "D": "HttpServletResponse"},
        item_correct_answer="C",
        candidates=[
            {
                "question_type": "mc",
                "question": "在Servlet技术中，用于处理客户端HTTP请求并生成响应的核心接口是（  ）。",
                "options": {"A": "ServletContext", "B": "ServletRequest", "C": "Servlet", "D": "ServletConfig"},
                "correct_answer": "C",
            }
        ],
        client=single_llm,
    )
    assert idx is None
    assert ok is True

    # 批量 LLM 强制误判 duplicate=true -> 冲突项被置 None，合法同题保留匹配
    batch_llm = _AlwaysMergeLLM(batch=True)
    cases = [
        (
            0,
            {
                "question_type": "mc",
                "question": "封装客户端HTTP请求信息的对象是？",
                "options": {"A": "ServletContext", "B": "ServletConfig", "C": "HttpServletRequest", "D": "HttpServletResponse"},
                "correct_answer": "C",
            },
            [
                {
                    "question_type": "mc",
                    "question": "处理客户端HTTP请求并生成响应的核心接口是？",
                    "options": {"A": "ServletContext", "B": "ServletRequest", "C": "Servlet", "D": "ServletConfig"},
                    "correct_answer": "C",
                }
            ],
        ),
        (
            1,
            {
                "question_type": "mc",
                "question": "在Servlet技术中，用于处理客户端请求并生成响应的核心接口是(  )。",
                "options": {"A": "ServletConfig", "B": "ServletContext", "C": "Servlet", "D": "GenericServlet"},
                "correct_answer": "C",
            },
            [
                {
                    "question_type": "mc",
                    "question": "在Servlet技术中，用于处理客户端HTTP请求并生成响应的核心接口是（  ）。",
                    "options": {"A": "ServletContext", "B": "ServletRequest", "C": "Servlet", "D": "ServletConfig"},
                    "correct_answer": "C",
                }
            ],
        ),
        (
            2,
            {
                "question_type": "tf",
                "question": "TCP不是面向连接的协议。",
                "options": None,
                "correct_answer": "False",
            },
            [
                {
                    "question_type": "tf",
                    "question": "TCP是面向连接的协议。",
                    "options": None,
                    "correct_answer": "True",
                }
            ],
        ),
    ]
    res_map, all_ok = await importer._llm_adjudicate_duplicates_batch(cases, client=batch_llm)
    assert all_ok is True
    assert res_map[0] is None  # 132 vs 64 被硬护栏拦截
    assert res_map[1] == 0     # 121 vs 64 合法同题保留
    assert res_map[2] is None  # tf True vs False 被硬护栏拦截


# ── 3. Step 1 通用题干防撞车（预去重 + 正式入库 ordered_problem_ids） ──


@pytest.mark.asyncio
async def test_step1_generic_stem_different_options_not_collided_in_preview_and_db(tmp_path):
    generic_items = [
        {
            "question_type": "mc",
            "question": "以下说法正确的是（ ）。",
            "options": {"A": "TCP面向连接", "B": "UDP可靠传输", "C": "IP面向连接", "D": "ARP在传输层"},
            "correct_answer": "A",
        },
        {
            "question_type": "mc",
            "question": "以下说法正确的是（ ）。",
            "options": {"A": "Servlet默认多实例", "B": "JSP本质是Servlet", "C": "Filter不能修改响应", "D": "Cookie保存在服务端"},
            "correct_answer": "B",
        },
        # 与第 1 题完全重复的项，仍应被正常去重
        {
            "question_type": "mc",
            "question": "以下说法正确的是（ ）。",
            "options": {"A": "TCP面向连接", "B": "UDP可靠传输", "C": "IP面向连接", "D": "ARP在传输层"},
            "correct_answer": "A",
            "explanation": "互补解析应合并到第1题",
        },
    ]

    # (a) Import Center 预去重
    preview_res = await importer.deduplicate_candidate_problems(generic_items, skip_llm_dedupe=True)
    assert len(preview_res.items) == 2
    assert preview_res.skipped_duplicates == 1
    assert preview_res.items[0]["explanation"] == "互补解析应合并到第1题"
    assert preview_res.old_to_new_index == {0: 0, 1: 1, 2: 0}

    # (b) 正式落库 + 再次导入（验证 existing_indices_by_key 与 ordered_problem_ids 按 item.index 精准保序）
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0511_generic.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db:
            user = User(name="u511", email="u511@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="c511")
            db.add(course)
            await db.flush()

            res1 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=generic_items,
                input_format="items",
                skip_duplicates=True,
                skip_llm_dedupe=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res1.created_count == 2
            assert res1.skipped_duplicates == 1
            assert len(res1.ordered_problem_ids) == 2
            assert res1.ordered_problem_ids == [res1.created_problems[0].id, res1.created_problems[1].id]
            await db.commit()

            # 再次导入 1 道新题（同通用题干，第 3 套完全不同选项）+ 2 道已有题 -> 只新增 1 题、跳过 2 题
            res2 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[
                    generic_items[0],
                    generic_items[1],
                    {
                        "question_type": "mc",
                        "question": "以下说法正确的是（ ）。",
                        "options": {"A": "栈是先进先出", "B": "队列是后进先出", "C": "堆是完全二叉树", "D": "链表随机访问O(1)"},
                        "correct_answer": "C",
                    },
                ],
                input_format="items",
                skip_duplicates=True,
                skip_llm_dedupe=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res2.created_count == 1
            assert res2.skipped_duplicates == 2
            assert len(res2.ordered_problem_ids) == 3
            await db.commit()

            total = (
                await db.execute(
                    select(func.count()).select_from(PracticeProblem).where(PracticeProblem.course_id == course.id)
                )
            ).scalar()
            assert total == 3
    finally:
        await engine.dispose()
