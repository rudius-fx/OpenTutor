"""v0.38.4 回归：编程题子项不能被切成独立 chunk；coding 答案统一包代码围栏。

背景（2026-12-21 Java 期末题库导入）：
- 第 25 题「2.main方法」下的 ``1. / 2. / 3. / 4.`` 被 ``_BLOCK_START_RE`` 当成新题，
  切块正好落在 ``3.`` 与 ``4.`` 之间 —— 第二个 chunk 的 LLM 把 ``4. 最后一行…``
  解析成了第 35 道编程题，母题丢了 correct_answer。
- LLM 在 chunk 14 之后不再给 correct_answer 加 ```java 围栏，裸代码被 Markdown
  拆成「段落 + 缩进代码块」，长行在代码块中间出现横向滚动条。
"""

from __future__ import annotations

from services.practice import importer


def _chunk_first_lines(chunks: list[str]) -> list[str]:
    return [c.split("\n", 1)[0].strip() for c in chunks]


def test_chunk_keeps_numbered_subitems_with_their_parent_question():
    q25 = "\n".join(
        [
            "25.jmu-Java-04面向对象进阶-01-接口-Comparable",
            "编写实现Comparable接口的PersonSortable类，使其按name以及age排序",
            "## 1.编写PersonSortable类",
            "属性：private name(String)、private age(int)",
            "",
            "## 2.main方法",
            "",
            "1. 首先输入n",
            "",
            "2. 输入n行name age，并创建n个对象放入数组",
            "",
            "3. 对数组进行排序后输出。",
            "",
            "4. 最后一行使用System.out.println(Arrays.toString(PersonSortable.class.getInterfaces()));输出所实现的所有接口",
            "输入样例：",
            "5",
            "zhang 15",
            "提交的代码",
            "import java.util.Arrays;",
            "public class Main { public static void main(String[] args) {} }",
        ]
    )
    q26 = "\n".join(
        [
            "26.jmu-Java-04面向对象进阶--02-接口-Comparator",
            "编写实现Comparator接口的PersonComparator类",
            "1. 输入n",
            "",
            "2. 按 age 排序后输出",
            "提交的代码",
            "import java.util.Comparator;",
            "public class Main {}",
        ]
    )
    text = q25 + "\n\n" + q26

    # 上限压到只容得下一道题 → 必然在题与题之间切；断言题 25 的所有子项仍和题号在一起
    chunks = importer._split_text_for_llm_chunks(text, max_chars=450)
    assert len(chunks) >= 2
    assert all(len(c) <= 450 for c in chunks)

    holders = [i for i, c in enumerate(chunks) if "25.jmu-Java-04" in c]
    assert len(holders) == 1
    merged = chunks[holders[0]]
    assert "4. 最后一行" in merged
    assert "提交的代码" in merged

    # 任何一个 chunk 都不能以题内子项开头
    for first in _chunk_first_lines(chunks):
        assert not first.startswith("4. 最后一行")
        assert not first.startswith("1. 首先输入n")

    # 题 26 仍独立成块（不能被并进 25 当子项）
    assert any("26.jmu-Java" in c for c in chunks)


def test_decimal_sample_lines_do_not_poison_question_numbering():
    """样例输出里的 "69.1 0.02" / "146622115.56" 不是题号。"""
    text = "\n".join(
        [
            "1. 第一题题干",
            "输入样例：",
            "69.1 0.02",
            "输出样例：",
            "146622115.56",
            "",
            "2. 第二题题干",
            "A. 甲",
            "B. 乙",
            "【答案】A",
            "",
            "3. 第三题题干",
            "A. 甲",
            "B. 乙",
            "【答案】B",
        ]
    )
    chunks = importer._split_text_for_llm_chunks(text, max_chars=90)
    firsts = _chunk_first_lines(chunks)
    # 切块边界只能是真正的题号（1. / 2. / 3.），绝不能切在 "69.1…" 或 "146622115.56" 上
    for first in firsts:
        assert first not in {"69.1 0.02", "146622115.56"}
    # 三题各在一个 chunk 里（或同 chunk），题目内容不被腰斩
    joined = "\n".join(chunks)
    assert "146622115.56" in joined
    holder = [c for c in chunks if "2. 第二题题干" in c][0]
    assert "【答案】A" in holder


def test_coding_answer_is_wrapped_in_code_fence_on_import():
    raw = {
        "question_type": "coding",
        "question": "写一个程序输出 Hello",
        "correct_answer": "import java.util.Scanner;\npublic class Main {}",
        "knowledge_points": ["输入输出"],
        "difficulty_layer": 1,
    }
    item, failure = importer._normalize_single_item(
        raw, index=1, default_node_id=None, allow_missing_answer=True
    )
    assert failure is None and item is not None
    assert item.correct_answer is not None
    assert item.correct_answer.startswith("```java\n")
    assert item.correct_answer.rstrip().endswith("```")
    # 内容原样保留
    assert "import java.util.Scanner;" in item.correct_answer


def test_already_fenced_coding_answer_is_left_unchanged():
    fenced = "```java\npublic class Main {}\n```"
    raw = {
        "question_type": "coding",
        "question": "写一个程序输出 Hello",
        "correct_answer": fenced,
        "knowledge_points": ["输入输出"],
        "difficulty_layer": 1,
    }
    item, failure = importer._normalize_single_item(
        raw, index=1, default_node_id=None, allow_missing_answer=True
    )
    assert failure is None and item is not None
    assert item.correct_answer == fenced


def test_fence_helper_is_idempotent_and_detects_language():
    plain = "import java.util.Scanner;\npublic class Main {}"
    once = importer.ensure_fenced_code_answer(plain)
    assert once.startswith("```java\n")
    assert importer.ensure_fenced_code_answer(once) == once

    py = "def solve():\n    print(1)"
    assert importer.ensure_fenced_code_answer(py).startswith("```python\n")

    assert importer.ensure_fenced_code_answer("") == ""
