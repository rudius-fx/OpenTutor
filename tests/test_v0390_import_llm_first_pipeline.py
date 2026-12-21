"""v0.39.0 导入全链路「LLM-First」改造与解答题完整步骤口径测试。"""

from __future__ import annotations

import datetime
import io
import json
import uuid
from types import SimpleNamespace

import openpyxl
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from libs.exceptions import LLMUnavailableError, ValidationError
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.user import User
from services.chunked_upload import ASSET_TYPE_UPLOADED_SOURCE
from services.import_center import chapter_alignment as ca_mod
from services.import_center import pipeline as pipe_mod
from services.import_center import qa_matcher as qa_mod
from services.practice import importer as imp_mod
from services.practice import input_parsers as ip_mod
from services.sqlite_migrations import upgrade_sqlite


class _FakeLLMClient:
    """可编程模拟 LLM 客户端（非 Mock 类名，模拟真实 Provider 行为）。"""

    provider_name = "openai"
    model = "gpt-4o-mini"

    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    async def chat(self, system_prompt: str, user_message: str, **kwargs):
        self.calls.append((system_prompt, user_message))
        result = self._handler(system_prompt, user_message, len(self.calls))
        if isinstance(result, Exception):
            raise result
        return result, None

    async def extract(self, system_prompt: str, user_message: str, **kwargs):
        return await self.chat(system_prompt, user_message, **kwargs)


def _build_xlsx_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _fake_tree_node(
    title: str,
    *,
    level: int = 0,
    parent_id: uuid.UUID | None = None,
    order_index: int = 0,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        title=title,
        level=level,
        parent_id=parent_id,
        order_index=order_index,
        content=None,
        retired_at=None,
        content_category=None,
        created_at=None,
    )


# ── 2.1 解答题完整步骤 Prompt 与 5000 字符截断 ─────────────────────────────


def test_prompts_require_complete_solution_steps_for_short_answer():
    assert "COMPLETE reference solution" in imp_mod._LLM_SPLIT_PROMPT
    assert "公式" in imp_mod._LLM_SPLIT_PROMPT
    assert "COMPLETE reference solution" in ip_mod._VLM_EXTRACT_PROMPT
    assert "COMPLETE reference solution" in ip_mod._VLM_ANSWER_EXTRACT_PROMPT
    assert "COMPLETE reference solution" in qa_mod._ANSWER_EXTRACT_LLM_PROMPT
    assert 'NEVER strip down to just a bare number or "见解析"' in qa_mod._ANSWER_EXTRACT_LLM_PROMPT


@pytest.mark.asyncio
async def test_answer_extract_llm_keeps_5000_chars_and_promotes_explanation(monkeypatch):
    long_steps = "公式：$T = L / R$\n" + ("推导步骤 A -> B；" * 280)
    assert len(long_steps) > 2500

    payload = json.dumps(
        [
            {
                "chapter": "第一章 物理层",
                "sub_group": None,
                "section_type": "short_answer",
                "question_no": "1",
                "answer": long_steps,
                "explanation": "考点：香农公式",
            },
            {
                "chapter": "第一章 物理层",
                "sub_group": None,
                "section_type": "short_answer",
                "question_no": "2",
                "answer": "",
                "explanation": "解：由公式得 $C = B \\log_2(1 + S/N) = 10\\text{Mbps}$。",
            },
        ],
        ensure_ascii=False,
    )
    fake_client = _FakeLLMClient(lambda _s, _u, _n: payload)
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: fake_client)
    monkeypatch.setattr(qa_mod, "get_llm_client", lambda *a, **k: fake_client)

    entries, warns = await qa_mod.extract_answer_entries_with_llm("1. 略\n2. 略")
    assert not warns
    assert len(entries) == 2
    assert len(entries[0].answer) > 2000
    assert len(entries[0].answer) <= 5000
    # answer 为空时自动将 explanation 提升为完整 answer，而不是填 "见解析"
    assert "10\\text{Mbps}" in entries[1].answer
    assert entries[1].answer != "见解析"


# ── 2.2 CSV / XLSX 全入口统一 LLM 分批解析与结构化旁路 ────────────────────────


