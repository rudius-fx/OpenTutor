"""测试 v0.50.1 Markdown 表格结构化导入、题型/排版修复与全链路 401/402 快速失败护栏。"""

from __future__ import annotations

import asyncio
import json
import pathlib
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base
from libs.exceptions import LLMUnavailableError
from models.practice import PracticeProblem
from models.problem_set import ProblemSet
from models.user import User
from services.llm.circuit_breaker import CircuitBreakerMixin
from services.llm.errors import is_fatal_llm_error
from services.practice.annotation import normalize_select_all_answer, normalize_tf_answer
from services.practice.explanation_service import SolutionTarget, batch_complete_solutions
from services.practice.importer import (
    _canonical_question_type,
    deduplicate_candidate_problems,
    empty_dedupe_snapshot,
    ensure_fenced_code_answer,
    import_practice_problems,
)
from services.practice.json_spec_parser import (
    _extract_options_by_spec,
    _normalize_qtype,
    _parse_delimited_options_string,
    apply_json_spec,
    parse_records_with_schema_spec,
)
from services.practice.item_regex_parser import parse_text_with_item_regex
from services.practice.line_pointer_parser import parse_text_with_line_pointers
from services.practice.markdown_table_parser import extract_markdown_table_records
from services.problem_sets.chapters_ai import (
    _get_optional_llm_client,
    reconcile_problem_set_chapters,
)


class _FakeHTTPStatusError(Exception):
    def __init__(self, status_code: int, message: str = "API error"):
        super().__init__(message)
        self.status_code = status_code


class _DummyCircuitClient(CircuitBreakerMixin):
    provider_name = "deepseek"

    def __init__(self):
        super().__init__()


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test_v0501.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


# ── 1. is_fatal_llm_error 安全判定 ──────────────────────────────────────────


def test_is_fatal_llm_error_status_cause_recovery_and_no_false_positive():
    # 显式 402 / 401
    fatal, msg = is_fatal_llm_error(_FakeHTTPStatusError(402, "Insufficient Balance"))
    assert fatal is True and "402" in msg

    fatal_auth, msg_auth = is_fatal_llm_error(_FakeHTTPStatusError(401, "Invalid API key"))
    assert fatal_auth is True and "401" in msg_auth

    # __cause__ 链穿透
    wrapped = LLMUnavailableError("upstream failed")
    wrapped.__cause__ = _FakeHTTPStatusError(402, "Payment Required")
    fatal_cause, msg_cause = is_fatal_llm_error(wrapped)
    assert fatal_cause is True and "402" in msg_cause

    # 本地非传输异常含数字 402 绝不误匹配
    jerr = json.JSONDecodeError("Expecting value", "x" * 405, 402)
    assert is_fatal_llm_error(jerr)[0] is False
    assert is_fatal_llm_error(ValueError("Spec mapped only 0/402 records"))[0] is False
    assert is_fatal_llm_error(asyncio.TimeoutError("request timed out after 402ms"))[0] is False

    # 历史 402 恢复（mark_healthy() 不清 last_error_category）后遇普通错误绝不永久误杀
    client = _DummyCircuitClient()
    client.mark_unhealthy(_FakeHTTPStatusError(402, "Insufficient Balance"), status_code=402)
    assert client.is_healthy is False
    assert client.last_error_category == "quota_exhausted"
    # 客户端当下确实不健康时，传输类 RuntimeError 可判定为 402
    assert is_fatal_llm_error(RuntimeError("provider unhealthy"), client)[0] is True

    # 恢复健康后，即使 last_error_category 仍残留 quota_exhausted，绝不能误杀普通异常或超时
    client.mark_healthy()
    assert client.is_healthy is True
    assert client.last_error_category == "quota_exhausted"
    assert is_fatal_llm_error(asyncio.TimeoutError(), client)[0] is False
    assert is_fatal_llm_error(RuntimeError("temporary socket reset"), client)[0] is False


# ── 2. Markdown Pipe Table 解析与防误触发 ──────────────────────────────────


