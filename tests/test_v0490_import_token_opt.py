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


# ── 2. Dedupe Prompt Contract (preserved after retiring line_pointer_parser) ──


def test_dedupe_prompts_preserve_empty_answer_marker():
    assert "(空)" in importer._LLM_DEDUPE_PROMPT
    assert "(空)" in importer._LLM_DEDUPE_BATCH_PROMPT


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
