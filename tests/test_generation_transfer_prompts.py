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