def test_markdown_table_preserves_middle_empty_cell_and_handles_code_or_and_br():
    md = """# 第一章 关系模型
## 一、判断题

| 题型 | 题干 | 选项 | 答案 | 解析 |
| --- | --- | --- | --- | --- |
| 判断题 | MySQL 中 CHAR 是定长类型 || 正确 | 定长字符类型<br>不足补空格 |
| 单选题 | 逻辑或表达式 `a || b` 与转义 \\| 的含义是？ | A. 或运算<br>B. 与运算 | A | 正常切列 |
| 单选题 | 反引号外代码 a || b 的含义？ | A. 或；B. 与 | A | 溢出保护测试 |
"""
    split = extract_markdown_table_records(md)
    assert split.is_pure_question_bank_table_doc is True
    assert split.has_substantive_residual_text is False
    assert len(split.groups) == 1
    recs = split.groups[0].records
    assert len(recs) == 3

    # 第 1 行：合法中间空列 || 必须保持为 5 列不左移，且保留上层真章标题而非"一、判断题"
    assert recs[0]["题型"] == "判断题"
    assert recs[0]["题干"] == "MySQL 中 CHAR 是定长类型"
    assert recs[0]["选项"] == ""
    assert recs[0]["答案"] == "正确"
    assert recs[0]["解析"] == "定长字符类型\n不足补空格"
    assert recs[0]["_section_heading"] == "第一章 关系模型"

    # 第 2 行：行内反引号 `a || b` 与转义 \| 均不切列
    assert "`a || b`" in recs[1]["题干"]
    assert "|" in recs[1]["题干"]
    assert recs[1]["答案"] == "A"

    # 第 3 行：反引号外 ASCII `a || b` 触发溢出保护后无损还原为 5 列
    assert "a || b" in recs[2]["题干"]
    assert recs[2]["答案"] == "A"
    assert split.warnings == []


def test_markdown_table_overflow_empty_tail_still_emits_warning():
    md = """| 题型 | 题干 | 选项 | 答案 | 备注 |
| --- | --- | --- | --- | --- |
| 判断题 | 文本里有未转义的 | 竖线 |  | 正确 |  |
| 判断题 | 正常行 |  | 错误 |  |
"""
    split = extract_markdown_table_records(md)
    assert len(split.groups) == 1
    assert any(w.startswith("table_row_overflow_aligned:") for w in split.warnings)


def test_markdown_table_does_not_hijack_embedded_stem_table_or_answer_sheet():
    # 1. 普通试题内嵌关系表：必须留在正文不拆出
    embedded_md = """1. 设有如下学生表：

| 学号 | 姓名 | 年龄 | 性别 |
| --- | --- | --- | --- |
| S1 | 张三 | 20 | 男 |
| S2 | 李四 | 21 | 女 |

A. 查询所有学生
B. 删除所有学生
答案：A
"""
    s1 = extract_markdown_table_records(embedded_md)
    assert s1.groups == []
    assert s1.is_pure_question_bank_table_doc is False

    # 2. Markdown 答案表（无题干列）：绝不能置 is_pure_question_bank_table_doc=True 跳过角色识别
    ans_md = """| 题号 | 答案 | 解析 |
| --- | --- | --- |
| 1 | A | 解析一 |
| 2 | B | 解析二 |
| 3 | C | 解析三 |
"""
    s2 = extract_markdown_table_records(ans_md)
    assert s2.is_pure_question_bank_table_doc is False

    # 3. 顶部导语 + 小汇总表 + 题库表：不击穿纯题库表短路
    with_intro = """> 本题库整理自期末复习资料，共包含若干高频考点。

| 题型 | 数量 |
| --- | --- |
| 单选 | 2 |

| 题型 | 题干 | 选项 | 答案 | 解析 |
| --- | --- | --- | --- | --- |
| 单选题 | 问题一？ | A. 一；B. 二 | A | 解析一 |
| 单选题 | 问题二？ | A. 三；B. 四 | B | 解析二 |
"""
    s3 = extract_markdown_table_records(with_intro)
    assert s3.is_pure_question_bank_table_doc is True
    assert s3.has_substantive_residual_text is False
    assert len(s3.groups) == 1
    assert s3.total_table_rows == 2