def test_csv_chunking_strips_bom_repeats_header_and_handles_edge_cases():
    header = "题干列,标准答,难度"
    rows = [f'"第{i}题\n带换行内容","答案{i}","中"' for i in range(1, 15)]
    csv_text = "\ufeff" + header + "\n" + "\n".join(rows)

    chunks = imp_mod._split_csv_for_llm_chunks(csv_text, max_chars=120)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert not chunk.startswith("\ufeff")
        first_line = chunk.splitlines()[0]
        assert first_line == header

    # 仅有表头无数据行时返回单块，不返回空列表
    header_only = imp_mod._split_csv_for_llm_chunks("\ufeffquestion,answer\n", max_chars=120)
    assert len(header_only) == 1
    assert "question,answer" in header_only[0]


@pytest.mark.asyncio
async def test_csv_import_routes_through_llm_and_falls_back_per_chunk(monkeypatch):
    csv_text = (
        "\ufeffquestion,correct_answer\n"
        + "\n".join(f"题目{i}的内容比较长用来触发分块切分测试,答案{i}" for i in range(1, 10))
    )
    monkeypatch.setattr(imp_mod, "LLM_CHUNK_MAX_CHARS", 120)

    def _handler(_sys, user_msg, call_idx):
        # 校验发送给 LLM 的每一块都带表头且不含段落重叠标记
        assert "question,correct_answer" in user_msg
        assert "[PREVIOUS_CHUNK_TAIL_CONTEXT" not in user_msg
        if call_idx == 2:
            # 第二块返回非法 JSON 触发单块原生 _parse_csv_items 回退
            return "not-valid-json"
        lines = [ln for ln in user_msg.splitlines()[1:] if ln.strip()]
        out = []
        for ln in lines:
            q, a = ln.split(",", 1)
            out.append({"question_type": "short_answer", "question": q, "correct_answer": a})
        return json.dumps(out, ensure_ascii=False)

    fake_client = _FakeLLMClient(_handler)
    monkeypatch.setattr(imp_mod, "get_llm_client", lambda *a, **k: fake_client)

    res = await imp_mod.import_practice_problems(
        None,
        course_id=uuid.uuid4(),
        raw_text=csv_text,
        input_format="csv",
        skip_duplicates=False,
        dry_run=True,
        check_coverage=False,
        use_llm_parser=True,
    )
    assert res.detected_format == "csv"
    assert res.parser_used == "llm"
    # 所有 9 道题均通过 LLM 或单块 CSV 回退成功提取
    assert len(res.preview_items) == 9
    assert len(fake_client.calls) >= 2


