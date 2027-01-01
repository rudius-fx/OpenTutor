"""考点术语与代码特征锚点共享抽取工具（供 chapter_assignment 与 note_coverage 复用）。"""

from __future__ import annotations

from collections.abc import Iterable
import re
from typing import Any

EN_STOPWORDS = frozenset(
    {
        "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
        "what", "which", "when", "where", "who", "why", "how", "does", "not", "all",
        "any", "can", "will", "into", "about", "following", "statement", "statements",
        "correct", "incorrect", "true", "false", "select", "choose", "given", "find",
        "calculate", "compute", "explain", "describe", "question", "option", "answer",
    }
)

ZH_SPLIT_PATTERN = re.compile(
    r"(?:下列|以下|关于|说法|正确的是|错误的是|不正确的是|哪一项|哪个|哪些|请问|选项|"
    r"已知|若有定义|有定义|已定义为|执行语句|程序段|的值为|的结果为|输出结果|"
    r"设|若|则|求|计算|证明|判断|简述|试述|分析|说明|比较|属于|不是|的是|中|"
    r"有什么关系|有什么区别|是什么意思|是什么|为什么|怎么|如何|和|与|及|"
    r"只有在|作为结束标志|才结束循环|存储时|进阶|基础概念|"
    r"[，。！？；：、（）()【】\[\]《》“”\"'`\s\d\+\-\*/=<>%]+)"
)

QUOTED_TERM_PATTERN = re.compile(r"[《「『\"`']([^《》「」『』\"`'\n]{2,32})[》」』\"`']")
EN_TERM_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9_+#\-]{2,30}\b")
ZH_TERM_PATTERN = re.compile(r"[\u4e00-\u9fff]{2,12}")
NOISE_LITERAL_RE = re.compile(
    r"(?:%[dfscx]|\\n|\.(?:dat|txt|csv|log|out)\b|cannot\s+open|enter\s+a\s+)",
    re.IGNORECASE,
)
CODE_ANCHOR_RE = re.compile(
    r"'(?:\\[0ntr'\"\\])'|\\0|\b(?:malloc|free|scanf|printf|fopen|fclose|fputc|fgets|strlen|strcmp|strcpy|strcat|strstr|strchr|sizeof|struct|enum)\b"
)
ZH_CONCEPT_SUFFIX_RE = re.compile(
    r"(?:结束符|终止符|结束标志|存储|概念|规则|原理|用法|操作|机制|特性|区别|条件|定义|语法)$"
)
PLACEHOLDER_CONCEPTS = frozenset(
    {"", "n/a", "na", "none", "null", "unknown", "general concept", "concept", "topic"}
)


def normalize_concept_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def compact_concept_text(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", (text or "").lower())


def extract_concepts_from_text(
    explicit_candidates: Iterable[Any],
    text: str,
    *,
    filter_noise_quotes: bool = False,
) -> tuple[list[str], bool]:
    """优先返回清洗后的显式考点（最多 8 个），无显式考点时从正文抽取候选术语（最多 6 个）。"""
    explicit: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any, target: list[str]) -> None:
        cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()
        key = cleaned.lower()
        if len(cleaned) < 2 or key in PLACEHOLDER_CONCEPTS or key in seen:
            return
        seen.add(key)
        target.append(cleaned)

    for raw in explicit_candidates:
        _add(raw, explicit)
    if explicit:
        return explicit[:8], True

    inferred: list[str] = []
    blob = text or ""
    for match in QUOTED_TERM_PATTERN.findall(blob):
        if filter_noise_quotes and NOISE_LITERAL_RE.search(match):
            continue
        _add(match, inferred)
    for match in EN_TERM_PATTERN.findall(blob):
        if match.lower() not in EN_STOPWORDS:
            _add(match, inferred)
    for seg in ZH_SPLIT_PATTERN.split(blob):
        for zh_match in ZH_TERM_PATTERN.findall(seg):
            if 2 <= len(zh_match) <= 10:
                _add(zh_match, inferred)
    return inferred[:6], False


def extract_code_anchors_from_text(text: str, answer: str | None = None) -> list[str]:
    """从题干与标准答案中提取高区分度代码锚点（如 `'\\0'`、`malloc`、`fopen`）。"""
    blob = f"{text or ''}\n{answer or ''}"
    anchors: list[str] = []
    seen: set[str] = set()
    for match in CODE_ANCHOR_RE.findall(blob):
        low = match.lower()
        if low not in seen:
            seen.add(low)
            anchors.append(low)
    return anchors