def test_markdown_table_heterogeneous_groups_preserve_order():
    md = """| 题型 | 题干 | 选项 | 答案 |
| --- | --- | --- | --- |
| 单选题 | 题1？ | A. 一；B. 二 | A |
| 单选题 | 题2？ | A. 三；B. 四 | B |

| 题目 | 参考代码 | 评分要点 |
| --- | --- | --- |
| 题3写个函数 | def f(): pass | 正确定义 |
| 题4写个SQL | SELECT * FROM t; | 语法正确 |
"""
    split = extract_markdown_table_records(md)
    assert len(split.groups) == 2
    assert [r["_row_order"] for r in split.groups[0].records] == [0, 1]
    assert [r["_row_order"] for r in split.groups[1].records] == [2, 3]


# ── 3. 字符串选项拆分、题型与编码题排版 ────────────────────────────────────


def test_delimited_options_string_avoids_sql_alias_and_windows_path_false_splits():
    # SQL 表别名 B.name 不得误切
    sql_opt = "A. SELECT A.id, B.name FROM t1 A, t2 B  B. SELECT * FROM t1  C. DELETE FROM t1  D. UPDATE t1 SET x=1"
    parsed_sql = _parse_delimited_options_string(sql_opt)
    assert parsed_sql is not None
    assert parsed_sql["A"] == "SELECT A.id, B.name FROM t1 A, t2 B"
    assert parsed_sql["B"] == "SELECT * FROM t1"
    assert len(parsed_sql) == 4

    # Windows 路径 C:\tomcat 不得误切
    path_opt = r"A. 路径 C:\tomcat\bin  B. 路径 D:\java\jdk"
    parsed_path = _parse_delimited_options_string(path_opt)
    assert parsed_path == {"A": r"路径 C:\tomcat\bin", "B": r"路径 D:\java\jdk"}

    # <br> 换行 + A-H 选项 + 字符串简写 opt_spec
    br_rec = {"选项": "A. 一<br>B. 二<br>C. 三<br>D. 四<br>E. 五<br>F. 六"}
    parsed_br = _extract_options_by_spec(br_rec, "选项")
    assert parsed_br is not None and len(parsed_br) == 6 and parsed_br["F"] == "六"


def test_normalize_qtype_explicit_vs_default_and_placeholder_filtering():
    # 无题型列 + default="mc" + 无选项：兼容回退 short_answer（不破坏 test_v0490）
    assert _normalize_qtype(None, {"field": None, "default": "mc"}, has_options=False) == "short_answer"
    # 显式中文题型即使 qmap 漏写也优先命中内置别名（不被 default="mc" 截胡）
    assert _normalize_qtype("编程题", {"field": "题型", "map": {}, "default": "mc"}, has_options=False) == "coding"
    assert _normalize_qtype("填空题", {"field": "题型", "map": {}, "default": "mc"}, has_options=False) == "fill_blank"
    # 显式单选题但无选项：绝不静默改为 short_answer
    assert _normalize_qtype("单选题", {"field": "题型", "map": {"单选题": "mc"}, "default": "mc"}, has_options=False) == "mc"

    # 占位符过滤与题型标题 chapter_hint 过滤
    recs = [
        {
            "题型": "单选题",
            "题干": "测试题（ ）。",
            "选项": "A. 一；B. 二",
            "答案": "A",
            "解析": "正常解析",
            "题目要求": "-",
            "评分要点": "无",
            "_section_heading": "一、单选题",
        }
    ]
    spec = {
        "question": "题干",
        "question_extra_fields": [{"field": "题目要求", "label": "题目要求"}, {"field": "答案", "label": "泄露防线"}],
        "question_type": {"field": "题型", "map": {"单选题": "mc"}, "default": "mc"},
        "options": {"field": "选项", "mode": "delimited_string"},
        "correct_answer": "答案",
        "explanation": "解析",
        "explanation_extra_fields": [{"field": "评分要点", "label": "评分要点"}],
        "chapter": "_section_heading",
    }
    items, failed = apply_json_spec(recs, spec)
    assert failed == 0 and len(items) == 1
    assert "题目要求" not in items[0]["question"]
    assert "泄露防线" not in items[0]["question"]
    assert "评分要点" not in (items[0]["explanation"] or "")
    assert "chapter_hint" not in items[0]


