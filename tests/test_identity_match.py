"""Identity matching across the five edits that used to break relinking."""

import pytest
from services.ingestion.identity_match import (
    MatchNode,
    content_fingerprint,
    match_nodes,
    normalise_title,
    similarity,
)


def node(key, title, content=None, *, level=1, order=0, parent=None):
    return MatchNode(
        key=key, title=title, content=content, level=level, order=order, parent_key=parent
    )


def test_unchanged_tree_matches_everything_at_full_confidence():
    old = [node("a", "字符串", "strcpy 会越界", order=0), node("b", "结构体", "struct 声明", order=1)]
    new = [node("a2", "字符串", "strcpy 会越界", order=0), node("b2", "结构体", "struct 声明", order=1)]

    outcome = match_nodes(old, new)

    assert outcome.mapping == {"a": "a2", "b": "b2"}
    assert set(outcome.confidence.values()) == {1.0}
    assert not outcome.needs_review()


def test_renamed_heading_is_matched_by_content_fingerprint():
    """Rename only: the title changes, the body does not."""
    old = [node("a", "字符串", "strcpy 会越界，strcat 需要缓冲区", order=0)]
    new = [node("a2", "字符串处理", "strcpy 会越界，strcat 需要缓冲区", order=0)]

    outcome = match_nodes(old, new)

    assert outcome.mapping == {"a": "a2"}
    assert outcome.strategy["a"] == "content-fingerprint"
    assert outcome.confidence["a"] == pytest.approx(0.85)


def test_section_moved_under_another_parent_still_matches():
    old = [
        node("p1", "第一章", None, level=0, order=0),
        node("a", "字符串", "strcpy 会越界", level=1, order=0, parent="p1"),
    ]
    new = [
        node("p2", "第一章", None, level=0, order=0),
        node("q2", "附录", None, level=0, order=1),
        node("a2", "字符串", "strcpy 会越界", level=1, order=0, parent="q2"),
    ]

    outcome = match_nodes(old, new)

    assert outcome.mapping["a"] == "a2"
    # Parent moved too, so the title signal applies rather than same-parent.
    assert outcome.strategy["a"] in {"title", "content-fingerprint"}


def test_duplicate_titles_do_not_cross_assign():
    old = [
        node("a1", "补充", "关于输入输出的补充", order=0),
        node("a2", "补充", "关于内存地址的补充", order=1),
    ]
    new = [
        node("b1", "补充", "关于输入输出的补充", order=0),
        node("b2", "补充", "关于内存地址的补充", order=1),
    ]

    outcome = match_nodes(old, new)

    assert outcome.mapping == {"a1": "b1", "a2": "b2"}


def test_headingless_note_survives_editing_the_first_paragraph():
    """No-heading notes get their title from the first paragraph.

    Editing that paragraph changes the title, so only the body can carry identity.
    """
    body = "指针与数组的关系：数组名在多数表达式中退化为首元素地址。" * 3
    old = [node("a", "指针与数组", body, order=0)]
    new = [node("a2", "数组与指针（改写）", body + "补充一句。", order=0)]

    outcome = match_nodes(old, new)

    assert outcome.mapping == {"a": "a2"}
    assert outcome.confidence["a"] < 1.0


def test_split_section_matches_one_and_reports_the_new_part():
    old = [node("a", "字符串处理", "strcpy 会越界；strcat 需要缓冲区；strlen 不计结尾", order=0)]
    new = [
        node("n1", "字符串处理", "strcpy 会越界；strcat 需要缓冲区", order=0),
        node("n2", "strlen 注意事项", "strlen 不计结尾", order=1),
    ]

    outcome = match_nodes(old, new)

    assert outcome.mapping["a"] in {"n1", "n2"}
    assert len(outcome.unmatched_new) == 1


def test_merged_sections_leave_one_old_node_unmatched():
    old = [
        node("a", "strcpy", "strcpy 会越界", order=0),
        node("b", "strcat", "strcat 需要缓冲区", order=1),
    ]
    new = [node("n1", "字符串函数", "strcpy 会越界\nstrcat 需要缓冲区", order=0)]

    outcome = match_nodes(old, new)

    assert len(outcome.mapping) == 1
    assert len(outcome.unmatched_old) == 1


def test_matching_is_deterministic():
    old = [node("a", "字符串", "strcpy 会越界", order=0), node("b", "结构体", "struct", order=1)]
    new = [node("n2", "结构体", "struct", order=1), node("n1", "字符串", "strcpy 会越界", order=0)]

    first = match_nodes(old, new)
    second = match_nodes(old, new)

    assert first.mapping == second.mapping
    assert first.confidence == second.confidence


def test_normalise_title_folds_decoration_width_and_enumeration():
    assert normalise_title("## 1.2 字符串处理  ") == "字符串处理"
    assert normalise_title("（3）结构体") == "结构体"
    assert normalise_title("ＡＢＣ") == normalise_title("abc")
    assert normalise_title("`strlen` 函数") == "strlen 函数"


def test_content_fingerprint_ignores_formatting_only_changes():
    assert content_fingerprint("a  b\nc") == content_fingerprint(" a b   c ")
    assert content_fingerprint("a b c") != content_fingerprint("a b d")


def test_cjk_similarity_uses_bigrams():
    assert similarity("字符串处理函数", "字符串处理") > 0.5
    assert similarity("字符串处理", "动态内存") < 0.2
    assert similarity("", "任意") == 0.0