@pytest.mark.asyncio
async def test_xlsx_nonstandard_columns_use_llm_and_strict_422_without_llm(monkeypatch):
    xlsx_bytes = _build_xlsx_bytes(
        ["题目正文", "标准参考解", "创建日期"],
        [
            ["TCP 三次握手为什么需要第三次？", "防止已失效的连接请求报文段突然传到服务端。", datetime.date(2026, 5, 1)],
            ["UDP 的主要特点是什么？", "无连接、不可靠、面向报文、开销小。", datetime.datetime(2026, 5, 2, 10, 30)],
        ],
    )
    extracted = await imp_mod.extract_upload_payload("net_qa.xlsx", xlsx_bytes)
    assert extracted.format_hint == "xlsx"
    assert extracted.raw_text is not None
    assert "2026-05-01" in extracted.raw_text
    # 非标准列不应生成空 question 的 rule items
    assert extracted.items is None

    # 1) use_llm_parser=True -> 走 LLM 成功解析
    fake_client = _FakeLLMClient(
        lambda _s, _u, _n: json.dumps(
            [
                {
                    "question_type": "short_answer",
                    "question": "TCP 三次握手为什么需要第三次？",
                    "correct_answer": "防止已失效的连接请求报文段突然传到服务端。",
                },
                {
                    "question_type": "short_answer",
                    "question": "UDP 的主要特点是什么？",
                    "correct_answer": "无连接、不可靠、面向报文、开销小。",
                },
            ],
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr(imp_mod, "get_llm_client", lambda *a, **k: fake_client)
    res_llm = await imp_mod.import_practice_problems(
        None,
        course_id=uuid.uuid4(),
        items=extracted.items,
        raw_text=extracted.raw_text,
        input_format="xlsx",
        skip_duplicates=False,
        dry_run=True,
        check_coverage=False,
        use_llm_parser=True,
    )
    assert res_llm.detected_format == "xlsx"
    assert res_llm.parser_used == "llm"
    assert len(res_llm.preview_items) == 2

    # 2) use_llm_parser=False -> 保持 422 ValidationError
    with pytest.raises(ValidationError):
        await imp_mod.import_practice_problems(
            None,
            course_id=uuid.uuid4(),
            items=extracted.items,
            raw_text=extracted.raw_text,
            input_format="xlsx",
            skip_duplicates=False,
            dry_run=True,
            check_coverage=False,
            use_llm_parser=False,
        )

    # 3) 标准列 .xlsx 在 use_llm_parser=False 下保持 parser_used="xlsx" 兼容
    std_bytes = _build_xlsx_bytes(["question", "answer"], [["1+1=?", "2"]])
    std_ext = await imp_mod.extract_upload_payload("std.xlsx", std_bytes)
    assert std_ext.items is not None
    res_std = await imp_mod.import_practice_problems(
        None,
        course_id=uuid.uuid4(),
        items=std_ext.items,
        raw_text=std_ext.raw_text,
        input_format="xlsx",
        skip_duplicates=False,
        dry_run=True,
        check_coverage=False,
        use_llm_parser=False,
    )
    assert res_std.parser_used == "xlsx"
    assert len(res_std.preview_items) == 1


# ── 2.3 mixed LLM 切分与精确行号断点持久化 ──────────────────────────────────


@pytest.mark.asyncio
async def test_split_mixed_text_with_llm_split_and_inline(monkeypatch):
    doc = "\n".join(
        [
            "1. 什么是 OSI 七层模型？",
            "2. 什么是 TCP 滑动窗口？",
            "3. 简述拥塞控制四大算法。",
            "4. 简述 ARP 协议工作原理。",
            "## 期末附页：各题解说",
            "1. 物理层到应用层共七层。",
            "2. 用于流量控制。",
        ]
    )
    # 1) LLM 识别非标准标题行 5
    fake_split = _FakeLLMClient(lambda _s, _u, _n: '{"mode": "split", "split_line": 5}')
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: fake_split)
    prob_part, ans_part, split_line = await pipe_mod._split_mixed_text_with_llm(doc, use_llm_parser=True)
    assert split_line == 5
    assert "4. 简述 ARP" in prob_part
    assert "期末附页" in ans_part
    assert (prob_part, ans_part) == pipe_mod._slice_text_by_split_line(doc, split_line)

    # 2) LLM 识别 inline 模式不误切
    fake_inline = _FakeLLMClient(lambda _s, _u, _n: '{"mode": "inline", "split_line": null}')
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: fake_inline)
    prob_i, ans_i, line_i = await pipe_mod._split_mixed_text_with_llm(doc, use_llm_parser=True)
    assert prob_i == doc
    assert ans_i == ""
    assert line_i is None

    # 3) 规则回退 _split_mixed_text_with_line 跳过前导 \n 并与 _slice_text_by_split_line 完全一致
    rule_doc = "\n".join(
        [
            "1. 题干一？",
            "A. 1  B. 2",
            "2. 题干二？",
            "A. 3  B. 4",
            "参考答案",
            "1. A",
            "2. B",
        ]
    )
    p_r, a_r, line_r = pipe_mod._split_mixed_text_with_line(rule_doc)
    assert line_r == 5
    assert (p_r, a_r) == pipe_mod._slice_text_by_split_line(rule_doc, line_r)


# ── 2.4 长文本切块 5200 + 纯净分块 + 发送期重叠上下文 ─────────────────────────