def test_annotation_fullwidth_select_all_and_tf_symbols_and_code_fence():
    opts = {"A": "1", "B": "2", "C": "3", "D": "4"}
    assert normalize_select_all_answer("A，B，D", opts) == "A,B,D"
    assert normalize_select_all_answer("A；C", opts) == "A,C"
    assert normalize_select_all_answer("ABD", opts) == "A,B,D"
    assert normalize_tf_answer("√") == "True"
    assert normalize_tf_answer("×") == "False"
    assert _canonical_question_type(None, options=opts, answer="A，C", question="测试") == "select_all"
    assert _canonical_question_type(None, options=None, answer="√", question="判断") == "tf"

    # 中文分空 & 单行/多行中文要点不包围栏
    blank_ans = "第1空 DriverManager.getConnection；第2空 UPDATE；第3空 prepareStatement"
    assert ensure_fenced_code_answer(blank_ans) == blank_ans
    prose_el = '使用 c:choose 包裹 c:when 与 c:otherwise：第一个 c:when 判断 test="${score < 0}" 输出“不合法”；其余分支依次输出。'
    assert ensure_fenced_code_answer(prose_el) == prose_el
    multiline_prose = "1. 定义 User 类并声明私有字段；\n2. 为每个字段生成 getter 和 setter 方法。"
    assert ensure_fenced_code_answer(multiline_prose) == multiline_prose

    # 真实裸代码（Java / SQL / HTML-JSP）正常包围栏
    raw_java = "public class Main {\n    public static void main(String[] args) {}\n}"
    assert ensure_fenced_code_answer(raw_java).startswith("```java\n")
    raw_sql = "SELECT id, name FROM users WHERE age > 18;"
    assert ensure_fenced_code_answer(raw_sql).startswith("```sql\n")
    raw_jsp = "<web-app>\n  <!-- 中文注释 -->\n  <filter><filter-name>auth</filter-name></filter>\n</web-app>"
    assert ensure_fenced_code_answer(raw_jsp).startswith("```html\n")


@pytest.mark.asyncio
async def test_broken_mc_with_letter_answer_not_silently_converted_to_fill_blank():
    res = await import_practice_problems(
        None,
        items=[
            {
                "question_type": "mc",
                "question": "MySQL 会话变量前缀是（ ）。",
                "options": None,
                "correct_answer": "A",
            }
        ],
        dry_run=True,
        skip_duplicates=False,
        use_llm_parser=False,
    )
    assert len(res.preview_items) == 0
    assert len(res.failed_items) == 1
    assert "at least 2 options" in res.failed_items[0].reason


# ── 4. 真实线上下载的两个 MD 表格全量端到端解析校验 ─────────────────────────


@pytest.mark.asyncio
async def test_real_mysql_and_javaweb_md_tables_parse_losslessly_with_mocked_spec_llm():
    class _FakeSpecLLM:
        provider_name = "deepseek"

        def __init__(self):
            self.calls = 0

        async def chat(self, system_prompt: str, user_msg: str, **kwargs):
            self.calls += 1
            spec = {
                "is_question_bank_table": True,
                "question": "题干",
                "question_extra_fields": [
                    {"field": "题目要求", "label": "题目要求"},
                    {"field": "运行要求", "label": "运行要求"},
                ],
                "question_no": None,
                "question_type": {
                    "field": "题型",
                    "map": {
                        "判断题": "tf",
                        "单选题": "mc",
                        "多选题": "select_all",
                        "填空题": "fill_blank",
                        "编程题": "coding",
                    },
                    "default": "mc",
                },
                "options": {"field": "选项", "mode": "delimited_string"},
                "correct_answer": "答案",
                "explanation": "解析",
                "explanation_extra_fields": [{"field": "评分要点", "label": "评分要点"}],
                "chapter": None,
                "knowledge_points": "知识点",
                "difficulty_layer": "难度",
            }
            return json.dumps(spec, ensure_ascii=False), {}

    scratch_dir = pathlib.Path(
        r"C:\Users\Rudius\.gemini\antigravity\brain\c4220e9a-008f-4bb5-ba26-4ac0d89dbed1\scratch\prod_md"
    )
    mysql_path = scratch_dir / "MySQL题库.md"
    web_path = scratch_dir / "JavaWeb期末题库.md"

    if mysql_path.exists():
        llm1 = _FakeSpecLLM()
        res_sql = await import_practice_problems(
            None,
            raw_text=mysql_path.read_text(encoding="utf-8"),
            input_format="text",
            dry_run=True,
            skip_duplicates=False,
            use_llm_parser=True,
            llm_client=llm1,
        )
        assert llm1.calls == 1  # 同构 4 表合并仅 1 次 Spec 调用
        assert res_sql.parsed_count == 133
        assert len(res_sql.failed_items) == 0
        qtypes = {}
        for it in res_sql.preview_items:
            qtypes[it["question_type"]] = qtypes.get(it["question_type"], 0) + 1
            assert not it["question"].startswith("|")
            assert it["correct_answer"]
            assert it["explanation"]
        assert qtypes == {"tf": 40, "mc": 70, "select_all": 14, "fill_blank": 9}

    if web_path.exists():
        llm2 = _FakeSpecLLM()
        res_web = await import_practice_problems(
            None,
            raw_text=web_path.read_text(encoding="utf-8"),
            input_format="text",
            dry_run=True,
            skip_duplicates=False,
            use_llm_parser=True,
            llm_client=llm2,
        )
        assert llm2.calls == 1
        assert res_web.parsed_count == 79
        assert len(res_web.failed_items) == 0
        coding_items = [it for it in res_web.preview_items if it["question_type"] == "coding"]
        assert len(coding_items) == 25
        for cit in coding_items:
            assert not cit["question"].startswith("|")
            assert "**题目要求**：" in cit["question"]
            assert "评分要点：" in (cit["explanation"] or "")
            if "第1空" in (cit["correct_answer"] or ""):
                assert not cit["correct_answer"].startswith("```")


