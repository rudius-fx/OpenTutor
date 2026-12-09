"""验证中文题目与闪卡的语言规则、CJK 去重键、2 字核心概念和中文判断题答案归一。"""

import json

import pytest

from services.parser.quiz import (
    EXTRACTION_PROMPT,
    _REPAIR_PROMPT,
    _prepare_question_batch,
    _questions_are_too_similar,
    prepare_generated_questions,
)
from services.practice.annotation import build_question_dedupe_key, validate_question_payload
from services.spaced_repetition.flashcards import FLASHCARD_PROMPT


def test_prompts_include_source_language_matching_rule():
    assert "Match the primary language of the provided source material" in EXTRACTION_PROMPT
    assert "Match the primary language of the provided source excerpt" in _REPAIR_PROMPT
    assert "Match the primary language of the provided content" in FLASHCARD_PROMPT


def test_cjk_dedupe_key_preserves_chinese_characters():
    key_a = build_question_dedupe_key("C语言中指针变量保存的是什么？")
    key_b = build_question_dedupe_key("C语言中数组名在表达式中通常会退化为什么？")
    assert key_a
    assert key_b
    assert key_a != key_b


def test_cjk_short_core_concept_and_chinese_tf_answer():
    payload = {
        "question_type": "tf",
        "question": "递归函数必须包含能够终止调用的基准条件。",
        "options": None,
        "correct_answer": "正确",
        "explanation": "没有基准条件会导致栈溢出。",
        "difficulty_layer": 1,
        "problem_metadata": {
            "core_concept": "递归",
            "bloom_level": "understand",
            "potential_traps": ["忽略基准条件"],
            "layer_justification": "考察基础概念判断",
            "skill_focus": "概念辨析",
            "source_section": "函数与递归",
        },
    }
    validation = validate_question_payload(payload, title="函数", source="extracted")
    assert validation.is_valid, validation.errors
    assert validation.question is not None
    assert validation.question["correct_answer"] == "True"
    assert validation.question["problem_metadata"]["core_concept"] == "递归"


@pytest.mark.asyncio
async def test_chinese_question_batch_not_falsely_deduplicated():
    questions = [
        {
            "question_type": "mc",
            "question": "在 C 语言中，指针变量在内存里直接保存的是什么数据？",
            "options": {"A": "变量的值", "B": "变量的内存地址", "C": "变量的名称", "D": "变量的类型大小"},
            "correct_answer": "B",
            "explanation": "指针变量专门用来存放另一个对象的内存地址。",
            "difficulty_layer": 1,
            "problem_metadata": {
                "core_concept": "指针",
                "bloom_level": "understand",
                "potential_traps": ["混淆指针值与解引用值"],
                "layer_justification": "基础指针定义理解",
                "skill_focus": "概念理解",
                "source_section": "指针基础",
            },
        },
        {
            "question_type": "tf",
            "question": "在 Obsidian 同步到课程后，数组长度在编译期总是可以动态改变。",
            "options": None,
            "correct_answer": "错误",
            "explanation": "普通静态数组在声明后长度固定。",
            "difficulty_layer": 1,
            "problem_metadata": {
                "core_concept": "数组",
                "bloom_level": "understand",
                "potential_traps": ["混淆数组与动态内存"],
                "layer_justification": "常见易错点判断",
                "skill_focus": "概念辨析",
                "source_section": "数组基础",
            },
        },
        {
            "question_type": "short_answer",
            "question": "简述 Obsidian 笔记中提到的栈区与堆区在生命周期管理上的核心区别。",
            "options": None,
            "correct_answer": "栈区由编译器自动分配释放，堆区由程序员通过 malloc/free 手动管理。",
            "explanation": "未及时释放堆内存会造成内存泄漏。",
            "difficulty_layer": 2,
            "problem_metadata": {
                "core_concept": "内存",
                "bloom_level": "analyze",
                "potential_traps": ["忘记释放堆内存"],
                "layer_justification": "对比分析内存模型",
                "skill_focus": "对比分析",
                "source_section": "内存管理",
            },
        },
    ]

    extracted = await _prepare_question_batch(
        questions=questions,
        title="C语言基础",
        content="C语言指针、数组与堆栈内存管理核心知识点" * 20,
        client=None,
        allow_repair=False,
    )
    assert extracted.discarded_count == 0
    assert len(extracted.questions) == 3
    assert extracted.questions[1]["correct_answer"] == "False"

    generated = await prepare_generated_questions(
        raw_content=json.dumps(questions, ensure_ascii=False),
        title="C语言基础",
    )
    assert generated.discarded_count == 0
    assert len(generated.questions) == 3


@pytest.mark.asyncio
async def test_chinese_duplicate_and_near_duplicate_questions_are_filtered():
    q1 = "指针变量在声明后未初始化直接解引用会造成什么后果？"
    q2 = "指针变量在声明后未初始化直接解引用会造成什么后果？"
    q3 = "指针变量在声明后未初始化直接解引用会造成什么后果呢？"
    assert _questions_are_too_similar(q1, q3)

    batch = [
        {
            "question_type": "short_answer",
            "question": q1,
            "options": None,
            "correct_answer": "未定义行为，可能导致段错误。",
            "explanation": "野指针指向随机内存。",
            "difficulty_layer": 2,
            "problem_metadata": {
                "core_concept": "指针",
                "bloom_level": "understand",
                "potential_traps": [],
                "layer_justification": "识别野指针风险",
                "skill_focus": "理解",
                "source_section": "指针",
            },
        },
        {
            "question_type": "short_answer",
            "question": q2,
            "options": None,
            "correct_answer": "未定义行为。",
            "explanation": "野指针风险。",
            "difficulty_layer": 2,
            "problem_metadata": {
                "core_concept": "指针",
                "bloom_level": "understand",
                "potential_traps": [],
                "layer_justification": "识别野指针风险",
                "skill_focus": "理解",
                "source_section": "指针",
            },
        },
        {
            "question_type": "short_answer",
            "question": q3,
            "options": None,
            "correct_answer": "未定义行为。",
            "explanation": "野指针风险。",
            "difficulty_layer": 2,
            "problem_metadata": {
                "core_concept": "指针",
                "bloom_level": "understand",
                "potential_traps": [],
                "layer_justification": "识别野指针风险",
                "skill_focus": "理解",
                "source_section": "指针",
            },
        },
    ]

    prepared = await _prepare_question_batch(
        questions=batch,
        title="指针",
        content="指针初始化",
        client=None,
        allow_repair=False,
    )
    assert len(prepared.questions) == 1
    assert prepared.discarded_count == 2
