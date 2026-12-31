"""v0.51.0 单元测试：零格式假设每题建议正则解析器、is_code_answer 全链路透传与 chapter_similarity 精准收敛。"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

API_DIR = Path(__file__).resolve().parents[1] / "apps" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from libs.exceptions import LLMUnavailableError
from schemas.quiz import ImportPreviewItem, ImportProblemItem
from services.import_center.chapter_alignment import chapter_similarity
from services.import_center.qa_matcher import AnswerEntry, match_questions_with_answers
from services.practice import importer
from services.practice.importer import (
    ImportJobCancelledError,
    _merge_complementary_problem_fields,
    ensure_fenced_code_answer,
    import_practice_problems,
)
from services.practice.item_regex_parser import (
    NumberedChunk,
    _completeness_score,
    _has_nested_quantifier,
    _split_numbered_chunk_in_half,
    chunk_numbered_lines,
    merge_chunks_by_line_intervals,
    number_nonempty_lines,
    parse_text_with_item_regex,
)


class _FakeHTTPStatusError(Exception):
    def __init__(self, status_code: int, message: str = "error") -> None:
        super().__init__(message)
        self.status_code = status_code


class _ScriptedLLM:
    provider_name = "deepseek"

    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    async def chat(self, system_prompt: str, user_msg: str, **kwargs: Any) -> tuple[str, dict[str, int]]:
        self.calls.append((system_prompt, user_msg))
        res = self._handler(system_prompt, user_msg, len(self.calls))
        if asyncio.iscoroutine(res):
            res = await res
        return res, {"input_tokens": 10, "output_tokens": 10}


# ── 1. 词法级 ReDoS 嵌套量词静态检测 ─────────────────────────────────────────


def test_lexical_redos_detector_catches_nested_quantifiers_and_allows_safe_regexes():
    # 典型灾难性回溯：应拦截
    assert _has_nested_quantifier(r"(\w+\s*)+$") is True
    assert _has_nested_quantifier(r"([\s\S]+)+$") is True
    assert _has_nested_quantifier(r"((a+))+$") is True
    assert _has_nested_quantifier(r"(?:[a-z]+){2,5}") is True

    # 含转义量词、字符类量词与字符类首字 `]` 字面量：不得误杀
    assert _has_nested_quantifier(r"(\*\*[^*]+\*\*)") is False
    assert _has_nested_quantifier(r"(x\+1)+") is False
    assert _has_nested_quantifier(r"([+*]+)") is False
    assert _has_nested_quantifier(r"([]a+]+)") is False
    assert _has_nested_quantifier(r"([^]a+]+)") is False
    assert _has_nested_quantifier(r"^- 题干：([\s\S]+?)(?=\n- 答案：|\Z)") is False


# ── 2. 每题建议正则核心解析、kp/d 组装、内部键清理与无答案不幻觉 ───────────────


@pytest.mark.asyncio
async def test_item_regex_core_extraction_marks_and_clean_keys():
    src = (
        "### 单选 1\n"
        "- 题干：下列关于 TCP 的说法正确的是（ ）。\n"
        "- 选项：\n"
        "  - A. 无连接\n"
        "  - <mark>B. 面向连接</mark>\n"
        "- 解析：TCP 传输前需三次握手。\n\n"
        "### 编程 2\n"
        "- 题干：使用 JSP 三大脚本元素计算面积。\n"
        "- 答案：声明 <%! %> 定义方法；脚本片段 <% %> 赋值；表达式 <%= %> 输出。\n"
        "- 解析：注意脚本表达式末尾不加分号。\n"
        "- 分值：5\n\n"
        "3. 求极限 $\\lim_{x\\to 0}\\frac{\\sin x}{x}$。\n"
    )

    def _handler(_sys: str, user_msg: str, _n: int) -> str:
        # 校验 user_msg 必须以 numbered_text 开头（对齐历史测试契约）
        assert user_msg.startswith("1|### 单选 1")
        return json.dumps(
            [
                {
                    "no": "1",
                    "t": "mc",
                    "lines": [1, 6],
                    "q_re": r"^- 题干：(.+)$",
                    "o_re": r"^\s*-\s*(?:<mark>)?([A-Z])\.\s*(.+?)(?:</mark>)?\s*$",
                    "a_val": "B",
                    "e_re": r"^- 解析：(.+)$",
                    "kp": ["TCP", "三次握手"],
                    "d": 1,
                },
                {
                    "no": "2",
                    "t": "coding",
                    "lines": [7, 11],
                    "q_re": r"^- 题干：(.+)$",
                    "a_re": r"^- 答案：(.+)$",
                    "e_re": r"^- 解析：([\s\S]+?)(?=\n- 分值：|\Z)",
                    "code": False,
                    "kp": ["JSP脚本元素"],
                    "d": 2,
                },
                {
                    "no": "3",
                    "t": "short_answer",
                    "lines": [12, 12],
                    "q_re": r"^3\.\s*(.+)$",
                    "kp": ["重要极限"],
                },
            ],
            ensure_ascii=False,
        )

    items = await parse_text_with_item_regex(src, client=_ScriptedLLM(_handler), raise_on_llm_unavailable=True)
    assert len(items) == 3

    # 校验全部内部临时键已彻底清理
    for it in items:
        assert not any(k.startswith("_") for k in it), f"Leaked internal key in {it}"

    assert items[0]["question"] == "下列关于 TCP 的说法正确的是（ ）。"
    assert items[0]["options"] == {"A": "无连接", "B": "面向连接"}
    assert items[0]["correct_answer"] == "B"
    assert items[0]["explanation"] == "TCP 传输前需三次握手。"
    assert items[0]["knowledge_points"] == ["TCP", "三次握手"]
    assert items[0]["difficulty_layer"] == 1
    assert items[0]["is_code_answer"] is None  # 未提供 code 布尔值

    # 编程中文要点：保留裸文本不提前包围栏，且 is_code_answer=False 透传给下游跳过误围栏
    assert items[1]["question_type"] == "coding"
    assert items[1]["correct_answer"].startswith("声明 <%! %>")
    assert "```" not in items[1]["correct_answer"]
    assert items[1]["explanation"] == "注意脚本表达式末尾不加分号。"
    assert items[1]["is_code_answer"] is False

    # 无答案题干：correct_answer 与 is_code_answer 均为 None
    assert items[2]["question"] == r"求极限 $\lim_{x\to 0}\frac{\sin x}{x}$。"
    assert items[2]["correct_answer"] is None
    assert items[2]["is_code_answer"] is None


# ── 3. 确定性字段自愈、防 None/"" 抹空、no_improvement 保护、防风暴与超长切片 ───


@pytest.mark.asyncio
async def test_deterministic_field_heal_guards_and_option_topology():
    src = (
        "1. 下列哪项正确？\n"
        "A. 选项一\n"
        "B. 选项二\n"
        "C. 选项三\n"
        "答案：A\n"
        "解析：这是完整解析。\n\n"
        "2. 另一道选择题（缺捕获组 + 缺A拓扑修复）\n"
        "（）A. 甲 B. 乙 C. 丙\n"
        "答案：B\n\n"
        "3. 第三道完全正常的判断题。\n"
        "答案：正确\n"
    )

    def _handler(sys_prompt: str, user_msg: str, n: int) -> str:
        if n == 1:
            return json.dumps(
                [
                    {
                        "no": "1",
                        "t": "mc",
                        "lines": [1, 6],
                        "q_re": r"^1\.\s*(.+)$",
                        "o_re": r"^([A-C])\.\s*(.+)$",
                        "a_val": "A",
                        "e_re": r"^解析不存在：(.+)$",  # 故意 no_match 触发 e_re 自愈
                    },
                    {
                        "no": "2",
                        "t": "mc",
                        "lines": [7, 9],
                        "q_re": r"^2\.\s*.+$",  # 故意 missing_group1 触发 q_re 自愈（1/3 <= 35% 不拒片）
                        "o_re": r"(?:^|\s)([A-C])\.\s*([^\s]+)",  # 漏抓 A（仅 B,C）触发 missing_leading_option_A
                        "a_val": "B",
                    },
                    {
                        "no": "3",
                        "t": "tf",
                        "lines": [10, 11],
                        "q_re": r"^3\.\s*(.+)$",
                        "a_val": "True",
                    },
                ],
                ensure_ascii=False,
            )
        # 单题自愈调用
        if "解析不存在" in user_msg:
            # 故意在自愈响应里将未出错的 o_re 置 null、q_re 置空串 ""，验证防抹空守卫！
            return json.dumps(
                {
                    "q_re": "",
                    "o_re": None,
                    "e_re": r"^解析：(.+)$",
                },
                ensure_ascii=False,
            )
        # 第 2 题同时修复 missing_group1 与 missing_leading_option_A
        return json.dumps(
            {
                "q_re": r"^2\.\s*(.+)$",
                "o_re": r"([A-C])\.\s*([^\s]+)",
            },
            ensure_ascii=False,
        )

    llm = _ScriptedLLM(_handler)
    items = await parse_text_with_item_regex(src, client=llm, raise_on_llm_unavailable=True)
    assert len(items) == 3
    assert len(llm.calls) == 3  # 1 主调用 + 2 单题自愈

    # 第 1 题：e_re 修复成功，同时原有 q 与 options 绝未被 null/"" 抹空
    assert items[0]["question"] == "下列哪项正确？"
    assert items[0]["options"] == {"A": "选项一", "B": "选项二", "C": "选项三"}
    assert items[0]["explanation"] == "这是完整解析。"

    # 第 2 题：missing_group1 与 missing_leading_option_A 均被自愈修复
    assert items[1]["question"] == "另一道选择题（缺捕获组 + 缺A拓扑修复）"
    assert items[1]["options"] == {"A": "甲", "B": "乙", "C": "丙"}
    assert items[2]["question"] == "第三道完全正常的判断题。"


@pytest.mark.asyncio
async def test_field_heal_no_improvement_preserves_original_and_storm_triggers_chunk_retry(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)

    # 场景 A：自愈无改善（错误数未减少）时保留原有效 item，不盲覆盖
    src_a = "1. 测试题\nA. 一\nB. 二\n答案：A\n解析：原解析\n"

    def _handler_a(_sys: str, _msg: str, n: int) -> str:
        if n == 1:
            return json.dumps(
                [
                    {
                        "no": "1",
                        "t": "mc",
                        "lines": [1, 5],
                        "q_re": r"^1\.\s*(.+)$",
                        "o_re": r"^([A-B])\.\s*(.+)$",
                        "a_val": "A",
                        "e_re": r"^错前缀：(.+)$",  # 1 错
                    }
                ]
            )
        # 自愈返回把 e_re 修好但把 q_re 改坏或仍留 1 错 -> 必须拒绝覆盖保留原项
        return json.dumps({"o_re": r"^不存在([A-B])(.+)$", "e_re": r"^解析：(.+)$"})

    items_a = await parse_text_with_item_regex(src_a, client=_ScriptedLLM(_handler_a), raise_on_llm_unavailable=True)
    assert len(items_a) == 1
    assert items_a[0]["options"] == {"A": "一", "B": "二"}
    assert items_a[0]["explanation"] is None

    # 场景 B：4 题中有 3 题（75% > 50%）需要自愈 -> 直接整片拒片重试，不发 3 次单题自愈风暴
    src_b = "\n".join(f"{i}. 题目{i}\n解析：解{i}" for i in range(1, 5))

    def _handler_b(_sys: str, _msg: str, n: int) -> str:
        if n == 1:
            return json.dumps(
                [
                    {"no": str(i), "t": "short_answer", "lines": [2 * i - 1, 2 * i], "q_re": rf"^{i}\.\s*(.+)$", "e_re": r"^错：(.+)$"}
                    for i in range(1, 5)
                ]
            )
        return json.dumps(
            [
                {"no": str(i), "t": "short_answer", "lines": [2 * i - 1, 2 * i], "q_re": rf"^{i}\.\s*(.+)$", "e_re": r"^解析：(.+)$"}
                for i in range(1, 5)
            ]
        )

    llm_b = _ScriptedLLM(_handler_b)
    items_b = await parse_text_with_item_regex(src_b, client=llm_b, raise_on_llm_unavailable=True)
    assert len(items_b) == 4
    assert len(llm_b.calls) == 2  # 整片重试 1 次即过，而非 1 + 4 次风暴
    assert all(it["explanation"] == f"解{i}" for i, it in enumerate(items_b, start=1))


@pytest.mark.asyncio
async def test_slice_too_long_skips_single_item_heal(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_CHARS", 20000)
    huge_line = "1. " + ("超长内容" * 3500)  # > 12000 chars
    src = f"{huge_line}\n2. 正常短题\n答案：正确\n"

    def _handler(_sys: str, _msg: str, _n: int) -> str:
        return json.dumps(
            [
                {"no": "1", "t": "short_answer", "lines": [1, 1], "q_re": r"^1\.\s*(.+)$"},
                {"no": "2", "t": "tf", "lines": [2, 3], "q_re": r"^2\.\s*(.+)$", "a_val": "True"},
                {"no": "3", "t": "tf", "lines": [2, 3], "q_re": r"^2\.\s*(.+)$", "a_val": "True"},
            ]
        )

    llm = _ScriptedLLM(_handler)
    items = await parse_text_with_item_regex(src, client=llm, raise_on_llm_unavailable=True)
    # 1/3 <= 35% 不触发拒片，且超长切片绝不进入单题自愈（仅 1 次主调用）
    assert len(llm.calls) == 1
    assert len(items) == 2


# ── 4. 纯拓扑连续 >= 2 行中间夹心空洞复核 ─────────────────────────────────────


@pytest.mark.asyncio
async def test_contiguous_interior_gap_review_triggers_only_on_multiline_gap():
    # 题 1 有连续 2 行未消费路由表夹在题干和选项之间 -> 触发复核补回；
    # 题 2 仅夹 1 行 "- 选项：" -> 绝不误触复核
    src = (
        "1. 根据如下路由表转发分组：\n"
        "| 目的网络 | 接口 |\n"
        "| 10.0.0.0/8 | S1 |\n"
        "A. S1\n"
        "B. S2\n"
        "答案：A\n\n"
        "2. 普通单选题\n"
        "- 选项：\n"
        "A. 正确项\n"
        "B. 错误项\n"
        "答案：A\n"
    )

    def _handler(sys_prompt: str, user_msg: str, n: int) -> str:
        if n == 1:
            return json.dumps(
                [
                    {
                        "no": "1",
                        "t": "mc",
                        "lines": [1, 6],
                        "q_re": r"^1\.\s*(.+)$",  # 漏掉第 2~3 行路由表
                        "o_re": r"^([A-B])\.\s*(.+)$",
                        "a_val": "A",
                    },
                    {
                        "no": "2",
                        "t": "mc",
                        "lines": [7, 11],
                        "q_re": r"^2\.\s*(.+)$",
                        "o_re": r"^([A-B])\.\s*(.+)$",
                        "a_val": "A",
                    },
                ],
                ensure_ascii=False,
            )
        assert "R1, R2" in user_msg
        # 故意带 o_re=None 验证空洞复核不抹空已有选项
        return json.dumps(
            {
                "keep_original": False,
                "q_re": r"^1\.\s*([\s\S]+?)(?=\nA\.)",
                "o_re": None,
            },
            ensure_ascii=False,
        )

    llm = _ScriptedLLM(_handler)
    items = await parse_text_with_item_regex(src, client=llm, raise_on_llm_unavailable=True)
    assert len(llm.calls) == 2  # 仅题 1 触发，题 2 零误触
    assert "| 10.0.0.0/8 | S1 |" in items[0]["question"]
    assert items[0]["options"] == {"A": "S1", "B": "S2"}


# ── 5. 跨分片行区间去重、防误合并吞真题、同片共材料、带重叠对半切与保序锚点 ────


def test_merge_intervals_guards_same_chunk_siblings_multi_hit_and_log1p_score():
    c1 = NumberedChunk(1, 20, "", "")
    c2 = NumberedChunk(10, 30, "", "")

    # (a) 同分片共材料兄弟题（同 chunk 区间高度重叠）不得互杀
    sib1 = {"question_no": "1", "question": "根据材料判断条件一", "correct_answer": "A", "_span_start": 1, "_span_end": 8}
    sib2 = {"question_no": "2", "question": "根据材料判断条件二", "correct_answer": "B", "_span_start": 1, "_span_end": 9}

    # (b) 后片误将前片两道完整真题合并成 1 条 -> 多命中守卫保留原有两道独立真题
    q3 = {"question_no": "3", "question": "独立题三", "correct_answer": "C", "_span_start": 11, "_span_end": 13}
    q4 = {"question_no": "4", "question": "独立题四", "correct_answer": "D", "_span_start": 14, "_span_end": 16}
    q34_merged = {"question_no": "3", "question": "独立题三\n独立题四（误合并长题干）", "correct_answer": "C", "_span_start": 11, "_span_end": 16}

    # (c) 前片将一题腰斩为两段残片（均无实质答案/选项且无互异题号），后片完整题应全部清理替换
    frag1 = {"question_no": "5", "question": "长题前半段", "correct_answer": None, "_span_start": 17, "_span_end": 18}
    frag2 = {"question_no": None, "question": "长题后半段要求", "correct_answer": None, "_span_start": 19, "_span_end": 20}
    q5_full = {"question_no": "5", "question": "长题完整题干", "correct_answer": "完整参考解答", "_span_start": 17, "_span_end": 20}

    merged = merge_chunks_by_line_intervals([(c1, [sib1, sib2, q3, q4, frag1, frag2]), (c2, [q34_merged, q5_full])])
    qnos = [x.get("question_no") for x in merged]
    assert qnos == ["1", "2", "3", "4", "5"]
    assert merged[4]["correct_answer"] == "完整参考解答"

    # (d) 无触顶单调 log1p 打分：超长解答题（560 字 11 行 vs 640 字 12 行）不饱和
    short_copy = {"question": "大题", "correct_answer": "答" * 560, "_span_start": 1, "_span_end": 12}
    long_copy = {"question": "大题", "correct_answer": "答" * 640, "_span_start": 1, "_span_end": 13}
    assert _completeness_score(long_copy) > _completeness_score(short_copy)


@pytest.mark.asyncio
async def test_half_split_midpoint_overlap_and_fallback_order_preservation(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_ATTEMPTS", 1)

    # 验证 _split_numbered_chunk_in_half 对 8 行 chunk 产出带重叠且严格短于原片的两半
    lines = [f"行{i}" for i in range(1, 9)]
    c = NumberedChunk(1, 8, "\n".join(f"{i}|行{i}" for i in range(1, 9)), "\n".join(lines))
    halves = _split_numbered_chunk_in_half(c, overlap_lines=20)
    assert halves is not None
    left, right = halves
    assert left.start_line == 1 and left.end_line < 8
    assert right.start_line > 1 and right.end_line == 8
    assert left.end_line >= right.start_line  # 存在中点重叠

    # 端到端验证：中间第 2 片失败降级时，降级条目严格留在第 1 片与第 3 片之间（不甩尾）
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_CHARS", 120)
    src = "\n".join(
        [
            "1. 第一片题目内容足够长以便独自占满第一个分片的字符配额避免和后面混在一起",
            "第一片答案：对，这里补充一些文字拉长整片内容",
            "2. 第二片题目内容足够长以便独自占满第二个分片的字符配额触发降级回退逻辑",
            "第二片答案：错，这里补充一些文字拉长整片内容",
            "3. 第三片题目内容足够长以便独自占满第三个分片的字符配额校验最终顺序位置",
            "第三片答案：对，这里补充一些文字拉长整片内容",
        ]
    )

    def _handler(_sys: str, user_msg: str, _n: int) -> str:
        first_line = user_msg.splitlines()[0]
        if first_line.startswith("1|"):
            return json.dumps([{"no": "1", "t": "tf", "lines": [1, 2], "q_re": r"^1\.\s*(.+)$", "a_val": "True"}])
        if first_line.startswith("5|"):
            return json.dumps([{"no": "3", "t": "tf", "lines": [5, 6], "q_re": r"^3\.\s*(.+)$", "a_val": "True"}])
        return "not-valid-json"

    warnings: list[str] = []
    items = await parse_text_with_item_regex(
        src,
        warnings=warnings,
        client=_ScriptedLLM(_handler),
        raise_on_llm_unavailable=False,
        chunk_fallback_fn=lambda txt: [{"question_type": "tf", "question": "第二片降级题", "correct_answer": "False"}],
    )
    qs = [it["question"] for it in items]
    assert len(qs) == 3
    assert qs[0].startswith("第一片题目")
    assert qs[1] == "第二片降级题"
    assert qs[2].startswith("第三片题目")


# ── 6. Semaphore(1) 零死锁、内层 402 取消防风暴、取消传播与截断 JSON 容错 ──────


@pytest.mark.asyncio
async def test_semaphore_one_no_deadlock_and_inner_402_cancels_siblings():
    src = (
        "1. 题一\n解析：解一\n"
        "2. 题二\n解析：解二\n"
        "3. 题三\n解析：解三\n"
    )
    # (a) Semaphore(1) 下触发单题自愈绝不死锁
    def _heal_ok(_sys: str, _msg: str, n: int) -> str:
        if n == 1:
            return json.dumps(
                [
                    {"no": "1", "t": "short_answer", "lines": [1, 2], "q_re": r"^1\.\s*(.+)$", "e_re": r"^错：(.+)$"},
                    {"no": "2", "t": "short_answer", "lines": [3, 4], "q_re": r"^2\.\s*(.+)$", "e_re": r"^解析：(.+)$"},
                    {"no": "3", "t": "short_answer", "lines": [5, 6], "q_re": r"^3\.\s*(.+)$", "e_re": r"^解析：(.+)$"},
                ]
            )
        return json.dumps({"e_re": r"^解析：(.+)$"})

    items = await asyncio.wait_for(
        parse_text_with_item_regex(
            src,
            client=_ScriptedLLM(_heal_ok),
            semaphore=asyncio.Semaphore(1),
            raise_on_llm_unavailable=True,
        ),
        timeout=5.0,
    )
    assert len(items) == 3
    assert items[0]["explanation"] == "解一"

    # (b) 内层并发自愈遇 402 立即抛出并取消其余未发出任务（零风暴）
    call_count = 0

    async def _inner_402(_sys: str, _msg: str, n: int) -> str:
        nonlocal call_count
        call_count += 1
        if n == 1:
            return json.dumps(
                [
                    {"no": "1", "t": "short_answer", "lines": [1, 2], "q_re": r"^1\.\s*(.+)$", "e_re": r"^错：(.+)$"},
                    {"no": "2", "t": "short_answer", "lines": [3, 4], "q_re": r"^2\.\s*(.+)$", "e_re": r"^错：(.+)$"},
                    {"no": "3", "t": "short_answer", "lines": [5, 6], "q_re": r"^3\.\s*(.+)$", "e_re": r"^解析：(.+)$"},
                    {"no": "4", "t": "short_answer", "lines": [5, 6], "q_re": r"^3\.\s*(.+)$", "e_re": r"^解析：(.+)$"},
                ]
            )
        raise _FakeHTTPStatusError(402, "Insufficient Balance")

    with pytest.raises(LLMUnavailableError, match="402"):
        await parse_text_with_item_regex(
            src,
            client=_ScriptedLLM(_inner_402),
            semaphore=asyncio.Semaphore(1),  # 串行槽位验证首个 402 立即取消第二个排队任务
            raise_on_llm_unavailable=True,
        )
    assert call_count == 2  # 1 主调用 + 1 次 402 即止，第 2 个自愈任务被取消未执行


@pytest.mark.asyncio
async def test_cancel_propagation_mock_client_and_json_fallback_resilience(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_ATTEMPTS", 1)

    # Mock client 标记 is_mock_client=True
    class _MockLLM:
        provider_name = "mock"

    with pytest.raises(LLMUnavailableError) as exc_info:
        await parse_text_with_item_regex("1. 题", client=_MockLLM(), raise_on_llm_unavailable=True)
    assert getattr(exc_info.value, "is_mock_client", False) is True

    # is_cancelled 立即传播 ImportJobCancelledError
    with pytest.raises(ImportJobCancelledError):
        await parse_text_with_item_regex(
            "1. 题",
            client=_ScriptedLLM(lambda *a: "[]"),
            is_cancelled=lambda: True,
        )

    # 截断 JSON 分片在 raise_on_llm_unavailable=False 调 _parse_json_items 抛 ValidationError 时安全容错
    monkeypatch.setattr(importer, "LLM_CHUNK_MAX_CHARS", 80)
    raw = "\n".join(
        [
            '{"a": "第一段内容需要超过八十个字符才能独占第一个分片以便第二行独立切分到第二个分片里进行失败降级容错验证"}',
            '{"b": "第二段真正截断的不合法JSON内容也需要足够长以独立成片并且缺少右花括号和引号',
        ]
    )

    def _partial_fail(_sys: str, msg: str, _n: int) -> str:
        if "第一段" in msg:
            return json.dumps([{"question_type": "short_answer", "question": "<mark>直通题干</mark>", "correct_answer": "<mark>直通答</mark>", "explanation": "<mark>直通解</mark>"}])
        return "bad-json"

    warns: list[str] = []
    items = await parse_text_with_item_regex(
        raw,
        warnings=warns,
        client=_ScriptedLLM(_partial_fail),
        raise_on_llm_unavailable=False,
        chunk_fallback_fn=importer._parse_json_items,
    )
    assert len(items) == 1
    assert items[0]["question"] == "直通题干"
    assert items[0]["correct_answer"] == "直通答"
    assert items[0]["explanation"] == "直通解"
    assert any(w.startswith("llm_chunk_fallback_failed:") for w in warns)


# ── 7. is_code_answer 三态全链路透传（两阶段 Import Center & Quiz Import & qa_matcher）─


@pytest.mark.asyncio
async def test_is_code_answer_three_state_end_to_end_and_nested_fence_guard():
    # (a) ensure_fenced_code_answer(force=True) 含中文注释代码强包围栏 + 内嵌围栏幂等防嵌套
    cn_code = "// 计算梯形面积\nint area = (a + b) * h / 2;\nSystem.out.println(area);"
    assert ensure_fenced_code_answer(cn_code, force=True).startswith("```java\n")

    nested = "说明如下：\n```xml\n<web-app></web-app>\n```"
    assert ensure_fenced_code_answer(nested, force=True) == nested

    # (b) 两阶段干跑 -> ImportPreviewItem -> ImportProblemItem -> 二次规范化：
    # JSP 含 <%! %> 中文要点（is_code_answer=False）绝不被误套 ```html
    jsp_prose = "声明 <%! %> 定义周长方法；\n脚本片段 <% %> 定义变量；\n表达式 <%= %> 输出结果。"
    src_md = f"### 编程 1\n- 题干：用 JSP 脚本元素计算周长。\n- 答案：{jsp_prose}\n"

    def _coding_handler(_sys: str, _msg: str, _n: int) -> str:
        return json.dumps(
            [
                {
                    "no": "1",
                    "t": "coding",
                    "lines": [1, 5],
                    "q_re": r"^- 题干：(.+)$",
                    "a_re": r"^- 答案：([\s\S]+)$",
                    "code": False,
                }
            ],
            ensure_ascii=False,
        )

    dry1 = await import_practice_problems(
        None,
        raw_text=src_md,
        input_format="text",
        dry_run=True,
        skip_duplicates=False,
        use_llm_parser=True,
        llm_client=_ScriptedLLM(_coding_handler),
    )
    assert len(dry1.preview_items) == 1
    p0 = dry1.preview_items[0]
    assert p0["is_code_answer"] is False
    assert "```" not in (p0["correct_answer"] or "")

    # 模拟 /api/quiz/import-jobs -> /api/quiz/import 两阶段 Pydantic 往返透传
    preview_model = ImportPreviewItem(**p0)
    assert preview_model.is_code_answer is False
    apply_item = ImportProblemItem(
        question=preview_model.question,
        question_type=preview_model.question_type,
        correct_answer=preview_model.correct_answer,
        is_code_answer=preview_model.is_code_answer,
    )
    dry2 = await import_practice_problems(
        None,
        items=[apply_item.model_dump()],
        input_format="json",
        dry_run=True,
        skip_duplicates=False,
        use_llm_parser=False,
    )
    assert dry2.preview_items[0]["is_code_answer"] is False
    assert "```" not in (dry2.preview_items[0]["correct_answer"] or "")

    # (c) 互补合并同步 is_code_answer
    target = {"question_type": "coding", "question": "编写 JSP", "correct_answer": None}
    dup = {"question_type": "coding", "question": "编写 JSP", "correct_answer": jsp_prose, "is_code_answer": False}
    _merge_complementary_problem_fields(target, dup)
    assert target["correct_answer"] == jsp_prose
    assert target["is_code_answer"] is False

    # (d) qa_matcher 外部答案填入/覆盖后重置 is_code_answer，避免误压制外部纯代码答案
    probs = [
        {
            "question_no": "1",
            "chapter_hint": "第一章 基础",
            "question_type": "coding",
            "question": "编写输出代码",
            "correct_answer": None,
            "is_code_answer": False,
        }
    ]
    ans_entries = [
        AnswerEntry(
            chapter_hint="第一章 基础",
            chapter_key="基础",
            question_no="1",
            answer="public class Main { public static void main(String[] args) { System.out.println(1); } }",
            section_type="coding",
        )
    ]
    matched, _, _ = match_questions_with_answers(probs, ans_entries, prefer_external_answers=True)
    assert "is_code_answer" not in matched[0]
    dry3 = await import_practice_problems(
        None,
        items=[matched[0]],
        input_format="json",
        dry_run=True,
        skip_duplicates=False,
        use_llm_parser=False,
    )
    assert (dry3.preview_items[0]["correct_answer"] or "").startswith("```java\n")


# ── 8. chapter_similarity 短子串跨章误匹配全矩阵验证 ───────────────────────────


def test_chapter_similarity_blocks_short_and_low_coverage_substring_mismatches():
    # 同名 2 字章完整保留 1.0
    assert chapter_similarity("第一章 函数", "第一节 函数") == 1.0

    # 2 字高频词跨章子串：必须全部 < 0.65（彻底阻断 fuzzy_chapter_type_no 跨章错配）
    assert chapter_similarity("第一节 函数", "第二节 复合函数") < 0.65
    assert chapter_similarity("第一节 函数", "第三节 隐函数及由参数方程所确定的函数的导数") < 0.30
    assert chapter_similarity("第一节 函数", "第二节 一元函数的求导法则") < 0.30
    assert chapter_similarity("第一节 函数", "第二节 导数在研究函数中的应用") < 0.30

    # 英文 4 字母短词与中文 4 字词低覆盖率跨章：必须阻断
    assert chapter_similarity("Chapter 1 Tree", "Chapter 7 Spanning Tree and Shortest Path") < 0.30
    assert chapter_similarity("第一节 不定积分", "第三节 利用不定积分计算定积分与变限积分的应用") < 0.40

    # 合法高覆盖率子串（>= 3 字且 >= 45%）：必须保留高分
    assert chapter_similarity("第二节 定积分", "第三节 定积分的应用") >= 0.80
    assert chapter_similarity("第三章 网络层", "第三章 网络层协议") >= 0.80
    assert chapter_similarity("第一节 极限与连续", "第一章 函数极限与连续") >= 0.85


# ── 9. 分片内 rules 复用、单题局部覆写 / null 清空与展开后单题自愈 ─────────────


@pytest.mark.asyncio
async def test_chunk_local_rules_reuse_override_null_clear_and_expanded_heal():
    src = (
        "### 单选 1\n"
        "- 题干：HTTP 默认端口是（ ）。\n"
        "  - A. 21\n"
        "  - B. 80\n"
        "- 答案：B\n"
        "- 解析：HTTP 默认使用 80 端口。\n\n"
        "### 单选 2\n"
        "- 题干：HTTPS 默认端口是（ ）。\n"
        "  - A. 80\n"
        "  - B. 443\n"
        "- 答案：B\n"
        "- 详解：HTTPS 默认使用 443 端口。\n\n"
        "### 单选 3\n"
        "- 题干：FTP 控制端口是（ ）。\n"
        "  - A. 21\n"
        "  - B. 22\n"
        "- 答案：A\n\n"
        "### 判断 4\n"
        "- 题干：UDP 是无连接协议。\n"
        "- 答案：正确\n"
    )

    def _handler(_sys: str, user_msg: str, n: int) -> str:
        if n == 1:
            # 故意在 JSON 外包裹简短前缀并测试 rules 内非法元字段 t 被自动清洗
            payload = {
                "rules": {
                    "r1": {
                        "t": "coding",  # 非法元字段应被 _sanitize_chunk_rules 剥离，不得污染单题 t
                        "q_re": r"^- 题干：(.+)$",
                        "o_re": r"^\s*-\s*([A-Z])\.\s*(.+)$",
                        "a_re": r"^- 答案：(.+)$",
                        "e_re": r"^- 解析：(.+)$",
                    }
                },
                "items": [
                    # 题 1：完全复用 r1
                    {"no": "1", "t": "mc", "lines": [1, 6], "r": "r1"},
                    # 题 2：复用 r1 但故意不覆写 e_re，触发展开后的单题 field_heal（验证自愈收到展开的 q_re/e_re 而非 r）
                    {"no": "2", "t": "mc", "lines": [7, 12], "r": "r1"},
                    # 题 3：复用 r1 并显式 e_re=null 清空继承的解析正则 -> 绝不触发误自愈
                    {"no": "3", "t": "mc", "lines": [13, 17], "r": "r1", "e_re": None},
                    # 题 4：特例题不引用 r，独立书写局部正则
                    {"no": "4", "t": "tf", "lines": [18, 20], "q_re": r"^- 题干：(.+)$", "a_val": "True"},
                ],
            }
            return "Here is the extracted JSON:\n" + json.dumps(payload, ensure_ascii=False)

        # 仅题 2 应进入单题自愈，且 prev_spec 必须已展开 q_re/o_re/a_re/e_re（不含未展开的 "r"）
        assert "HTTPS 默认端口" in user_msg
        assert '"q_re"' in user_msg and '"r"' not in user_msg
        return json.dumps({"e_re": r"^- 详解：(.+)$"}, ensure_ascii=False)

    llm = _ScriptedLLM(_handler)
    items = await parse_text_with_item_regex(src, client=llm, raise_on_llm_unavailable=True)
    assert len(llm.calls) == 2  # 1 主调用 + 1 单题自愈（题 3 因 e_re=None 零误触发）
    assert len(items) == 4

    assert items[0]["question_type"] == "mc"
    assert items[0]["question"] == "HTTP 默认端口是（ ）。"
    assert items[0]["options"] == {"A": "21", "B": "80"}
    assert items[0]["correct_answer"] == "B"
    assert items[0]["explanation"] == "HTTP 默认使用 80 端口。"

    assert items[1]["question"] == "HTTPS 默认端口是（ ）。"
    assert items[1]["options"] == {"A": "80", "B": "443"}
    assert items[1]["explanation"] == "HTTPS 默认使用 443 端口。"

    assert items[2]["question"] == "FTP 控制端口是（ ）。"
    assert items[2]["correct_answer"] == "A"
    assert items[2]["explanation"] is None

    assert items[3]["question_type"] == "tf"
    assert items[3]["question"] == "UDP 是无连接协议。"
    assert items[3]["correct_answer"] == "True"


@pytest.mark.asyncio
async def test_chunk_local_rules_empty_object_payload_returns_empty_list():
    src = "目录\n第一章 绪论\n第二章 物理层\n"
    llm = _ScriptedLLM(lambda *_a: '{"rules": {}, "items": []}')
    items = await parse_text_with_item_regex(src, client=llm, raise_on_llm_unavailable=True)
    assert items == []
    assert len(llm.calls) == 1