@pytest.mark.asyncio
async def test_llm_reject_non_question_bank_table_falls_back_to_layer3_without_gutting_stem():
    # 7/9 行占比 >= 70%，先进入 Layer 1，再由 LLM 显式拒绝并完整回退原 raw_text 给 Layer 3
    md = """| 科目 | 权重 | 备注 |
| --- | --- | --- |
| 平时 | 20% | 考勤 |
| 实验 | 20% | 上机 |
| 期中 | 10% | 测验 |
| 期末 | 40% | 闭卷 |
| 加分 | 10% | 竞赛 |

1. TCP 默认是面向连接的协议。（）
答案：对
"""

    class _RejectThenPointerLLM:
        provider_name = "deepseek"

        def __init__(self):
            self.spec_calls = 0
            self.pointer_calls = 0

        async def chat(self, system_prompt: str, user_msg: str, **kwargs):
            if "is_question_bank_table" in system_prompt:
                self.spec_calls += 1
                return json.dumps({"is_question_bank_table": False}), {}
            self.pointer_calls += 1
            return (
                json.dumps(
                    [
                        {
                            "no": "1",
                            "t": "tf",
                            "lines": [8, 9],
                            "q_re": r"^1\.\s*(.+)$",
                            "a_val": "True",
                        }
                    ]
                ),
                {},
            )

    llm = _RejectThenPointerLLM()
    res = await import_practice_problems(
        None,
        raw_text=md,
        input_format="text",
        dry_run=True,
        skip_duplicates=False,
        use_llm_parser=True,
        llm_client=llm,
    )
    assert llm.spec_calls == 1  # 显式拒绝立即中止，零浪费重试
    assert llm.pointer_calls >= 1
    assert len(res.preview_items) == 1
    assert res.preview_items[0]["question_type"] == "tf"


# ── 5. 全链路 401/402 快速失败（零重试风暴、零静默降级） ─────────────────────