@pytest.mark.asyncio
async def test_pure_chunks_and_send_time_overlap_only_on_paragraph_fallback(monkeypatch):
    assert imp_mod.LLM_CHUNK_MAX_CHARS == 5200

    # 无编号纯段落文档触发段落回退
    paragraphs = [f"段落{i}：" + ("计算机网络协议细节说明" * 6) for i in range(1, 9)]
    raw_text = "\n\n".join(paragraphs)

    pure_chunks = imp_mod._split_text_for_llm_chunks(raw_text, max_chars=220)
    assert len(pure_chunks) >= 3
    for ch in pure_chunks:
        assert len(ch) <= 220
        assert "[PREVIOUS_CHUNK_TAIL_CONTEXT" not in ch

    monkeypatch.setattr(imp_mod, "LLM_CHUNK_MAX_CHARS", 220)
    fallback_received: list[str] = []

    def _custom_fallback(chunk_text: str):
        fallback_received.append(chunk_text)
        return [{"question_type": "short_answer", "question": chunk_text[:20], "correct_answer": "答"}]

    def _handler(_sys, user_msg, call_idx):
        if call_idx == 1:
            assert "[PREVIOUS_CHUNK_TAIL_CONTEXT" not in user_msg
            return json.dumps([{"question_type": "short_answer", "question": "题1", "correct_answer": "答1"}])
        if "[CURRENT_CHUNK]" in user_msg and pure_chunks[1][:18] in user_msg.split("[CURRENT_CHUNK]", 1)[1]:
            # 第二块发送给 LLM 时必须携带上一块尾部重叠上下文；持续返回非法 JSON 直到触发 chunk_fallback_fn
            assert "[PREVIOUS_CHUNK_TAIL_CONTEXT" in user_msg
            return "INVALID_JSON"
        return json.dumps([{"question_type": "short_answer", "question": f"题{call_idx}", "correct_answer": "答"}])

    fake_client = _FakeLLMClient(_handler)
    monkeypatch.setattr(imp_mod, "get_llm_client", lambda *a, **k: fake_client)

    items = await imp_mod._parse_text_with_llm_fallback(
        raw_text,
        warnings=[],
        chunk_fallback_fn=_custom_fallback,
    )
    assert items
    # 失败块回退函数收到的必须是纯净块，绝无重叠提示标记
    assert len(fallback_received) == 1
    assert "[PREVIOUS_CHUNK_TAIL_CONTEXT" not in fallback_received[0]
    assert "[CURRENT_CHUNK]" not in fallback_received[0]


# ── 2.5 文件章节 ↔ 课程章节 LLM 语义对齐（三层优先级 + 严父子约束） ──────────


@pytest.mark.asyncio
async def test_chapter_alignment_llm_three_tiers_and_strict_parent_child(monkeypatch):
    n_ch1 = _fake_tree_node("第一章 计算机网络概述", level=0, order_index=0)
    n_ch2 = _fake_tree_node("第二章 物理层与数据链路层", level=0, order_index=1)
    n_ch1_s1 = _fake_tree_node("1.1 性能指标", level=1, parent_id=n_ch1.id, order_index=0)
    n_ch2_s1 = _fake_tree_node("2.1 信道容量", level=1, parent_id=n_ch2.id, order_index=0)
    n_leaf = _fake_tree_node("1.1.1 往返时延", level=2, parent_id=n_ch1_s1.id, order_index=0)
    existing = [n_ch1, n_ch2, n_ch1_s1, n_ch2_s1, n_leaf]

    # 包含空标题/重复标题测试同源规范化索引
    file_chapters = [
        {"title": "", "level": 0, "parent_title": None},
        {"title": "第一章 计算机网络概述", "level": 0, "parent_title": None},  # f_idx=0 -> Tier 1 (>=0.85) -> n_ch1
        {"title": "网概核心指标", "level": 1, "parent_title": "第一章 计算机网络概述"},  # f_idx=1 -> LLM 指向 n_ch2_s1(跨父树应被拦截!)
        {"title": "链路与传输介质", "level": 0, "parent_title": None},  # f_idx=2 -> Tier 2 LLM -> n_ch2
        {"title": "介质与信道", "level": 1, "parent_title": "链路与传输介质"},  # f_idx=3 -> Tier 2 LLM -> n_ch2_s1 (父匹配 n_ch2，合法!)
        {"title": "有子节的新章", "level": 0, "parent_title": None},  # f_idx=4 -> LLM 误指向 level=2 叶子应被拦截!
        {"title": "子节A", "level": 1, "parent_title": "有子节的新章"},  # f_idx=5
    ]

    llm_resp = json.dumps(
        [
            {"file_index": 1, "node_id": str(n_ch2_s1.id), "confidence": 0.95},  # 跨父树：父已配 n_ch1，目标父是 n_ch2 -> 必须拦截
            {"file_index": 2, "node_id": str(n_ch2.id), "confidence": 0.90},  # 合法语义对齐
            {"file_index": 3, "node_id": str(n_ch2_s1.id), "confidence": 0.88},  # 合法子节对齐（父 f_idx=2 先匹配 n_ch2）
            {"file_index": 4, "node_id": str(n_leaf.id), "confidence": 0.92},  # 有子节点的章误配 level>=2 -> 必须拦截
        ]
    )
    fake_client = _FakeLLMClient(lambda _s, _u, _n: llm_resp)
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: fake_client)

    plan = await ca_mod.align_chapters_with_llm_fallback(
        file_chapters,
        existing,
        use_llm_parser=True,
        raise_on_llm_unavailable=True,
    )
    by_title = {item["file_title"]: item for item in plan["items"]}
    assert by_title["第一章 计算机网络概述"]["action"] == "match"
    assert by_title["第一章 计算机网络概述"]["matched_node_id"] == str(n_ch1.id)
    assert by_title["链路与传输介质"]["action"] == "match"
    assert by_title["链路与传输介质"]["matched_node_id"] == str(n_ch2.id)
    assert by_title["介质与信道"]["action"] == "match"
    assert by_title["介质与信道"]["matched_node_id"] == str(n_ch2_s1.id)
    # 被严格父子约束拦截的两项应转为 create
    assert by_title["网概核心指标"]["action"] == "create"
    assert by_title["有子节的新章"]["action"] == "create"


