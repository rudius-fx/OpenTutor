"""v0.49.1（阶段 B）对话链路止血与 Prompt Caching 底座重构单元测试。"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

from services.agent.agents.tutor import TutorAgent
from services.agent.context_trimming import _apply_context_guard, _trim_context
from services.agent.reflection import reflect_and_improve
from services.agent.state import AgentContext, IntentType, SceneName
from services.agent.turn_pipeline import should_run_reflection
from services.agent.verifier import _acceptance_signals, _find_issue


def _make_ctx(**kwargs) -> AgentContext:
    defaults = dict(
        user_id=uuid.uuid4(),
        course_id=uuid.uuid4(),
        user_message="请解释一下 TCP 拥塞控制的慢启动过程",
        intent=IntentType.LEARN,
        scene=SceneName.STUDY_SESSION,
    )
    defaults.update(kwargs)
    return AgentContext(**defaults)


# ── 1. System Prompt 三层前缀重排（修复 Prompt Caching 击穿）──


def test_tutor_system_prompt_three_layer_prefix_and_no_user_goal_or_dup_cross_course():
    agent = TutorAgent()
    ctx = _make_ctx(
        user_message="UNIQUE_DYNAMIC_USER_GOAL_MARKER",
        content_docs=[{"title": "第5章 传输层", "source_file": "ch5.pdf", "content": "RAG_CONTENT_MARKER"}],
        metadata={
            "fatigue_score": 0.2,
            "cross_course_patterns": [
                {
                    "topic": "滑动窗口",
                    "courses": [{"course_name": "计网", "mastery": "80%"}],
                }
            ],
        },
    )
    prompt = agent.build_system_prompt(ctx)

    # 头部不再出现击穿前缀缓存的 ## User Goal
    assert "## User Goal" not in prompt
    assert "UNIQUE_DYNAMIC_USER_GOAL_MARKER" not in prompt

    # Layer 1 静态规则必须严格位于 Layer 3 动态 RAG 之前
    idx_socratic = prompt.index("Socratic Teaching Rules")
    idx_rag = prompt.index("RAG_CONTENT_MARKER")
    assert idx_socratic < idx_rag

    # Cross-Course Connections 仅出现 1 次且保留 mastery 信息
    assert prompt.count("Cross-Course Connections") == 1
    assert "80%" in prompt


# ── 2. Reflection 触发收敛与评分降档 ──


def test_should_run_reflection_convergence_and_enum_scene_handling():
    long_resp = "这是一段超过一百字的详细教学回复内容。" * 8  # > 100 chars
    very_long_resp = "这是一段超过四百字的考前冲刺长推导回答。" * 25  # > 400 chars

    # 普通 LEARN 问答不再触发 Reflection
    ctx_normal = _make_ctx(response=long_resp)
    assert should_run_reflection(ctx_normal) is False

    # verifier 修复后触发（正确读取 ctx.metadata["verifier"]["status"]）
    ctx_repaired = _make_ctx(response=long_resp, metadata={"verifier": {"status": "repaired"}})
    assert should_run_reflection(ctx_repaired) is True

    # verifier 失败时不触发
    ctx_failed = _make_ctx(response=long_resp, metadata={"verifier": {"status": "failed"}})
    assert should_run_reflection(ctx_failed) is False

    # 显式请求 force_reflection 时触发
    ctx_forced = _make_ctx(response=long_resp, metadata={"force_reflection": True})
    assert should_run_reflection(ctx_forced) is True

    # SceneName.EXAM_PREP 枚举成员 + 长回复（验证避免 Python str(Enum) 陷阱）
    ctx_exam = _make_ctx(response=very_long_resp, scene=SceneName.EXAM_PREP)
    assert should_run_reflection(ctx_exam) is True

    # internal_step=True 一律跳过
    ctx_internal = _make_ctx(
        response=very_long_resp,
        scene=SceneName.EXAM_PREP,
        metadata={"internal_step": True, "force_reflection": True},
    )
    assert should_run_reflection(ctx_internal) is False


@pytest.mark.asyncio
async def test_reflection_uses_fast_tier_for_critique_and_primary_for_rewrite(monkeypatch):
    tiers_called: list[str | None] = []

    class _TierClient:
        def __init__(self, tier: str | None):
            self.tier = tier

        async def extract(self, sys_p: str, usr_p: str):
            return '{"score": 5, "issues": ["too brief"], "suggestion": "expand"}', {}

        async def chat(self, sys_p: str, usr_p: str):
            return "这是一段经过主模型高质量重写后的完整教学解答内容。", {}

    def _fake_get_client(tier: str | None = None):
        tiers_called.append(tier)
        return _TierClient(tier)

    monkeypatch.setattr("services.agent.reflection.get_llm_client", _fake_get_client)
    ctx = _make_ctx(response="这是一段需要被反思改写的原始回答内容文本。")
    out = await reflect_and_improve(ctx)
    assert tiers_called == ["fast", None]
    assert out.metadata["reflection"]["improved"] is True


# ── 3. 停用未消费 conversation_history 的 LLM 摘要死代码 ──


@pytest.mark.asyncio
async def test_context_trimming_skips_llm_summary_for_learn_but_keeps_for_onboarding(monkeypatch):
    summarize_mock = AsyncMock(return_value="summary")
    flush_mock = AsyncMock(return_value=None)
    monkeypatch.setattr("services.agent.context_sources._summarize_history", summarize_mock)
    monkeypatch.setattr("services.agent.context_sources._flush_memories_before_trim", flush_mock)

    huge_history = [{"role": "user", "content": "x" * 2000} for _ in range(10)]

    # LEARN 意图：下游不消费 conversation_history -> 0 次 LLM 摘要/flush，仅本地截断
    ctx_learn = _make_ctx(intent=IntentType.LEARN, conversation_history=list(huge_history))
    await _trim_context(ctx_learn, db=None)  # type: ignore[arg-type]
    assert summarize_mock.await_count == 0
    assert flush_mock.await_count == 0
    assert len(ctx_learn.conversation_history) == 6

    # _apply_context_guard 对 LEARN 同样不调用 compact_session
    compact_mock = AsyncMock(return_value=([], []))
    monkeypatch.setattr("services.agent.compaction.compact_session", compact_mock)
    monkeypatch.setattr("services.agent.compaction.get_context_window", lambda _m: 4000)
    ctx_guard = _make_ctx(
        intent=IntentType.LEARN,
        conversation_history=[{"role": "user", "content": "word " * 700} for _ in range(5)],
    )
    await _apply_context_guard(ctx_guard)
    assert compact_mock.await_count == 0

    # ONBOARDING 意图：实际消费 conversation_history -> 仍正常调用 LLM 摘要
    ctx_onboard = _make_ctx(intent=IntentType.ONBOARDING, conversation_history=list(huge_history))
    await _trim_context(ctx_onboard, db=None)  # type: ignore[arg-type]
    assert summarize_mock.await_count == 1
    assert flush_mock.await_count == 1


# ── 4. Verifier 中文误报修复 ──


def test_verifier_chinese_disclaimer_plan_and_evidence_no_false_positives():
    # 1) 无课程资料但有中文免责声明 -> 不误报 unsupported_claim_without_materials
    ctx_no_mat = _make_ctx(
        user_message="请讲一下 QUIC 协议的原理",
        response="课程资料中未提及 QUIC 协议，以下基于通用知识为你讲解：QUIC 基于 UDP 实现可靠传输，减少握手延迟并消除队头阻塞。",
        content_docs=[],
    )
    sig1 = _acceptance_signals(ctx_no_mat)
    assert _find_issue(ctx_no_mat, sig1) is None

    # 2) 中文学习计划含“今天/本周”与列表项 -> 不误报 plan_missing_time_structure
    ctx_plan = _make_ctx(
        intent=IntentType.PLAN,
        user_message="帮我制定本周计网复习计划",
        response="本周复习安排如下：\n1. 今天完成数据链路层错题回顾\n2. 明天整理网络层子网划分计算题",
        tool_calls=[{"tool": "create_study_plan"}],
    )
    sig2 = _acceptance_signals(ctx_plan)
    assert _find_issue(ctx_plan, sig2) is None

    # 3) 英文资料 + 中文回答（>=80 字）-> 不因英文词法误报 answer_lacks_evidence_coverage
    ctx_en_doc_zh_resp = _make_ctx(
        user_message="请用中文总结这页讲义里的 TCP 拥塞控制核心机制",
        content_docs=[{"title": "Congestion Control", "content": "Additive increase multiplicative decrease slow start threshold cwnd ssthresh"}],
        response="这段讲义介绍了传输层拥塞控制的四个经典阶段：慢启动、拥塞避免、快重传与快恢复。发送方维护拥塞窗口并在发生超时或重复确认时动态调整发送速率，从而兼顾吞吐量与网络稳定性。",
    )
    sig3 = _acceptance_signals(ctx_en_doc_zh_resp)
    assert _find_issue(ctx_en_doc_zh_resp, sig3) is None


# ── 5. ReAct 22 工具全覆盖按需裁剪 ──


def test_tutor_select_react_tools_full_coverage_and_pruning():
    agent = TutorAgent()
    all_grouped = (
        set(agent._CORE_TOOLS)
        | set(agent._CODE_TOOLS)
        | set(agent._QUIZ_DIAG_TOOLS)
        | set(agent._FLASHCARD_PLAN_TOOLS)
        | set(agent._NOTES_WORKSPACE_TOOLS)
    )
    # 22 个注册工具 100% 精确覆盖，零遗漏、零虚构
    assert all_grouped == set(agent.react_tools)
    assert len(agent.react_tools) == 22

    # 常规问答仅注入 8 个核心工具
    ctx_plain = _make_ctx(user_message="什么是三次握手？", scene=SceneName.STUDY_SESSION)
    plain_tools = agent.select_react_tools(ctx_plain)
    assert set(plain_tools) == set(agent._CORE_TOOLS)
    assert len(plain_tools) == 8

    # 命中代码关键词 -> 放行 run_code
    ctx_code = _make_ctx(user_message="帮我运行这段 python 代码看看结果")
    assert "run_code" in agent.select_react_tools(ctx_code)

    # 命中 SceneName.EXAM_PREP 枚举 -> 放行刷题诊断与闪卡计划组
    ctx_exam = _make_ctx(user_message="开始考前冲刺", scene=SceneName.EXAM_PREP)
    exam_tools = set(agent.select_react_tools(ctx_exam))
    assert "generate_quiz" in exam_tools
    assert "generate_flashcards" in exam_tools

    # 命中 SceneName.NOTE_ORGANIZE 枚举 -> 放行笔记与工作区组
    ctx_note = _make_ctx(user_message="整理这一章", scene=SceneName.NOTE_ORGANIZE)
    note_tools = set(agent.select_react_tools(ctx_note))
    assert {"generate_notes", "write_file", "list_files", "update_workspace"}.issubset(note_tools)


# ── 6. internal_step=True 跳过伴随调用但保留 turn_envelope ──


@pytest.mark.asyncio
async def test_run_agent_turn_internal_step_skips_enrichment_socratic_and_reflection(monkeypatch):
    from services.agent import orchestrator

    enrichment_mock = AsyncMock()
    reflection_mock = AsyncMock()
    socratic_load_mock = AsyncMock()
    socratic_save_mock = AsyncMock()

    monkeypatch.setattr(orchestrator, "_apply_turn_enrichment", enrichment_mock)
    monkeypatch.setattr(orchestrator, "classify_intent", AsyncMock(side_effect=lambda c: c))
    monkeypatch.setattr(orchestrator, "load_context", AsyncMock(side_effect=lambda c, db, db_factory=None: c))
    monkeypatch.setattr(orchestrator, "apply_verifier", AsyncMock(side_effect=lambda c, a: c))
    monkeypatch.setattr("services.agent.reflection.reflect_and_improve", reflection_mock)

    async def _fake_consume(c, a, db):
        c.response = "这是后台多步计划子步骤生成的完整阶段性成果说明。" * 8
        return c

    monkeypatch.setattr(orchestrator, "consume_agent_stream", _fake_consume)
    monkeypatch.setattr(TutorAgent, "_load_socratic", socratic_load_mock)
    monkeypatch.setattr(TutorAgent, "_save_socratic", socratic_save_mock)

    ctx = await orchestrator.run_agent_turn(
        user_id=uuid.uuid4(),
        course_id=uuid.uuid4(),
        message="执行第 1 步复习整理",
        db=None,  # type: ignore[arg-type]
        db_factory=None,
        internal_step=True,
    )
    assert ctx.metadata.get("internal_step") is True
    assert isinstance(ctx.metadata.get("turn_envelope"), dict)
    assert enrichment_mock.await_count == 0
    assert reflection_mock.await_count == 0
    assert socratic_load_mock.await_count == 0
    assert socratic_save_mock.await_count == 0