@pytest.mark.asyncio
async def test_402_fast_fail_across_layer1_layer3_dedupe_solutions_and_chapters(db_session):
    class _Always402LLM:
        provider_name = "deepseek"

        def __init__(self):
            self.calls = 0

        async def chat(self, *args, **kwargs):
            self.calls += 1
            raise _FakeHTTPStatusError(402, "Insufficient Balance")

        async def extract(self, *args, **kwargs):
            self.calls += 1
            raise _FakeHTTPStatusError(402, "Insufficient Balance")

    # 1) Layer 1 Spec：遇 402 仅调 1 次即抛出，绝不重试 3 次
    c1 = _Always402LLM()
    with pytest.raises(LLMUnavailableError, match="402"):
        await parse_records_with_schema_spec(
            [{"题干": "A?", "答案": "B"}],
            client=c1,
            raise_on_llm_unavailable=True,
        )
    assert c1.calls == 1

    # 2) Layer 3 旧行号指针与新每题正则解析器：遇 402 均立即中止且不重试/不半切
    c3 = _Always402LLM()
    with pytest.raises(LLMUnavailableError, match="402"):
        await parse_text_with_line_pointers(
            "1. 测试题干\nA. 一\nB. 二\n答案：A\n",
            client=c3,
            raise_on_llm_unavailable=True,
        )
    assert c3.calls == 1

    c3_regex = _Always402LLM()
    with pytest.raises(LLMUnavailableError, match="402"):
        await parse_text_with_item_regex(
            "1. 测试题干\nA. 一\nB. 二\n答案：A\n",
            client=c3_regex,
            raise_on_llm_unavailable=True,
        )
    assert c3_regex.calls == 1

    # 3) 语义查重：批量 402 绝不拆成逐条风暴重试；同时验证 raise_on_fatal_llm 双语义
    c_ded = _Always402LLM()
    near_items = [
        {"question_type": "mc", "question": f"在关系型数据库中关于第 {i} 范式与主码完整性的说法正确的是？", "options": {"A": "正确表述一", "B": "错误表述二"}, "correct_answer": "A"}
        for i in range(4)
    ]
    with patch("services.practice.importer.get_llm_client", return_value=c_ded):
        # raise_on_fatal_llm=False：中止风暴，返回 llm_adjudicated=False + warning
        res_soft = await deduplicate_candidate_problems(
            near_items,
            existing_snapshot=empty_dedupe_snapshot(),
            raise_on_fatal_llm=False,
        )
        assert c_ded.calls == 1
        assert res_soft.llm_adjudicated is False
        assert any("llm_dedupe_fatal" in w for w in res_soft.warnings)

        # raise_on_fatal_llm=True：直接抛 LLMUnavailableError
        c_ded2 = _Always402LLM()
        with patch("services.practice.importer.get_llm_client", return_value=c_ded2):
            with pytest.raises(LLMUnavailableError, match="402"):
                await deduplicate_candidate_problems(
                    near_items,
                    existing_snapshot=empty_dedupe_snapshot(),
                    raise_on_fatal_llm=True,
                )
            assert c_ded2.calls == 1

    # 4) batch_complete_solutions 双语义：raise_on_unavailable=True 抛 402，False 中止并返回 warning
    targets = [
        SolutionTarget(
            item_id=str(i),
            question_type="tf",
            question=f"测试判断 {i}",
            need_answer=True,
            need_explanation=True,
        )
        for i in range(6)
    ]
    c_sol = _Always402LLM()
    with patch("services.practice.explanation_service.get_llm_client", return_value=c_sol):
        with pytest.raises(LLMUnavailableError, match="402"):
            await batch_complete_solutions(targets, batch_size=2, raise_on_unavailable=True)
        out_soft = await batch_complete_solutions(targets, batch_size=2, raise_on_unavailable=False)
        assert any("batch_solutions_fatal_llm" in w for w in out_soft.warnings)

    # 5) chapters_ai：熔断 RuntimeError 与 402 调用均绝不静默降级规则
    with patch(
        "services.llm.router.get_llm_client",
        side_effect=RuntimeError("All LLM providers are unhealthy [category: quota_exhausted]"),
    ):
        with pytest.raises(LLMUnavailableError, match="402"):
            _get_optional_llm_client("fast")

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
        title="402 防降级集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)
    db_session.add(
        PracticeProblem(
            id=uuid.uuid4(),
            problem_set_id=ps.id,
            question_type="tf",
            question="测试题",
            correct_answer="True",
            knowledge_points=["关系模型"],
        )
    )
    await db_session.commit()

    c_ch = _Always402LLM()
    with patch("services.llm.router.get_llm_client", return_value=c_ch):
        with pytest.raises(LLMUnavailableError, match="402"):
            await reconcile_problem_set_chapters(
                db_session,
                problem_set_id=ps.id,
                user=user,
                allow_create_sections=True,
                use_llm=True,
            )
    assert c_ch.calls == 1