# ── 2.6 跨文件 LLM 语义补配三阶段（Phase A/B/C）与 8 题抽检 ───────────────────


@pytest.mark.asyncio
async def test_match_remaining_with_llm_three_phases_and_verify_sample_8(monkeypatch):
    # 构造覆盖 Phase A（精确同章）、Phase B（弱章名模糊且非精确同章）、Phase C（无章节 + untyped 答案）的题目与答案
    problems = [
        # P0: Phase A 精确同章
        {
            "question_no": "10",
            "chapter_hint": "第一章 函数",
            "question_type": "short_answer",
            "section_type": "short_answer",
            "question": "求极限 lim(x->0) sinx/x",
        },
        # P1: Phase B 弱章名模糊（"网络层与路由协议" vs "网络层协议"）
        {
            "question_no": "20",
            "chapter_hint": "第三章 网络层与路由协议",
            "question_type": "short_answer",
            "section_type": "short_answer",
            "question": "说明 OSPF 链路状态路由算法步骤",
        },
        # P2: Phase C 无章节，答案无 section_type（untyped_ans）
        {
            "question_no": "30",
            "chapter_hint": None,
            "question_type": "mc",
            "section_type": "mc",
            "question": "HTTP 默认端口号是？",
            "options": {"A": "21", "B": "80"},
        },
    ]
    answers = [
        qa_mod.AnswerEntry(
            chapter_hint="第一章 函数",
            chapter_key=ca_mod.normalize_chapter_key("第一章 函数"),
            question_no="99",
            answer="由重要极限公式得 1",
            section_type="calculation",  # 测试 calculation <-> short_answer 互通
        ),
        qa_mod.AnswerEntry(
            chapter_hint="第三章 网络层协议",
            chapter_key=ca_mod.normalize_chapter_key("第三章 网络层协议"),
            question_no="88",
            answer="洪泛链路状态 -> 构建拓扑 -> Dijkstra 最短路径",
            section_type="short_answer",
        ),
        qa_mod.AnswerEntry(
            chapter_hint=None,
            chapter_key=None,
            question_no="77",
            answer="B",
            section_type=None,  # untyped answer -> 必须注入 mc 桶
        ),
    ]

    def _match_handler(_sys, user_msg, _n):
        # 根据 user_msg 中出现的题目和答案编号返回对应配对（JSON 格式 [{"p_idx": ..., "a_idx": ...}]）
        if "sinx/x" in user_msg and "重要极限" in user_msg:
            return json.dumps([{"p_idx": 0, "a_idx": 0}])
        if "OSPF" in user_msg and "Dijkstra" in user_msg:
            return json.dumps([{"p_idx": 1, "a_idx": 1}])
        if "HTTP" in user_msg and '"a_idx": 2' in user_msg:
            return json.dumps([{"p_idx": 2, "a_idx": 2}])
        return "[]"

    fake_client = _FakeLLMClient(_match_handler)
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: fake_client)
    monkeypatch.setattr(qa_mod, "get_llm_client", lambda *a, **k: fake_client)

    base_report = {
        "total_problems": 3,
        "total_answers": 3,
        "matched_count": 0,
        "unmatched_problems": 3,
        "unmatched_answers": 3,
        "strategy_counts": {},
    }
    updated_probs, updated_report, matched_pairs = await qa_mod.match_remaining_with_llm(
        problems,
        answers,
        base_report,
        [],
        prefer_external_answers=True,
    )
    assert updated_report["matched_count"] == 3
    assert updated_report["unmatched_problems"] == 0
    assert updated_probs[0]["_qa_match_strategy"] == "llm_semantic_chapter"
    assert updated_probs[1]["_qa_match_strategy"] == "llm_semantic_fuzzy_chapter"
    assert updated_probs[2]["_qa_match_strategy"] == "llm_semantic_global"
    assert updated_probs[2]["correct_answer"] == "B"
    assert len(matched_pairs) == 3

    # 验证 Phase C 全局调用上限 PHASE_C_MAX_LLM_CALLS 生效且无重复匹配
    monkeypatch.setattr(qa_mod, "PHASE_C_MAX_LLM_CALLS", 2)
    many_probs = [
        {"question_no": str(i), "chapter_hint": None, "question_type": "short_answer", "question": f"无解大题{i}"}
        for i in range(65)
    ]
    many_ans = [
        qa_mod.AnswerEntry(chapter_hint=None, chapter_key=None, question_no=str(i), answer=f"答案{i}", section_type="short_answer")
        for i in range(210)
    ]
    cap_client = _FakeLLMClient(lambda _s, _u, _n: "[]")
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: cap_client)
    monkeypatch.setattr(qa_mod, "get_llm_client", lambda *a, **k: cap_client)
    await qa_mod.match_remaining_with_llm(
        many_probs,
        many_ans,
        {
            "total_problems": 65,
            "total_answers": 210,
            "matched_count": 0,
            "unmatched_problems": 65,
            "unmatched_answers": 210,
            "strategy_counts": {},
        },
        [],
    )
    assert len(cap_client.calls) == 2

    # 验证 verify_qa_matches_sampled 默认抽检 8 题，硬上限 10 题
    sample_pairs = [
        {"problem_index": i, "question_no": str(i + 1), "question": f"第{i}题题干", "matched_answer": f"答案{i}"}
        for i in range(15)
    ]
    verify_client = _FakeLLMClient(
        lambda _s, user_msg, _n: json.dumps(
            [{"index": idx, "consistent": True, "reason": "ok"} for idx in range(len(json.loads(user_msg)))]
        )
    )
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: verify_client)
    monkeypatch.setattr(qa_mod, "get_llm_client", lambda *a, **k: verify_client)

    v_default = await qa_mod.verify_qa_matches_sampled(sample_pairs)
    assert v_default["sampled_count"] == 8
    v_capped = await qa_mod.verify_qa_matches_sampled(sample_pairs, sample_size=20)
    assert v_capped["sampled_count"] == 10


