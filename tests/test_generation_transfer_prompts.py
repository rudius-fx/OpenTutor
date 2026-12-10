"""v0.9.2 生成举一反三、勘误避坑与紧邻延伸 Prompt 契约测试。"""

from __future__ import annotations

import pytest

from services.agent.agents.prompts import _MODE_INSTRUCTIONS, _QUIZ_INSTRUCTIONS, _QUIZ_RE
from services.parser.notes import FORMAT_PROMPTS, VISUAL_PROMPT, build_notes_system_prompt
from services.parser.quiz import (
    EXTRACTION_PROMPT,
    _BATCH_REPAIR_PROMPT,
    _MODE_QUIZ_HINTS,
    _REPAIR_PROMPT,
)
from services.spaced_repetition.flashcards import FLASHCARD_PROMPT, _MODE_FLASHCARD_HINTS


@pytest.mark.parametrize("note_format", list(FORMAT_PROMPTS.keys()))
@pytest.mark.parametrize("visual_pref", ["auto", "none"])
def test_notes_prompt_supports_all_formats_and_visual_modes(note_format: str, visual_pref: str):
    prompt = build_notes_system_prompt(note_format, visual_pref)
    assert "Do NOT add information not present in the original content" not in prompt
    assert "[延伸]" in prompt
    assert "Match the primary language of the original notes" in prompt
    if note_format == "summary":
        assert "compact summary mode" in prompt
    else:
        assert "Transfer Examples" in prompt
    if visual_pref == "auto":
        assert VISUAL_PROMPT in prompt
        assert "both `mindmap` and `graph TD`" in prompt
    else:
        assert VISUAL_PROMPT not in prompt
        assert "Do NOT force Mermaid diagrams" in prompt


def test_flashcard_prompt_format_safety_and_transfer_contracts():
    sample_c_note = (
        "struct date {int year, int month, int day};\n"
        "struct date today = {2000, 03, 25};\n"
        "struct date today2 = {.year = 2001, .month = 06};"
    )
    rendered = FLASHCARD_PROMPT.format(content=sample_c_note, count=5)
    assert "struct date {int year, int month, int day};" in rendered
    assert "Create 5 flashcards." in rendered
    assert "Match the primary language of the provided content" in FLASHCARD_PROMPT
    assert "Anti-parroting" in FLASHCARD_PROMPT
    assert "[延伸]" in FLASHCARD_PROMPT
    assert "source_node_ref" in FLASHCARD_PROMPT
    assert "fresh scenarios" in _MODE_FLASHCARD_HINTS["course_following"]
    assert "fresh transfer scenarios" in _MODE_FLASHCARD_HINTS["maintenance"]


def test_quiz_prompts_preserve_legacy_contracts_and_enforce_transfer():
    # 既有测试与 mock_openai_server 精确子串契约
    assert "creating practice questions" in EXTRACTION_PROMPT
    assert "Match the primary language of the provided source material" in EXTRACTION_PROMPT
    assert "Match the primary language of the provided source excerpt" in _REPAIR_PROMPT

    # 新举一反三、禁 free_response、校验器映射与锚定契约
    assert "Anti-parroting" in EXTRACTION_PROMPT
    assert "NEVER output `free_response`" in EXTRACTION_PROMPT
    assert "60%" in EXTRACTION_PROMPT
    assert "[延伸]" in EXTRACTION_PROMPT
    assert "Layer 1" in EXTRACTION_PROMPT and "Layer 2" in EXTRACTION_PROMPT and "Layer 3" in EXTRACTION_PROMPT
    assert "do NOT revert valid corrections" in _REPAIR_PROMPT
    assert "do NOT revert valid corrections" in _BATCH_REPAIR_PROMPT
    assert "fresh transfer scenarios" in _MODE_QUIZ_HINTS["course_following"]
    assert "fresh transfer scenarios" in _MODE_QUIZ_HINTS["maintenance"]


@pytest.mark.parametrize(
    "utterance",
    [
        "帮我出几道结构体练习题",
        "考考我这章的内容",
        "来点题巩固一下",
        "请给我生成几张闪卡",
        "generate quiz for structs",
    ],
)
def test_chat_quiz_regex_matches_chinese_and_english_requests(utterance: str):
    assert _QUIZ_RE.search(utterance) is not None


