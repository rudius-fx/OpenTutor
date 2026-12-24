"""v0.49.0（阶段 A）导入链路省 Token 与无损缓存重构单元测试。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
import uuid

import pytest

from services.llm.providers.anthropic_client import AnthropicClient
from services.llm.providers.openai_client import OpenAIClient
from services.llm.usage import estimate_cost
from services.practice import importer
from services.practice.explanation_service import SolutionTarget, batch_complete_solutions
from services.practice.json_spec_parser import (
    apply_json_spec,
    build_full_json_schema_summary,
    parse_json_with_schema_spec,
)
from services.practice.line_pointer_parser import (
    assemble_pointer_items,
    atomic_presplit_and_number,
    chunk_numbered_lines,
    merge_overlapping_chunk_items,
    parse_text_with_line_pointers,
)


class _FakeChatClient:
    provider_name = "openai"

    def __init__(self, responses: list[str] | None = None, handler=None):
        self.responses = list(responses or [])
        self.handler = handler
        self.calls: list[tuple[str, str]] = []

    async def chat(self, system_prompt: str, user_message: str, **kwargs):
        self.calls.append((system_prompt, user_message))
        if self.handler is not None:
            return self.handler(system_prompt, user_message), {"input_tokens": 100, "output_tokens": 20}
        if not self.responses:
            raise RuntimeError("No more fake responses")
        return self.responses.pop(0), {"input_tokens": 100, "output_tokens": 20}

    async def extract(self, system_prompt: str, user_message: str):
        return await self.chat(system_prompt, user_message)


# ── 1. Layer 1: Full Schema Union Spec ──


def test_layer1_full_schema_catches_rare_fields_and_ignores_my_answer():
    records = [
        {
            "number": i,
            "type": "单选",
            "stem": f"第 {i} 题题干",
            "options": [{"letter": "A", "text": "甲"}, {"letter": "B", "text": "乙"}],
            "my_answer": "A",
            "meta": {"chapter": "第1章"} if i == 1 else None,
        }
        for i in range(1, 21)
    ]
    # 稀有字段仅出现在最后 1 条（5% 覆盖率，前 5 条抽样必漏）
    records[-1]["answer"] = "B"
    records[-1]["analysis"] = "核心解析内容"

    summary = build_full_json_schema_summary(records)
    fields_by_name = {f["field"]: f for f in summary["fields"]}
    assert fields_by_name["answer"]["coverage"] == "1/20"
    assert fields_by_name["analysis"]["coverage"] == "1/20"
    assert fields_by_name["meta.chapter"]["coverage"] == "1/20"

    spec = {
        "question": "stem",
        "question_no": "number",
        "question_type": {"field": "type", "map": {"单选": "mc"}, "default": "mc"},
        "options": {"field": "options", "mode": "array_of_objects", "key_field": "letter", "value_field": "text"},
        "correct_answer": "answer",
        "explanation": "analysis",
        "explanation_extra_fields": [{"field": "my_answer", "label": "我的答案"}],
        "chapter": "meta.chapter",
    }
    parsed, failed = apply_json_spec(records, spec)
    assert failed == 0
    assert len(parsed) == 20
    # my_answer 必须被防御性过滤，不得混入 explanation
    assert parsed[0]["explanation"] is None
    assert parsed[0]["chapter_hint"] == "第1章"
    # meta=None 时安全返回 None 不抛 AttributeError
    assert parsed[1].get("chapter_hint") is None
    assert parsed[-1]["correct_answer"] == "B"
    assert parsed[-1]["explanation"] == "核心解析内容"


@pytest.mark.asyncio
async def test_layer1_spec_retry_and_no_silent_fallback(monkeypatch):
    monkeypatch.setattr("services.practice.json_spec_parser._JSON_SPEC_RETRY_BASE_SECONDS", 0.0)
    raw = json.dumps([{"stem": f"Q{i}", "ans": "A"} for i in range(6)], ensure_ascii=False)

    # 第 1 次返回错误字段名 -> 自动带错误反馈重试 -> 第 2 次成功
    bad_spec = json.dumps({"question": "wrong_field"})
    good_spec = json.dumps({"question": "stem", "correct_answer": "ans"})
    client = _FakeChatClient([bad_spec, good_spec])
    progress_events: list[tuple[int, int, int, int]] = []

    async def _on_prog(done, total, ext, fail):
        progress_events.append((done, total, ext, fail))

    items = await parse_json_with_schema_spec(
        raw,
        client=client,
        on_progress=_on_prog,
        raise_on_llm_unavailable=True,
    )
    assert items is not None and len(items) == 6
    assert len(client.calls) == 2
    assert "wrong_field" in client.calls[1][1]
    assert progress_events == [(0, 1, 0, 0), (1, 1, 6, 0)]

    # 3 次全失败且 raise_on_llm_unavailable=True -> 必须抛 LLMUnavailableError，禁止静默降级
    always_bad = _FakeChatClient([bad_spec, bad_spec, bad_spec])
    with pytest.raises(importer.LLMUnavailableError):
        await parse_json_with_schema_spec(raw, client=always_bad, raise_on_llm_unavailable=True)


# ── 2. Layer 3: Atomic Pre-Split, Overlap Dedupe, Anti-Spoiler & Empty-Chunk Protection ──


def test_layer3_atomic_presplit_skips_code_blocks_and_splits_inline_options():
    src = (
        "1. 下列说法正确的是：\n"
        "A. 选项甲　B. 选项乙   C. 选项丙\tD. 选项丁\n"
        "```python\n"
        "A. x = 1   B. y = 2\n"
        "```\n"
    )
    lines, lines_by_no = atomic_presplit_and_number(src)
    assert lines[0] == "1. 下列说法正确的是："
    assert lines[1] == "A. 选项甲"
    assert lines[2] == "B. 选项乙"
    assert lines[3] == "C. 选项丙"
    assert lines[4] == "D. 选项丁"
    # 代码块内部原样保留，绝不拆行
    assert lines[6] == "A. x = 1   B. y = 2"
    assert lines_by_no[7] == "A. x = 1   B. y = 2"


def test_layer3_sliding_overlap_tiny_max_chars_no_infinite_loop():
    lines = [f"{i}. 这是测试题目内容第 {i} 行内容较长" for i in range(1, 30)]
    chunks = chunk_numbered_lines(lines, max_chars=120, overlap_lines=18)
    assert len(chunks) >= 3
    for i in range(1, len(chunks)):
        assert chunks[i].start_line > chunks[i - 1].start_line


def test_layer3_anti_spoiler_cleaning_inline_slice_validation_and_overlap_dedupe():
    lines = [
        "**题干：** 下列属于按信道带宽分类的是(D)",
        "- A. 星型网",
        "- **D. 宽带网和窄带网**",
        "**解析：** 按带宽可分为宽带网和窄带网。",
        "题目：TCP 与 UDP 区别  A. 有连接  B. 无连接",
    ]
    lines_by_no = {i: line for i, line in enumerate(lines, start=1)}

    # 1) 防泄题清洗 + 行内括号答案脱敏 + 题号透传 + 行首纯题号剥离
    lines_with_qno = list(lines) + ["13. 下面关于 ICMP 协议的描述中，正确的是（　）。"]
    lines_by_no_ext = {i: line for i, line in enumerate(lines_with_qno, start=1)}
    raw_ptrs = [
        {
            "no": "25",
            "t": "mc",
            "q": 1,
            "o": {"A": 2, "D": 3},
            "a": "D",
            "e": 4,
            "strip_ans_in_q": True,
        },
        {
            "no": "13",
            "t": "mc",
            "q": 6,
            "a": "D",
        },
    ]
    items, inv, total = assemble_pointer_items(raw_ptrs, lines_by_no_ext)
    assert inv == 0 and total == 2
    assert items[0]["question_no"] == "25"
    assert items[0]["question"] == "下列属于按信道带宽分类的是(  )"
    assert items[0]["options"] == {"A": "星型网", "D": "宽带网和窄带网"}
    assert items[0]["explanation"] == "按带宽可分为宽带网和窄带网。"
    assert items[1]["question_no"] == "13"
    assert items[1]["question"] == "下面关于 ICMP 协议的描述中，正确的是（　）。"
    assert "(空)" in importer._LLM_DEDUPE_PROMPT
    assert "(空)" in importer._LLM_DEDUPE_BATCH_PROMPT

    # 1b) 解答题多小问同行自动换行 + 清理 题目（1）： 前缀 + Prompt 要求完整参考解答
    subq_lines = {
        1: "题目（1）：某链路总长 2100B。问：（1）窗口多大？（2）缓冲器作用？（3）确认号多少？",
    }
    subq_items, subq_inv, _ = assemble_pointer_items(
        [{"no": "4.2", "t": "short_answer", "q": 1, "a": "完整推导"}],
        subq_lines,
    )
    assert subq_inv == 0
    assert subq_items[0]["question"] == "某链路总长 2100B。问：\n（1）窗口多大？\n（2）缓冲器作用？\n（3）确认号多少？"
    from services.practice.line_pointer_parser import _LLM_LINE_POINTER_PROMPT

    assert "COMPLETE reference solution span" in _LLM_LINE_POINTER_PROMPT

    # 2) 行内切片失配严格判无效，不静默返回整行
    bad_slice = [{"no": "2", "t": "mc", "q": {"line": 5, "after": "不存在的前缀"}}]
    items2, inv2, _ = assemble_pointer_items(bad_slice, lines_by_no)
    assert items2 == [] and inv2 == 1

    # 3) 滑动重叠区去重：保留字段更完整的条目
    c1 = chunk_numbered_lines(lines, max_chars=500)[0]
    c1.start_line, c1.end_line = 1, 4
    c2 = chunk_numbered_lines(lines, max_chars=500)[0]
    c2.start_line, c2.end_line = 1, 5
    truncated_q = {
        "question_no": "25",
        "question_type": "mc",
        "question": "下列属于按信道带宽分类的是(  )",
        "options": {"A": "星型网"},
        "correct_answer": None,
        "explanation": None,
        "_q_start_line": 1,
        "_q_end_line": 1,
        "_is_inline_slice": False,
    }
    complete_q = dict(items[0])
    merged = merge_overlapping_chunk_items([(c1, [truncated_q]), (c2, [complete_q])])
    assert len(merged) == 1
    assert merged[0]["correct_answer"] == "D"
    assert "_q_start_line" not in merged[0]


@pytest.mark.asyncio
async def test_layer3_valid_empty_chunk_does_not_abort(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    # 纯目录/说明分片返回合法 []，即使 raise_on_llm_unavailable=True 也绝不抛错中断
    toc_text = "目录\n第一章 绪论\n第二章 物理层\n第三章 数据链路层\n"
    client = _FakeChatClient(["[]"])
    items = await parse_text_with_line_pointers(
        toc_text,
        client=client,
        raise_on_llm_unavailable=True,
    )
    assert items == []
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_layer3_gap_detection_recovers_skipped_question(monkeypatch):
    monkeypatch.setattr(importer, "LLM_CHUNK_RETRY_BASE_SECONDS", 0.0)
    src = "\n".join(
        [
            "1. 第一题题干",
            "A. 甲",
            "B. 乙",
            "解析：第一题解析",
            "2. 被模型意外跳过的第二题",
            "A. 丙",
            "B. 丁",
            "解析：第二题解析",
            "3. 第三题题干",
            "A. 戊",
            "B. 己",
            "解析：第三题解析",
        ]
    )
    # 第 1 次整片漏掉了第 2 题（L5..L8）；第 2 次局部空洞补抽将其补回
    pass1 = json.dumps(
        [
            {"no": "1", "t": "mc", "q": 1, "o": {"A": 2, "B": 3}, "a": "A", "e": 4},
            {"no": "3", "t": "mc", "q": 9, "o": {"A": 10, "B": 11}, "a": "B", "e": 12},
        ]
    )
    pass2_gap = json.dumps(
        [{"no": "2", "t": "mc", "q": 5, "o": {"A": 6, "B": 7}, "a": "A", "e": 8}]
    )
    client = _FakeChatClient([pass1, pass2_gap])
    items = await parse_text_with_line_pointers(src, client=client, raise_on_llm_unavailable=True)
    assert [it["question_no"] for it in items] == ["1", "2", "3"]
    assert len(client.calls) == 2
    assert "skipped in the previous pass" in client.calls[1][1]


# ── 3. Batch Complete Solutions Prefix Cache & Piggybacked Difficulty ──


@pytest.mark.asyncio
async def test_batch_complete_solutions_prefix_cache_and_difficulty(monkeypatch):
    captured: list[tuple[str, str]] = []

    def _handler(sys_p: str, usr_p: str) -> str:
        captured.append((sys_p, usr_p))
        data = json.loads(usr_p)
        assert "course_context" not in data  # 已移入 system_prompt
        assert "计网大纲" in sys_p
        return json.dumps(
            [
                {
                    "id": data["problems"][0]["id"],
                    "correct_answer": "B",
                    "explanation": "传输层提供端到端服务。",
                    "difficulty_layer": 1,
                }
            ],
            ensure_ascii=False,
        )

    fake = _FakeChatClient(handler=_handler)
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda *a, **kw: fake)

    outcome = await batch_complete_solutions(
        [
            SolutionTarget(
                item_id="0",
                question_type="mc",
                question="哪一层提供端到端服务？",
                options={"A": "网络层", "B": "传输层"},
                need_answer=True,
                need_explanation=True,
                need_difficulty=True,
            )
        ],
        course_context="计网大纲：物理层 | 链路层 | 网络层 | 传输层",
    )
    assert len(captured) == 1
    patch = outcome.patches["0"]
    assert patch.correct_answer == "B"
    assert patch.difficulty_layer == 1


# ── 4. Step 2 Micro-Batch Dedupe (>=3 cases) & Deadlock-Free Fallback ──


@pytest.mark.asyncio
async def test_step2_micro_batch_dedupe_and_fallback_with_sem_1():
    # concurrency=1 下验证微批 JSON 异常时先释放信号量再逐题回退（绝不死锁）
    call_count = 0

    def _handler(sys_p: str, usr_p: str) -> str:
        nonlocal call_count
        call_count += 1
        if "批量去重" in sys_p:
            return "NOT_VALID_JSON"
        return json.dumps({"duplicate": False, "match_index": None})

    fake = _FakeChatClient(handler=_handler)
    sem = asyncio.Semaphore(1)
    near = {0: [(0, 0.7)], 1: [(0, 0.7)], 2: [(0, 0.7)]}
    view = {"question_type": "mc", "question": "测试题", "options": {"A": "1"}, "correct_answer": "A"}
    picked, ok = await importer._run_step2_gray_dedupe(
        near_by_sidx=near,
        get_target_view=lambda i: view,
        get_candidate_views=lambda nl: [view],
        use_default_adjudicator=True,
        dedupe_sem=sem,
        fast_client=fake,
    )
    assert ok is True
    assert picked == {0: None, 1: None, 2: None}
    # 1 次微批失败 + 3 次单题回退 = 4 次调用
    assert call_count == 4


# ── 5. Prompt Caching Usage Extraction, Anthropic Cache Control & Discounted Cost ──


def test_usage_extraction_and_anthropic_cache_control():
    # OpenAI 无缓存时严禁附加零值键（兼容 test_llm_sdk_compatibility.py）
    no_cache_u = OpenAIClient._extract_openai_usage(SimpleNamespace(prompt_tokens=10, completion_tokens=5))
    assert no_cache_u == {"input_tokens": 10, "output_tokens": 5}

    # OpenAI/DeepSeek 命中缓存时附加 cached_tokens
    hit_u = OpenAIClient._extract_openai_usage(
        SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=100,
            prompt_tokens_details=SimpleNamespace(cached_tokens=800, cache_write_tokens=0),
        )
    )
    assert hit_u == {"input_tokens": 1000, "output_tokens": 100, "cached_tokens": 800}

    # Anthropic 统一折算总 input_tokens = uncached + cache_read + cache_creation
    anth_u = AnthropicClient._extract_anthropic_usage(
        SimpleNamespace(
            input_tokens=200,
            output_tokens=50,
            cache_read_input_tokens=800,
            cache_creation_input_tokens=100,
        )
    )
    assert anth_u == {
        "input_tokens": 1100,
        "output_tokens": 50,
        "cached_tokens": 800,
        "cache_creation_tokens": 100,
    }

    # Anthropic system_prompt 长度阈值与类型防护
    assert AnthropicClient._build_system_param("short") == "short"
    long_p = "x" * 2000
    blocks = AnthropicClient._build_system_param(long_p)
    assert isinstance(blocks, list) and blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert AnthropicClient._build_system_param(blocks) == blocks  # 已是 list 不二次包装

    # estimate_cost 折扣与边界钳位
    full_cost = estimate_cost("deepseek-chat", 1_000_000, 0)
    cached_cost = estimate_cost("deepseek-chat", 1_000_000, 0, cached_tokens=900_000)
    assert cached_cost < full_cost * 0.25
    # 异常超额 cached_tokens 钳位，绝不出现负数
    assert estimate_cost("claude-sonnet-4", 100, 0, cached_tokens=9999) >= 0.0