# ── 端到端：结构化旁路（显式 role=questions）+ mixed 断点续跑不漂移 ─────────


@pytest.mark.asyncio
async def test_pipeline_structured_bypass_and_mixed_checkpoint_resume(tmp_path, monkeypatch):
    monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
    db_file = tmp_path / "v0390.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    user_id = uuid.uuid4()
    course_id = uuid.uuid4()
    csv_path = tmp_path / "explicit_q.csv"
    csv_path.write_text("\ufeff题目,答案\n什么是TCP?,面向连接的可靠传输协议\n", encoding="utf-8")

    mixed_path = tmp_path / "exam_mixed.md"
    mixed_path.write_text(
        "\n".join(
            [
                "## 第一章 基础",
                "1. 什么是 IP 地址？",
                "## 第二章 进阶",
                "2. 下列关于子网掩码的说法哪一项是正确的？\nA. 用于划分网络号和主机号\nB. 用于分配物理MAC地址",
                "## 期末附页：各题解说",
                "1. 网络层逻辑地址。",
                "2. A",
            ]
        ),
        encoding="utf-8",
    )

    csv_source_id = uuid.uuid4()
    mixed_source_id = uuid.uuid4()
    async with session_factory() as db:
        db.add(User(id=user_id, email="v0390@test.local", name="tester"))
        db.add(Course(id=course_id, user_id=user_id, name="计算机网络"))
        db.add(
            GeneratedAsset(
                id=csv_source_id,
                user_id=user_id,
                course_id=course_id,
                asset_type=ASSET_TYPE_UPLOADED_SOURCE,
                title="explicit_q.csv",
                content={
                    "filename": "explicit_q.csv",
                    "ext": ".csv",
                    "disk_path": str(csv_path),
                    "size_bytes": csv_path.stat().st_size,
                },
            )
        )
        db.add(
            GeneratedAsset(
                id=mixed_source_id,
                user_id=user_id,
                course_id=course_id,
                asset_type=ASSET_TYPE_UPLOADED_SOURCE,
                title="exam_mixed.md",
                content={
                    "filename": "exam_mixed.md",
                    "ext": ".md",
                    "disk_path": str(mixed_path),
                    "size_bytes": mixed_path.stat().st_size,
                },
            )
        )
        await db.commit()

    # 1) 验证显式 role="questions" 的 CSV 跳过 collect_raw_headings 与 extract_section_spans
    heading_called = False
    spans_called = False

    orig_collect = pipe_mod.collect_raw_headings
    orig_spans = pipe_mod.extract_section_spans

    def _spy_collect(txt):
        nonlocal heading_called
        heading_called = True
        return orig_collect(txt)

    def _spy_spans(*a, **k):
        nonlocal spans_called
        spans_called = True
        return orig_spans(*a, **k)

    monkeypatch.setattr(pipe_mod, "collect_raw_headings", _spy_collect)
    monkeypatch.setattr(pipe_mod, "extract_section_spans", _spy_spans)

    csv_client = _FakeLLMClient(
        lambda _s, _u, _n: json.dumps(
            [{"question_type": "short_answer", "question": "什么是TCP?", "correct_answer": "面向连接的可靠传输协议"}],
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: csv_client)
    monkeypatch.setattr(imp_mod, "get_llm_client", lambda *a, **k: csv_client)

    async with session_factory() as db:
        job_csv = await pipe_mod.create_unified_import_job(
            db,
            user_id=user_id,
            course_id=course_id,
            sources=[{"source_id": str(csv_source_id), "role": "questions"}],
            options={"use_llm_parser": True},
            session_factory=session_factory,
        )
    await pipe_mod.wait_for_unified_import_job(uuid.UUID(job_csv["job_id"]))
    async with session_factory() as db:
        st_csv = await pipe_mod.get_unified_import_job(db, user_id=user_id, job_id=uuid.UUID(job_csv["job_id"]))
    assert st_csv["status"] == "ready_for_review"
    assert st_csv["problem_count"] == 1
    assert heading_called is False
    assert spans_called is False

    # 2) 验证 mixed 文件在第 2 个 span 暂停后，选择 fallback_rules 续跑时保留 effective_role + mixed_split_line
    monkeypatch.setattr(pipe_mod, "collect_raw_headings", orig_collect)
    monkeypatch.setattr(pipe_mod, "extract_section_spans", orig_spans)

    span_call_count = 0

    def _mixed_handler(sys_p, user_msg, _n):
        nonlocal span_call_count
        if "classifying an uploaded study/exam file" in sys_p:
            return '{"role": "mixed", "reason": "appended key"}'
        if "candidate boundary lines" in sys_p:
            return '{"mode": "split", "split_line": 7}'
        if "heading" in sys_p.lower() and "sub_group" in sys_p.lower():
            return json.dumps(
                [
                    {"raw": "## 第一章 基础", "kind": "chapter", "chapter": "第一章 基础"},
                    {"raw": "## 第二章 进阶", "kind": "chapter", "chapter": "第二章 进阶"},
                    {"raw": "## 期末附页：各题解说", "kind": "noise"},
                ],
                ensure_ascii=False,
            )
        if "answer-key parser" in sys_p.lower():
            return json.dumps(
                [
                    {"question_no": "1", "answer": "网络层逻辑地址。", "explanation": None},
                    {"question_no": "2", "answer": "用于划分网络号和主机号。", "explanation": None},
                ],
                ensure_ascii=False,
            )
        # 拆题调用：第 1 个 span 成功，第 2 个 span 抛出 LLMUnavailableError 触发暂停
        span_call_count += 1
        if span_call_count == 1:
            return json.dumps(
                [{"question_type": "short_answer", "question": "1. 什么是 IP 地址？"}],
                ensure_ascii=False,
            )
        raise LLMUnavailableError("402 Payment Required")

    mixed_client = _FakeLLMClient(_mixed_handler)
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda *a, **k: mixed_client)
    monkeypatch.setattr(imp_mod, "get_llm_client", lambda *a, **k: mixed_client)
    monkeypatch.setattr(qa_mod, "get_llm_client", lambda *a, **k: mixed_client)

    async with session_factory() as db:
        job_m = await pipe_mod.create_unified_import_job(
            db,
            user_id=user_id,
            course_id=course_id,
            sources=[{"source_id": str(mixed_source_id), "role": "auto"}],
            options={"use_llm_parser": True},
            session_factory=session_factory,
        )
    job_m_id = uuid.UUID(job_m["job_id"])
    await pipe_mod.wait_for_unified_import_job(job_m_id)

    async with session_factory() as db:
        row = await db.get(GeneratedAsset, job_m_id)
        assert row is not None
        assert row.content["status"] == "paused"
        cp = row.content["checkpoint"]
        assert cp["current_file_effective_role"] == "mixed"
        assert cp["current_file_mixed_split_done"] is True
        assert cp["current_file_mixed_split_line"] == 7
        assert cp["span_index"] == 1

    # 用户选择 fallback_rules 续跑：绝不重新判定角色或重切导致 span_index 漂移
    async with session_factory() as db:
        await pipe_mod.resume_unified_import_job(
            db,
            user_id=user_id,
            job_id=job_m_id,
            mode="fallback_rules",
            session_factory=session_factory,
        )
    await pipe_mod.wait_for_unified_import_job(job_m_id)
    async with session_factory() as db:
        st_m = await pipe_mod.get_unified_import_job(db, user_id=user_id, job_id=job_m_id)
    assert st_m["status"] == "ready_for_review"
    assert st_m["sources_summary"][0]["role"] == "mixed"
    assert st_m["problem_count"] == 2

    await engine.dispose()