def test_chat_quiz_and_mode_instructions_align():
    assert "Anti-parroting" in _QUIZ_INSTRUCTIONS
    assert "NEVER `free_response`" in _QUIZ_INSTRUCTIONS
    assert "[延伸]" in _QUIZ_INSTRUCTIONS
    assert "fresh transfer scenarios" in _MODE_INSTRUCTIONS["course_following"]
    assert "fresh transfer scenarios" in _MODE_INSTRUCTIONS["maintenance"]


def test_validate_question_payload_preserves_multiline_code_and_rejects_duplicate_options():
    from services.practice.annotation import validate_question_payload

    # 1. 多行围栏代码块在题干、解析、编程答案中必须完整保留换行，不能被拍扁成单行
    multiline_q = {
        "question_type": "coding",
        "question": "请写出下面程序的输出结果：\n```c\nstruct Point {\n    int x;\n    int y;\n};\n```",
        "options": None,
        "correct_answer": "struct Point p = {.x = 1, .y = 2};\nprintf(\"%d\", p.x);",
        "explanation": "分步解析：\n1. 成员用分号分隔\n2. 使用 `.x` 指定初始化",
        "difficulty_layer": 2,
        "problem_metadata": {
            "core_concept": "结构体",
            "bloom_level": "apply",
            "layer_justification": "考察结构体语法",
            "skill_focus": "implementation",
            "source_section": "结构体",
        },
    }
    res_multi = validate_question_payload(multiline_q, title="结构体", source="extracted")
    assert res_multi.is_valid, res_multi.errors
    assert "\n```c\nstruct Point {\n    int x;" in res_multi.question["question"]
    assert "\nprintf(" in res_multi.question["correct_answer"]
    assert "\n1. 成员用分号分隔\n2. " in res_multi.question["explanation"]

    # 2. 合法标点差异（分号 vs 逗号）与大小写差异绝不能被误杀为重复选项
    distinct_code_mc = {
        "question_type": "mc",
        "question": "以下哪项是合法的 C 结构体声明？",
        "options": {
            "A": "struct Book { int id; double price; };",
            "B": "struct Book { int id, double price; };",
            "C": "struct book { int id; double price; };",
            "D": "struct { int id; double price; } Book;",
        },
        "correct_answer": "A",
        "explanation": "A 使用分号分隔不同类型成员，合法。",
        "difficulty_layer": 1,
        "problem_metadata": {
            "core_concept": "结构体声明",
            "bloom_level": "understand",
            "layer_justification": "基础语法辨析",
            "skill_focus": "debugging",
            "source_section": "结构体",
        },
    }
    res_ok = validate_question_payload(distinct_code_mc, title="结构体", source="extracted")
    assert res_ok.is_valid, res_ok.errors

    # 3. 真正重复（含仅空白/外层反引号差异）且答案不在选项内时，两条错误必须独立报出
    dup_mc = dict(distinct_code_mc)
    dup_mc["options"] = {
        "A": "struct Book { int id; double price; };",
        "B": "`struct Book {  int id;  double price; };`",
        "C": "Book struct { int id; double price; };",
        "D": "struct { int id; double price; } Book;",
    }
    dup_mc["correct_answer"] = "Z"
    res_dup = validate_question_payload(dup_mc, title="结构体", source="extracted")
    assert not res_dup.is_valid
    assert any("duplicate option" in err for err in res_dup.errors)
    assert any("must match one of the multiple-choice option labels" in err for err in res_dup.errors)


@pytest.mark.asyncio
async def test_grade_problem_answer_preserves_semantic_feedback(monkeypatch):
    import uuid
    from models.practice import PracticeProblem
    from services.practice.grading import grade_problem_answer

    async def _fake_semantic(**_kwargs):
        return {"is_correct": False, "feedback": "数组在声明时也不能用另一个数组整体初始化。"}

    monkeypatch.setattr("services.diagnosis.text_grader.grade_text_answer_semantic", _fake_semantic)
    problem = PracticeProblem(
        id=uuid.uuid4(),
        course_id=uuid.uuid4(),
        question_type="short_answer",
        question="数组和结构赋值有什么区别？",
        correct_answer="结构可整体值复制，数组不可整体赋值。",
        order_index=1,
    )
    outcome = await grade_problem_answer(problem, "数组声明时可以赋值指针")
    assert outcome.is_correct is False
    assert outcome.feedback == "数组在声明时也不能用另一个数组整体初始化。"