def test_chinese_numeral_top_level_headings_collected_without_false_positives():
    doc = "\n".join(
        [
            "一、物理层计算题",
            "1.1 链路上可传输的最大数据量",
            "二、数据链路层计算题",
            "一、单项选择题",
            "一、这是一段带逗号的正文说明，不应被当成章节标题。",
            "二、解：设传播时延为 t",
        ]
    )
    headings = ca_mod.collect_raw_headings(doc)
    assert "一、物理层计算题" in headings
    assert "二、数据链路层计算题" in headings
    assert "一、单项选择题" in headings
    assert not any("正文说明" in h for h in headings)
    assert not any("设传播时延" in h for h in headings)

    # 规则模式下应将「一、物理层计算题」提取为章节，且过滤掉纯题型栏「一、单项选择题」
    chapters = ca_mod.extract_chapters_from_text(doc)
    titles = [c.title for c in chapters]
    assert titles == ["一、物理层计算题", "二、数据链路层计算题"]
    assert ca_mod.normalize_chapter_key("一、物理层计算题") == "物理层计算题"


def test_coding_section_divider_and_preserve_inline_problem_md_headings():
    doc = "\n".join(
        [
            "# 封面大标题",
            "二、多选题（共40题）",
            "1. 多选题干\nA. 1\nB. 2",
            "三、编程题（共34题，含提交代码）",
            "15. 构造方法与初始化块",
            "## 1.定义一个Person类",
            "属性：String name",
            "## 2.main方法",
            "创建对象并打印。",
            "## 技巧点拨",
        ]
    )
    headings = ca_mod.collect_raw_headings(doc)
    assert "三、编程题（共34题，含提交代码）" in headings
    assert ca_mod.is_question_type_group_heading("三、编程题（共34题，含提交代码）") is True
    assert ca_mod.detect_section_question_type("三、编程题（共34题，含提交代码）") == "coding"

    hmap = ca_mod.HeadingClassification(
        exact_decisions={
            "封面大标题": ca_mod.HeadingDecision(kind="ignore"),
            "二、多选题（共40题）": ca_mod.HeadingDecision(kind="section_type", section_type="select_all"),
            "三、编程题（共34题，含提交代码）": ca_mod.HeadingDecision(kind="section_type", section_type="coding"),
            "1.定义一个Person类": ca_mod.HeadingDecision(kind="ignore"),
            "2.main方法": ca_mod.HeadingDecision(kind="ignore"),
            "技巧点拨": ca_mod.HeadingDecision(kind="ignore"),
        },
        cleaned_decisions={},
        chapter_by_norm_key={},
    )
    spans = ca_mod.extract_section_spans(doc, heading_map=hmap)
    assert [sp.section_type for sp in spans] == ["select_all", "coding"]
    coding_span = spans[1].text
    # 题面内嵌分步小标题必须完整保留
    assert "## 1.定义一个Person类" in coding_span
    assert "## 2.main方法" in coding_span
    # 装饰栏与卷首封面标题仍被丢弃
    assert "技巧点拨" not in coding_span
    assert "封面大标题" not in spans[0].text
