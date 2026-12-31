"""v0.30.0 章节目录抽取、智能对齐与排序引擎。

核心约定：
1. 默认 ``reorder_by_file=False``：严格保留课程现有章节的相对顺序绝不打乱；
   新章节优先继承锚点（最近已匹配前驱/后继）的 ``parent_id`` 与 ``level``，
   并在该 ``parent_id`` 兄弟集合内按锚点位置插入（无锚点则追加至末尾）。
2. 显式 ``reorder_by_file=True``：仅在同一 ``parent_id`` 兄弟集合内按文件章节顺序重排
   ``order_index``；未在文件中出现的已有章节保留原有相对顺序排在末尾，绝不删除/退休。
3. 新建节点统一调用 ``new_identity_key()`` 生成跨同步稳定的唯一 ``identity_key``。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
import json
import logging
import re
from typing import Any, Literal
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree, INFO_CATEGORIES
from services.ingestion.identity_match import new_identity_key

logger = logging.getLogger(__name__)

_CHAPTER_HEADING_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Markdown 标题（仅 1~2 级作为章节/分组候选）
    re.compile(r"^\s*#{1,2}\s+(.+?)\s*$"),
    # 中文：第X章 / 第X节 / 第X讲 / 第X单元 / 第X篇 / 刷题X / 专题X
    re.compile(
        r"^\s*((?:第\s*[0-9一二三四五六七八九十百零两]+\s*[章节讲单元篇部]|(?:刷题|专题)\s*[0-9一二三四五六七八九十百零两]+)\s*(?:[:：、.\-\s].*)?)$"
    ),
    # 英文：Chapter N / Unit N / Module N
    re.compile(
        r"^\s*((?:Chapter|Unit|Module|Part)\s+\d+\b.*)$",
        re.IGNORECASE,
    ),
    # 中文一级序号短标题（如 "一、物理层计算题" / "三、编程题（共34题，含提交代码）"；允许末尾括号备注，排除正文逗号/句末标点）
    re.compile(
        r"^\s*([一二三四五六七八九十百]+[、.．]\s*[^。！？；;：:，,（(]{2,36}(?:[（(][^）)]{1,30}[)）])?)\s*$"
    ),
)

# 纯题型/刷题分组行（如 "一、单项选择题" / "二 填空题" / "三、计算题" / "一刷基础·单项选择题"）
_SECTION_HEADING_LINE_RE = re.compile(
    r"^\s*(?:#{1,4}\s+)?(?:[一二三四五六七八九十百]+[、.\s]+)?(.+?)\s*$"
)

_SECTION_TYPE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("select_all", re.compile(r"(?:不定项选择|多项选择|多选题?|select[\s_]*all|multi[\s_]*select)", re.IGNORECASE)),
    ("mc", re.compile(r"(?:单项选择|单选题?|选择题?|multiple[\s_]*choice|single[\s_]*choice)", re.IGNORECASE)),
    ("tf", re.compile(r"(?:判断题?|是非题?|true[\s_/]*false)", re.IGNORECASE)),
    ("fill_blank", re.compile(r"(?:填空题?|fill[\s_]*blank)", re.IGNORECASE)),
    ("calculation", re.compile(r"(?:计算题?|解答题?|证明题?|综合应用题?|应用题?|综合题?|求解题?|calculation)", re.IGNORECASE)),
    ("short_answer", re.compile(r"(?:简答题?|论述题?|问答题?|案例分析题?|分析题?|改错题?|short[\s_]*answer)", re.IGNORECASE)),
    ("coding", re.compile(r"(?:编程题?|程序设计题?|代码题?|算法题?|coding|programming)", re.IGNORECASE)),
)

_SUB_GROUP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("real_exam", re.compile(r"(?:刷真题|真题演练|历年真题|真题篇|真题)")),
    ("basic", re.compile(r"(?:一刷基础|刷基础|基础篇|基础题|夯实基础)")),
    ("advanced", re.compile(r"(?:一刷拔高|二刷|刷拔高|拔高篇|提高篇|强化篇|冲刺篇|综合提升)")),
    ("mock", re.compile(r"(?:模拟题|模拟演练|全真模拟)")),
    ("group_a", re.compile(r"(?:^|\s|[（(·\-])A\s*组(?=$|\s|[)）·\-])", re.IGNORECASE)),
    ("group_b", re.compile(r"(?:^|\s|[（(·\-])B\s*组(?=$|\s|[)）·\-])", re.IGNORECASE)),
    ("group_c", re.compile(r"(?:^|\s|[（(·\-])C\s*组(?=$|\s|[)）·\-])", re.IGNORECASE)),
    ("group_d", re.compile(r"(?:^|\s|[（(·\-])D\s*组(?=$|\s|[)）·\-])", re.IGNORECASE)),
)

ALLOWED_SUB_GROUPS: frozenset[str] = frozenset(
    {"real_exam", "basic", "advanced", "mock", "group_a", "group_b", "group_c", "group_d"}
)
ALLOWED_SECTION_TYPES: frozenset[str] = frozenset(
    {"mc", "select_all", "tf", "fill_blank", "calculation", "short_answer", "coding"}
)

_HEADING_CLASSIFY_LLM_PROMPT = """You are a precise textbook/workbook/answer-key heading classifier.
Given a JSON array of raw heading strings extracted from one or more PDF/Markdown files (questions and/or answer keys), classify EVERY heading into one of 5 kinds:

- "chapter": Real course part/chapter/section/topic heading (e.g. "第一部分 一元函数微积分学", "刷题一 函数、极限与连续", "第一节 函数", "Chapter 2 Limits"). Set "chapter" to the clean canonical title (without TOC page numbers). If it also carries a sub-group or question-type subtitle, you may also fill "sub_group" / "section_type".
- "sub_group": Practice/difficulty/set sub-group within a chapter (e.g. 刷真题/真题演练 -> "real_exam", 刷基础/一刷基础/基础篇 -> "basic", 刷拔高/强化篇/提高篇 -> "advanced", 模拟题 -> "mock", A组/B组/C组/D组 -> "group_a"/"group_b"/"group_c"/"group_d"). MUST use ONLY one of: real_exam, basic, advanced, mock, group_a, group_b, group_c, group_d.
- "section_type": Question-type divider (e.g. 单项选择题/选择题 -> "mc", 多选题/不定项选择题 -> "select_all", 判断题 -> "tf", 填空题 -> "fill_blank", 计算题/解答题/证明题/综合应用题 -> "calculation", 简答题/案例分析题/改错题/用例图改错题 -> "short_answer", 编程题/程序设计题 -> "coding"). NEVER classify question-type dividers as "chapter". MUST use ONLY one of: mc, select_all, tf, fill_blank, calculation, short_answer, coding.
- "card_meta": Practice card metadata headers (e.g. "难度: ★☆☆☆", "正确率: /36", "用时: 30分钟", "满分: 100").
- "ignore": Non-chapter decorative/editorial headings that must NEVER hijack the current chapter: book cover titles, publisher slogans, table-of-contents labels ("目录", "CONTENTS"), quick-answer headers ("答案速查"), study-tip/commentary callouts ("技巧点拨", "易错提醒", "一题多解", "要点总结", "避坑指南", "名师点拨", "考情分析", "本书特色", "特别说明"), quick-answer letter strings ("1 - 5 BBCBB"), page headers/footers.

Strict rules:
1. Return ONLY a valid JSON array of objects, one per input heading, with keys:
   {"raw": "<exact input string>", "kind": "chapter|sub_group|section_type|card_meta|ignore", "chapter": "<string or null>", "sub_group": "<enum or null>", "section_type": "<enum or null>"}
2. NEVER invent headings not present in the input. Keep "raw" EXACTLY equal to the input string.
3. No markdown fences, no commentary."""

_CARD_META_HEADING_RE = re.compile(
    r"^(?:难度|正确率|得分|用时|参考用时|满分|题量)(?:\s*[:：]|$)"
)

# 明确属于书籍装饰/栏目/速查串/分隔符的 ignore 标题（仅此类 Markdown # 行在正文中丢弃；
# 题面内嵌分步小标题如 "## 1.定义一个Person类" / "## 2.main方法" 必须保留给拆题 LLM）
_DECORATIVE_IGNORE_HEADING_RE = re.compile(
    r"^(?:目录|contents|table\s+of\s+contents|前言|序言|本书特色|特别说明|使用说明|编者按|考情分析|"
    r"答案速查|技巧点拨|易错提醒|一题多解|要点总结|避坑指南|名师点拨|特别提醒|题库|答案|必刷\d+题|"
    r"\d+\s*[-~～—]\s*\d+\s*[:：]?\s*[A-Fa-f\s]+|[*=\-_—·\s]{3,})$",
    re.IGNORECASE,
)

_NON_CHAPTER_GROUP_RE = re.compile(
    r"^(?:[一二三四五六七八九十百0-9]+[、.\s]*)?"
    r"(?:(?:一刷基础|刷基础|基础篇|基础题|夯实基础|二刷|一刷拔高|刷拔高|强化篇|提高篇|拔高篇|冲刺篇|综合提升|刷真题|真题演练|历年真题|真题篇|模拟题|模拟演练|全真模拟|专项训练|高等数学|线性代数|概率论)?[\s·\-—:：]*)?"
    r"(?:单项选择题?|多项选择题?|不定项选择题?|单选题?|多选题?|选择题?|填空题?|判断题?|计算题?|解答题?|证明题?|简答题?|综合应用题?|案例分析题?|应用题?|综合题?|论述题?|编程题?|程序设计题?|代码题?|(?:[\u4e00-\u9fff]{1,8})?改错题?|题库|习题|练习|真题|一刷基础|刷基础|基础篇|基础题|夯实基础|一刷拔高|二刷|刷拔高|拔高篇|提高篇|强化篇|冲刺篇|综合提升|刷真题|真题演练|历年真题|真题篇|模拟题|模拟演练|全真模拟|特别说明|本书特色|编者按|使用说明|考情分析)$"
    r"|^(?:难度|正确率|得分|用时|参考用时|满分|题量)(?:\s*[:：]|$)",
    re.IGNORECASE,
)

_MD_IMG_STRIP_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_ANSWER_TAG_IN_HEADING_RE = re.compile(
    r"(?:[【\[]\s*(?:参考)?答案\s*[】\]]|(?:参考)?答案\s*[:：]|Answer\s*[:：])",
    re.IGNORECASE,
)
_MULTI_LEVEL_NUM_RE = re.compile(r"^\d+\.\d+")
_SINGLE_NUM_ITEM_RE = re.compile(r"^\d{1,4}\s*[.、:：\-)]\s*(.+)$")
_PURE_CHOICE_OR_TF_RE = re.compile(
    r"^(?:[A-Fa-f](?:\s*[,，、/]\s*[A-Fa-f])*|对|错|√|×|True|False|T|F)$",
    re.IGNORECASE,
)

# 剥离目录页码尾巴，如 "…… (3)" / "...... 12" / "/(3)" / "/ (101)"
_TOC_PAGE_NUM_STRIP_RE = re.compile(
    r"(?:\s*[…\.·]{2,}\s*[（(]?\s*\d+\s*[)）]?|\s*/\s*[（(]?\s*\d+\s*[)）]?)\s*$"
)

# 剥离章节名末尾括号/破折号附带的题型副标题，如 "刷题一 函数、极限与连续（一刷基础·单项选择题）"
_CHAPTER_SUBTITLE_STRIP_RE = re.compile(
    r"(?:[（(][^）)]*(?:单选|多选|选择|填空|判断|计算|解答|证明|简答|一刷|拔高|刷真题|题库)[^）)]*[）)]"
    r"|\s*[-—·:]\s*(?:[一二三四五六七八九十]+[、.\s]*)?(?:单选|多选|选择|填空|判断|计算|解答|证明|简答|一刷|拔高).*)$",
    re.IGNORECASE,
)

# 剥离章节名末尾括号里的题量统计或作业整理备注，如 "物理层与数据通信基础（13题）" / "网络层 (共16道)"
_CHAPTER_COUNT_SUFFIX_RE = re.compile(
    r"\s*[（(]\s*(?:共\s*)?\d+\s*(?:道|题|小题|问)(?:[^）)]{0,20})?[)）]\s*$"
    r"|\s*(?:共\s*)?\d+\s*(?:道|题)\s*(?:整理与解析|汇总|解析|练习)?\s*$"
)

_PREFIX_STRIP_RE = re.compile(
    r"^(?:#{1,6}\s*|"
    r"第\s*[0-9一二三四五六七八九十百零两]+\s*(?:部分|单元|[章讲篇部节])\s*[:：、.\-\s]*|"
    r"(?:刷题|专题)\s*[0-9一二三四五六七八九十百零两]+\s*[:：、.\-\s]*|"
    r"[一二三四五六七八九十百]+\s*[、.．]\s*|"
    r"(?:chapter|unit|module|part|section)\s*\d+\s*[:：.\-\s]*|"
    r"\d+(?:\.\d+)*\s*[.、:：\-]\s*)",
    re.IGNORECASE,
)

# 章节层级权重识别正则（tier 0: 部分/篇/Part < tier 1: 章/刷题/专题/单元/Chapter/Unit/中文一级序号 < tier 2: 节/Section/X.Y）
_TIER0_PART_RE = re.compile(
    r"^(?:第\s*[0-9一二三四五六七八九十百零两]+\s*(?:部分|篇|部)\b|part\s+\d+\b)",
    re.IGNORECASE,
)
_TIER1_CHAPTER_RE = re.compile(
    r"^(?:第\s*[0-9一二三四五六七八九十百零两]+\s*(?:章|单元|讲)\b|(?:刷题|专题)\s*[0-9一二三四五六七八九十百零两]+\b|[一二三四五六七八九十百]+\s*[、.．]|(?:chapter|unit|module)\s+\d+\b)",
    re.IGNORECASE,
)
_TIER2_SECTION_RE = re.compile(
    r"^(?:第\s*[0-9一二三四五六七八九十百零两]+\s*节\b|section\s+\d+\b|\d+\.\d+\b)",
    re.IGNORECASE,
)

_CHAPTER_TREE_LLM_PROMPT = """You are a precise textbook/workbook table-of-contents cleaner and tree builder.
Given a JSON array of raw heading candidates extracted from one or more uploaded study files (PDF/DOCX/Markdown), return a clean hierarchical chapter tree as a JSON array.

Strict rules:
1. REMOVE non-chapter noise: book cover titles (e.g. "福建省专升本 必刷2000题 高等数学"), file/homework wrapper titles (e.g. "计算机网络（作业9）100题整理与解析", "期末复习题库汇总"), publisher slogans, preface/instructions, page headers/footers, and pure question-type labels. NEVER use a filename/homework wrapper as a top-level parent node.
2. MERGE duplicates, broken fragments, and cross-file synonym chapters:
   - Strip trailing question-count annotations (e.g. "（13题）", "(10题)", "（共16题）") and redundant question-type suffixes (e.g. "物理层计算题" + "物理层与数据通信基础（13题）" + "物理层与数据通信基础（11题）" -> ONE canonical chapter "物理层与数据通信基础").
   - Put ALL merged raw candidate titles from input (including the uncleaned count/type variants) into that item's "aliases" array so every question can still map back to its canonical chapter.
3. Organize kept chapters into a clean 1-to-3 level hierarchy (e.g. Part -> Chapter -> Section, or Chapter -> Section):
   - Every item MUST have:
     - "title": string (clean canonical chapter/section title; NEVER invent unrelated chapters not present in the input)
     - "parent_title": string or null (MUST be null for top-level items, or EXACTLY match the "title" of an EARLIER item in the output array)
     - "aliases": array of strings (optional; any raw candidate titles from input that were merged or normalized into this item)
4. Preserve the original pedagogical order. Different chapters MAY share the same section title (e.g. "第一节 基本概念" under Chapter 1 and Chapter 2) as long as they point to their respective "parent_title".
5. Output ONLY a valid JSON array of objects. No markdown fences, no commentary."""

_IGNORED_CHAPTER_TITLES = frozenset(
    {
        "目录",
        "前言",
        "序言",
        "致谢",
        "附录",
        "参考文献",
        "参考答案",
        "答案",
        "答案解析",
        "答案与解析",
        "习题答案",
        "contents",
        "table of contents",
        "preface",
        "appendix",
        "references",
        "answer key",
        "answers",
        "solutions",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


@dataclass(frozen=True)
class ExtractedChapter:
    """从导入文本中抽取出的章节条目及其字符偏移范围。"""

    title: str
    normalized_key: str
    start_offset: int
    end_offset: int


@dataclass(frozen=True)
class SectionSpan:
    """整本连续 Markdown 切分出的语义块（携带所属章节、练习子分组与当前题型分组）。"""

    chapter_title: str | None
    section_type: str | None
    start_offset: int
    end_offset: int
    text: str
    sub_group: str | None = None


def detect_section_sub_group(heading: str) -> str | None:
    """从标题文本中识别练习子分组（real_exam / basic / advanced / mock）。"""
    cleaned = (heading or "").strip()
    if not cleaned or len(cleaned) > 80:
        return None
    for sg, pat in _SUB_GROUP_PATTERNS:
        if pat.search(cleaned):
            return sg
    return None


def _is_numbered_item_or_answer_heading(raw_h: str) -> bool:
    """判断 Markdown `#`/`##` 后的内容是否为被误标成标题的题目/答案行（如 `1. [答案] A`）。

    显式放行多级章节编号（`1.1 函数`）与普通短章节标题（`1. 极限的定义`），避免误杀合法目录。
    """
    s = (raw_h or "").strip()
    if not s:
        return False
    if _ANSWER_TAG_IN_HEADING_RE.search(s):
        return True
    if _MULTI_LEVEL_NUM_RE.match(s):
        return False
    m = _SINGLE_NUM_ITEM_RE.match(s)
    if not m:
        return False
    rest = m.group(1).strip()
    if not rest:
        return True
    if _PURE_CHOICE_OR_TF_RE.match(rest):
        return True
    if "$" in rest or "\\" in rest:
        return True
    if re.search(r"_{2,}|（[\s\u3000]*）|\([\s\u3000]*\)", rest):
        return True
    if len(rest) >= 18 and re.search(r"[?？。，,；;]", rest):
        return True
    return False


def _has_substantive_content(buf_lines: list[str]) -> bool:
    """判断缓冲区是否已包含实质题目正文（剥离空行与 Markdown 图片后判定）。"""
    if not buf_lines:
        return False
    cleaned = _MD_IMG_STRIP_RE.sub("", "".join(buf_lines)).strip()
    if not cleaned:
        return False
    if len(cleaned) >= 8:
        return True
    return bool(re.search(r"(?:^|\n)\s*\d{1,4}\s*[.、:：)]", cleaned))


def detect_section_question_type(heading: str) -> str | None:
    """从标题文本中识别规范题型分组（mc / select_all / tf / fill_blank / calculation / short_answer）。"""
    cleaned = (heading or "").strip()
    if not cleaned or len(cleaned) > 80:
        return None
    for qtype, pat in _SECTION_TYPE_PATTERNS:
        if pat.search(cleaned):
            return qtype
    return None


def is_question_type_group_heading(heading: str) -> bool:
    """判断标题是否为纯题型/刷题分组标题（不应作为课程章节建树）。"""
    cleaned = re.sub(r"^[#*\s]+", "", (heading or "").strip())
    if not cleaned:
        return True
    # 剥离末尾括号里的题量/备注（如 "一、单选题（共154题）" / "三、编程题（共34题，含提交代码）"）
    cleaned_no_note = re.sub(r"\s*[（(][^）)]{1,30}[)）]\s*$", "", cleaned).strip()
    if _NON_CHAPTER_GROUP_RE.match(cleaned) or (cleaned_no_note and _NON_CHAPTER_GROUP_RE.match(cleaned_no_note)):
        return True
    # 去掉前缀编号后若仅为题型关键词则视为题型分组
    stripped = _PREFIX_STRIP_RE.sub("", cleaned_no_note or cleaned).strip()
    if stripped and _NON_CHAPTER_GROUP_RE.match(stripped):
        return True
    return False


def clean_chapter_title(raw_title: str) -> str:
    """清洗章节标题：去掉视觉强调标签、目录页码（含 …… (3) 与 /(3)）、末尾题量括号及题型/刷题副标题。"""
    cleaned = re.sub(r"</?mark>", "", str(raw_title or ""), flags=re.IGNORECASE).strip()
    cleaned = _TOC_PAGE_NUM_STRIP_RE.sub("", cleaned).strip()
    cleaned = _CHAPTER_SUBTITLE_STRIP_RE.sub("", cleaned).strip()
    cleaned = _CHAPTER_COUNT_SUFFIX_RE.sub("", cleaned).strip()
    cleaned = _TOC_PAGE_NUM_STRIP_RE.sub("", cleaned).strip()
    return cleaned.strip(" -—·:：/")


def normalize_chapter_key(title: str) -> str:
    """去除章节编号前缀、末尾题量备注与空白标点，提取用于匹配的核心标题键。"""
    cleaned = (title or "").strip()
    cleaned = re.sub(r"\s*\.{2,}\s*\d+\s*$", "", cleaned)  # 去掉目录页码 "...... 12"
    cleaned = _CHAPTER_COUNT_SUFFIX_RE.sub("", cleaned).strip()
    cleaned = _PREFIX_STRIP_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"[\s\-_—:：,，.。()（）\[\]【】《》\"'`]+", "", cleaned).lower()
    return cleaned


def _chapter_tokens(title: str) -> set[str]:
    key = normalize_chapter_key(title)
    if not key:
        return set()
    return set(_TOKEN_RE.findall(key))


def chapter_similarity(title_a: str, title_b: str) -> float:
    """计算两个章节标题的相似度（0.0 ~ 1.0）。"""
    key_a = normalize_chapter_key(title_a)
    key_b = normalize_chapter_key(title_b)
    if not key_a or not key_b:
        return 0.0
    if key_a == key_b:
        return 1.0
    if len(key_a) >= 3 and len(key_b) >= 3 and (key_a in key_b or key_b in key_a):
        shorter = min(len(key_a), len(key_b))
        longer = max(len(key_a), len(key_b))
        # 子串高分捷径要求短键 >= 3 字且覆盖较长标题至少 45%，
        # 彻底阻断 2 字高频词（"函数" vs "复合函数"/"隐函数..."）与低覆盖率短词跨章误匹配
        if (shorter / longer) >= 0.45:
            return round(0.7 + 0.25 * (shorter / longer), 3)
    tok_a = _chapter_tokens(title_a)
    tok_b = _chapter_tokens(title_b)
    if not tok_a or not tok_b:
        return 0.0
    inter = len(tok_a & tok_b)
    union = len(tok_a | tok_b)
    return round(inter / union, 3) if union else 0.0


@dataclass(frozen=True)
class HeadingDecision:
    """单个候选标题的结构化分类结果（支持复合标题多维度信息）。"""

    kind: Literal["chapter", "sub_group", "section_type", "card_meta", "ignore"]
    chapter: str | None = None
    sub_group: str | None = None
    section_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "chapter": self.chapter,
            "sub_group": self.sub_group,
            "section_type": self.section_type,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HeadingDecision":
        kind_raw = str(data.get("kind") or "ignore").strip().lower()
        if kind_raw not in {"chapter", "sub_group", "section_type", "card_meta", "ignore"}:
            kind_raw = "ignore"
        return cls(
            kind=kind_raw,  # type: ignore[arg-type]
            chapter=data.get("chapter"),
            sub_group=data.get("sub_group"),
            section_type=data.get("section_type"),
        )


@dataclass(frozen=True)
class HeadingClassification:
    """LLM 统一标题分类表（三级索引隔离复合标题与纯章节标题，防止跨标题污染）。"""

    exact_decisions: dict[str, HeadingDecision]
    cleaned_decisions: dict[str, HeadingDecision]
    chapter_by_norm_key: dict[str, HeadingDecision]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exact_decisions": {k: v.to_dict() for k, v in self.exact_decisions.items()},
            "cleaned_decisions": {k: v.to_dict() for k, v in self.cleaned_decisions.items()},
            "chapter_by_norm_key": {k: v.to_dict() for k, v in self.chapter_by_norm_key.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HeadingClassification":
        return cls(
            exact_decisions={
                str(k): HeadingDecision.from_dict(v)
                for k, v in (data.get("exact_decisions") or {}).items()
                if isinstance(v, dict)
            },
            cleaned_decisions={
                str(k): HeadingDecision.from_dict(v)
                for k, v in (data.get("cleaned_decisions") or {}).items()
                if isinstance(v, dict)
            },
            chapter_by_norm_key={
                str(k): HeadingDecision.from_dict(v)
                for k, v in (data.get("chapter_by_norm_key") or {}).items()
                if isinstance(v, dict)
            },
        )

    def lookup(self, raw_h: str) -> HeadingDecision | None:
        key = (raw_h or "").strip()
        if not key:
            return None
        # 1. 精确原串命中（保留完整复合维度）
        hit = self.exact_decisions.get(key)
        if hit is not None:
            return hit
        # 2. 次级清洗串命中（仅存纯判定，按当前 raw_h 实时补齐次维度）
        cleaned = clean_chapter_title(key)
        if cleaned:
            c_hit = self.cleaned_decisions.get(cleaned)
            if c_hit is not None:
                return _enrich_pure_decision(c_hit, key)
            # 3. 归一化章节键兜底（仅 kind=="chapter"，绝不覆盖精确 ignore/sub_group）
            nk = normalize_chapter_key(cleaned)
            if nk:
                n_hit = self.chapter_by_norm_key.get(nk)
                if n_hit is not None:
                    return _enrich_pure_decision(n_hit, key)
        return None


def _enrich_pure_decision(dec: HeadingDecision, current_raw_h: str) -> HeadingDecision:
    """对次级/归一化兜底命中的纯判定，仅基于当前 raw_h 实时补齐 sub_group 与 section_type。"""
    if dec.kind in {"ignore", "card_meta"}:
        return dec
    sg = dec.sub_group or detect_section_sub_group(current_raw_h)
    st = dec.section_type or detect_section_question_type(current_raw_h)
    if sg == dec.sub_group and st == dec.section_type:
        return dec
    return HeadingDecision(kind=dec.kind, chapter=dec.chapter, sub_group=sg, section_type=st)


def collect_raw_headings(text: str) -> list[str]:
    """收集文档中全部候选标题（剥离 Markdown `#`/`##` 前缀，口径与 `extract_section_spans` 一致）。"""
    if not text or not text.strip():
        return []
    seen: set[str] = set()
    out: list[str] = []
    for line in text.splitlines():
        stripped = re.sub(r"</?mark>", "", line, flags=re.IGNORECASE).strip()
        if not (2 <= len(stripped) <= 100) or stripped.endswith(("?", "？")) or "A." in stripped or "A、" in stripped:
            continue
        candidate: str | None = None
        for pat_idx, pat in enumerate(_CHAPTER_HEADING_PATTERNS):
            m = pat.match(stripped)
            if m:
                raw_h = m.group(1).strip()
                if pat_idx == 0 and _is_numbered_item_or_answer_heading(raw_h):
                    candidate = None
                    break
                candidate = raw_h
                break
        if candidate is None and is_question_type_group_heading(stripped):
            candidate = stripped
        if candidate and candidate not in seen:
            seen.add(candidate)
            out.append(candidate)
    return out


async def classify_headings_with_llm(
    headings: list[str],
    *,
    timeout_seconds: float = 90.0,
    batch_size: int = 80,
    raise_on_llm_unavailable: bool = False,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> HeadingClassification | None:
    """调用轻量 fast LLM 统一分类跨文件候选标题，构建白名单分类表。

    未配置 LLM、mock client、超时、异常或返回无效 JSON 时返回 ``None``，调用方自动降级至规则模式。
    """
    unique_headings: list[str] = []
    seen_in: set[str] = set()
    for h in headings:
        s = str(h or "").strip()
        if s and s not in seen_in:
            seen_in.add(s)
            unique_headings.append(s)
    unique_headings = unique_headings[:600]
    if not unique_headings:
        return None

    try:
        from services.llm.router import get_llm_client

        client = get_llm_client("fast")
        if (
            getattr(client, "provider_name", None) == "mock"
            or client.__class__.__name__.startswith("Mock")
        ):
            return None
    except Exception as exc:
        if raise_on_llm_unavailable:
            from libs.exceptions import LLMUnavailableError

            raise LLMUnavailableError(f"LLM heading classifier unavailable: {exc}") from exc
        return None

    from config import resolve_import_llm_concurrency
    from libs.text_utils import parse_llm_json

    exact_decisions: dict[str, HeadingDecision] = {}
    cleaned_decisions: dict[str, HeadingDecision] = {}
    chapter_by_norm_key: dict[str, HeadingDecision] = {}

    effective_batch = max(20, min(batch_size, 100))
    batches = [
        unique_headings[start : start + effective_batch]
        for start in range(0, len(unique_headings), effective_batch)
    ]
    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )

    async def _classify_batch(batch_idx: int, batch: list[str]) -> tuple[int, Any, Exception | None]:
        from services.llm.errors import is_fatal_llm_error

        parsed_val: Any = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                async with sem:
                    raw, _ = await asyncio.wait_for(
                        client.extract(
                            _HEADING_CLASSIFY_LLM_PROMPT,
                            json.dumps(batch, ensure_ascii=False),
                        ),
                        timeout=timeout_seconds,
                    )
                parsed_val = parse_llm_json(raw) if isinstance(raw, str) else None
                if isinstance(parsed_val, dict):
                    for key in ("headings", "items", "results", "classifications"):
                        if isinstance(parsed_val.get(key), list):
                            parsed_val = parsed_val[key]
                            break
                last_exc = None
                break
            except Exception as exc:
                fatal, fatal_msg = is_fatal_llm_error(exc, client)
                if fatal:
                    from libs.exceptions import LLMUnavailableError

                    raise LLMUnavailableError(fatal_msg) from exc
                last_exc = exc
                if attempt == 0:
                    logger.warning(
                        "LLM heading classification batch %d attempt 1 failed (%s), retrying",
                        batch_idx + 1,
                        type(exc).__name__,
                    )
        return batch_idx, parsed_val, last_exc

    tasks = [asyncio.create_task(_classify_batch(bi, b)) for bi, b in enumerate(batches)]
    try:
        batch_outcomes = await asyncio.gather(*tasks)
    except Exception as exc:
        from libs.exceptions import LLMUnavailableError

        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if isinstance(exc, LLMUnavailableError) and not raise_on_llm_unavailable:
            logger.warning("LLM heading classification aborted on fatal error: %s", exc)
            return None
        raise
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    for _batch_idx, parsed, last_exc in sorted(batch_outcomes, key=lambda item: item[0]):
        if last_exc is not None:
            logger.warning(
                "LLM heading classification failed (%s), falling back to rules",
                type(last_exc).__name__,
            )
            if raise_on_llm_unavailable:
                from libs.exceptions import LLMUnavailableError

                raise LLMUnavailableError(
                    f"LLM heading classification failed ({type(last_exc).__name__})."
                ) from last_exc
            return None
        if not isinstance(parsed, list):
            continue

        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            raw_h = str(entry.get("raw") or "").strip()
            if not raw_h:
                continue
            kind = str(entry.get("kind") or "").strip().lower()
            if kind not in {"chapter", "sub_group", "section_type", "card_meta", "ignore"}:
                continue

            raw_sg = str(entry.get("sub_group") or "").strip().lower() or None
            sg = raw_sg if raw_sg in ALLOWED_SUB_GROUPS else detect_section_sub_group(raw_h)

            raw_st = str(entry.get("section_type") or "").strip().lower() or None
            if raw_st == "free_response":
                raw_st = "calculation"
            st = raw_st if raw_st in ALLOWED_SECTION_TYPES else detect_section_question_type(raw_h)

            chapter_val: str | None = None
            if kind == "chapter":
                cand_ch = clean_chapter_title(str(entry.get("chapter") or raw_h))
                nk = normalize_chapter_key(cand_ch)
                if not cand_ch or not nk or nk in _IGNORED_CHAPTER_TITLES:
                    kind = "ignore"
                    sg = None
                    st = None
                else:
                    chapter_val = cand_ch
            elif kind == "sub_group":
                if not sg:
                    kind = "ignore"
                    st = None
            elif kind == "section_type":
                if not st:
                    kind = "ignore"
                    sg = None
            elif kind in {"card_meta", "ignore"}:
                sg = None
                st = None

            dec = HeadingDecision(
                kind=kind,  # type: ignore[arg-type]
                chapter=chapter_val,
                sub_group=sg,
                section_type=st,
            )
            exact_decisions[raw_h] = dec

            # 次级索引仅存剥离了复合维度的纯判定，防止复合标题污染纯章节标题
            pure_dec = HeadingDecision(
                kind=kind,  # type: ignore[arg-type]
                chapter=chapter_val,
                sub_group=None,
                section_type=None,
            )
            cleaned = clean_chapter_title(raw_h)
            if cleaned:
                cleaned_decisions.setdefault(cleaned, pure_dec)
            if kind == "chapter" and chapter_val:
                nk = normalize_chapter_key(chapter_val)
                if nk:
                    chapter_by_norm_key.setdefault(nk, pure_dec)

    if not exact_decisions:
        return None
    return HeadingClassification(
        exact_decisions=exact_decisions,
        cleaned_decisions=cleaned_decisions,
        chapter_by_norm_key=chapter_by_norm_key,
    )


def extract_chapters_from_text(
    text: str,
    *,
    heading_map: HeadingClassification | None = None,
) -> list[ExtractedChapter]:
    """从纯文本/Markdown 中抽取真正的课程章节目录标题及其文本范围（支持 LLM 白名单分类与规则兜底）。"""
    if not text or not text.strip():
        return []

    raw_hits: list[tuple[str, str, int]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = re.sub(r"</?mark>", "", line, flags=re.IGNORECASE).strip()
        if 2 <= len(stripped) <= 100:
            matched_title: str | None = None
            for pat_idx, pat in enumerate(_CHAPTER_HEADING_PATTERNS):
                m = pat.match(stripped)
                if m:
                    raw_h = m.group(1).strip()
                    if pat_idx == 0 and _is_numbered_item_or_answer_heading(raw_h):
                        break
                    if heading_map is not None:
                        dec = heading_map.lookup(raw_h)
                        if dec is not None:
                            if dec.kind == "chapter" and dec.chapter:
                                matched_title = dec.chapter
                            break
                    candidate = clean_chapter_title(raw_h)
                    if not candidate or candidate.endswith(("?", "？")) or "A." in candidate or "A、" in candidate:
                        break
                    if is_question_type_group_heading(candidate):
                        break
                    matched_title = candidate
                    break
            if matched_title:
                norm_key = normalize_chapter_key(matched_title)
                if norm_key and norm_key not in _IGNORED_CHAPTER_TITLES:
                    raw_hits.append((matched_title, norm_key, offset))
        offset += len(line)

    if not raw_hits:
        return []

    chapters: list[ExtractedChapter] = []
    for idx, (title, norm_key, start) in enumerate(raw_hits):
        end = raw_hits[idx + 1][2] if idx + 1 < len(raw_hits) else len(text)
        chapters.append(
            ExtractedChapter(
                title=title,
                normalized_key=norm_key,
                start_offset=start,
                end_offset=end,
            )
        )
    return chapters


def extract_section_spans(
    text: str,
    *,
    heading_map: HeadingClassification | None = None,
) -> list[SectionSpan]:
    """将整本连续 Markdown 按章节标题、子分组与题型分组切分为语义块列表。

    当传入 ``heading_map`` 时按 LLM 白名单驱动，非章节装饰栏目（如答案速查、技巧点拨、避坑指南等）
    绝不会劫持 ``current_chapter`` 或重置 ``current_sub_group``；``unknown`` 条目回退确定性规则。
    """
    if not text or not text.strip():
        return []

    spans: list[SectionSpan] = []
    current_chapter: str | None = None
    current_section_type: str | None = None
    current_sub_group: str | None = None
    buf_lines: list[str] = []
    block_start = 0
    offset = 0

    def _flush(end_pos: int) -> None:
        nonlocal buf_lines, block_start
        body = "".join(buf_lines).strip()
        if body:
            spans.append(
                SectionSpan(
                    chapter_title=current_chapter,
                    section_type=current_section_type,
                    start_offset=block_start,
                    end_offset=end_pos,
                    text=body,
                    sub_group=current_sub_group,
                )
            )
        buf_lines = []
        block_start = end_pos

    def _handle_group_heading(raw_h: str, pos: int) -> None:
        nonlocal current_section_type, current_sub_group
        sub_grp = detect_section_sub_group(raw_h)
        qtype = detect_section_question_type(raw_h)
        if sub_grp or qtype:
            _flush(pos)
            if sub_grp:
                current_sub_group = sub_grp
                if not qtype:
                    current_section_type = None
            if qtype:
                current_section_type = qtype
        elif _CARD_META_HEADING_RE.match(raw_h.strip()) and _has_substantive_content(buf_lines):
            # 上一组已有实质正文后再次遇到“难度/正确率”卡片头，说明 OCR 漏掉了新一组标题，重置分组避免串组
            _flush(pos)
            current_sub_group = None
            current_section_type = None

    def _apply_decision(dec: HeadingDecision, pos: int, *, is_md_heading: bool, raw_h: str = "") -> bool:
        """应用白名单分类决策，返回该行是否作为标题边界消费（不写入 buf_lines）。"""
        nonlocal current_chapter, current_sub_group, current_section_type
        if dec.kind == "chapter" and dec.chapter:
            _flush(pos)
            current_chapter = dec.chapter
            current_sub_group = dec.sub_group
            current_section_type = dec.section_type
            return True
        if dec.kind == "sub_group":
            _flush(pos)
            if dec.sub_group:
                current_sub_group = dec.sub_group
            current_section_type = dec.section_type
            return True
        if dec.kind == "section_type":
            _flush(pos)
            if dec.sub_group:
                current_sub_group = dec.sub_group
            if dec.section_type:
                current_section_type = dec.section_type
            return True
        if dec.kind == "card_meta":
            if _has_substantive_content(buf_lines):
                _flush(pos)
                current_sub_group = None
                current_section_type = None
            return True
        # dec.kind == "ignore"：仅丢弃文档开头尚未进入正文的封面标题，以及明确的装饰/栏目/速查串；
        # 题面内嵌分步小标题（如 "## 1.定义一个Person类" / "## 2.main方法"）必须保留在正文中不被误吞。
        if not is_md_heading:
            return False
        at_doc_preamble = (
            current_chapter is None
            and current_section_type is None
            and not _has_substantive_content(buf_lines)
        )
        if at_doc_preamble or _DECORATIVE_IGNORE_HEADING_RE.match((raw_h or "").strip()):
            return True
        return False

    for line in text.splitlines(keepends=True):
        stripped = re.sub(r"</?mark>", "", line, flags=re.IGNORECASE).strip()
        line_len = len(line)
        is_heading_boundary = False

        if 2 <= len(stripped) <= 100 and not stripped.endswith(("?", "？")) and "A." not in stripped and "A、" not in stripped:
            matched_pattern = False
            # 1) 检查是否为章节/Markdown 标题
            for pat_idx, pat in enumerate(_CHAPTER_HEADING_PATTERNS):
                m = pat.match(stripped)
                if m:
                    matched_pattern = True
                    raw_h = m.group(1).strip()
                    is_md_heading = pat_idx == 0
                    if is_md_heading and _is_numbered_item_or_answer_heading(raw_h):
                        break
                    if heading_map is not None:
                        dec = heading_map.lookup(raw_h)
                        if dec is not None:
                            is_heading_boundary = _apply_decision(
                                dec,
                                offset,
                                is_md_heading=is_md_heading,
                                raw_h=raw_h,
                            )
                            break
                    # heading_map 为 None 或 dec 为 None（unknown）时回退确定性规则
                    if is_question_type_group_heading(raw_h):
                        _handle_group_heading(raw_h, offset)
                        is_heading_boundary = True
                        break
                    qtype_in_h = detect_section_question_type(raw_h)
                    sub_grp_in_h = detect_section_sub_group(raw_h)
                    cleaned_ch = clean_chapter_title(raw_h)
                    norm_key = normalize_chapter_key(cleaned_ch)
                    if cleaned_ch and norm_key and norm_key not in _IGNORED_CHAPTER_TITLES:
                        _flush(offset)
                        current_chapter = cleaned_ch
                        current_sub_group = sub_grp_in_h
                        current_section_type = qtype_in_h  # 章节行若自带题型副标题则继承，否则重置
                        is_heading_boundary = True
                    break

            # 2) 非 Markdown/章节正则命中的独立题型/子分组/卡片元信息行
            if not matched_pattern and not is_heading_boundary:
                if heading_map is not None:
                    dec2 = heading_map.lookup(stripped)
                    if dec2 is not None:
                        is_heading_boundary = _apply_decision(
                            dec2,
                            offset,
                            is_md_heading=False,
                            raw_h=stripped,
                        )
                    elif is_question_type_group_heading(stripped):
                        _handle_group_heading(stripped, offset)
                        is_heading_boundary = True
                elif is_question_type_group_heading(stripped):
                    _handle_group_heading(stripped, offset)
                    is_heading_boundary = True

        if is_heading_boundary:
            if not buf_lines:
                block_start = offset + line_len
        else:
            buf_lines.append(line)
        offset += line_len

    _flush(offset)
    return spans


def deduplicate_file_chapters(chapters: list[ExtractedChapter]) -> list[str]:
    """按出现顺序去重章节标题（基于 normalized_key）。"""
    seen: set[str] = set()
    out: list[str] = []
    for ch in chapters:
        if ch.normalized_key in seen:
            continue
        seen.add(ch.normalized_key)
        out.append(ch.title)
    return out


def _pick_default_parent_and_level(
    existing_nodes: list[CourseContentTree],
) -> tuple[uuid.UUID | None, int]:
    """确定无匹配锚点时新章节应挂载的 (parent_id, level)。"""
    eligible = [
        n
        for n in existing_nodes
        if n.retired_at is None and (n.content_category or "") not in INFO_CATEGORIES
    ]
    if not eligible:
        return None, 0
    # 优先选择章节层（level == 1 优先于 level == 0，因为常见结构为 root(0)->chapter(1)）
    level1 = [n for n in eligible if n.level == 1]
    pool = level1 if level1 else [n for n in eligible if n.level == 0] or eligible
    parent_counts = Counter(n.parent_id for n in pool)
    best_parent = parent_counts.most_common(1)[0][0]
    sample_level = next((n.level for n in pool if n.parent_id == best_parent), 0)
    return best_parent, sample_level


def _detect_heading_tier(title: str) -> int | None:
    """识别标题的语义层级权重：0=部分/篇，1=章/刷题/专题/单元，2=节/X.Y，None=未明确。"""
    s = (title or "").strip()
    if not s:
        return None
    if _TIER0_PART_RE.match(s):
        return 0
    if _TIER1_CHAPTER_RE.match(s):
        return 1
    if _TIER2_SECTION_RE.match(s):
        return 2
    return None


def infer_chapter_hierarchy_by_rules(titles: list[str]) -> list[dict[str, Any]]:
    """无 LLM 或 LLM 异常时的确定性章节层级推导：按部/章/节权重构建最多 3 级（0/1/2）树结构。"""
    cleaned_pairs: list[tuple[str, str]] = []
    for raw in titles:
        raw_s = str(raw or "").strip()
        t = clean_chapter_title(raw_s)
        if not t or is_question_type_group_heading(t):
            continue
        k = normalize_chapter_key(t)
        if not k or k in _IGNORED_CHAPTER_TITLES:
            continue
        cleaned_pairs.append((raw_s, t))

    if not cleaned_pairs:
        return []

    # 按栈维护当前祖先链 [(tier, title, level)]
    stack: list[tuple[int, str, int]] = []
    nodes: list[dict[str, Any]] = []
    node_by_parent_key: dict[tuple[str | None, str], dict[str, Any]] = {}

    for raw_s, t in cleaned_pairs:
        tier = _detect_heading_tier(t)
        if tier is None:
            # 未标明层级的普通标题：若当前已有栈，默认与最浅一层同级（作为顶层）
            stack.clear()
            parent_title = None
            level = 0
        else:
            while stack and stack[-1][0] >= tier:
                stack.pop()
            if stack:
                parent_title = stack[-1][1]
                level = min(stack[-1][2] + 1, 2)
            else:
                parent_title = None
                level = 0
            stack.append((tier, t, level))

        nk = normalize_chapter_key(t)
        dedupe_sig = (parent_title, nk)
        existing_node = node_by_parent_key.get(dedupe_sig)
        if existing_node is not None:
            aliases = existing_node["aliases"]
            for cand_alias in (raw_s, t):
                if cand_alias and cand_alias != existing_node["title"] and cand_alias not in aliases:
                    aliases.append(cand_alias)
            continue

        init_aliases: list[str] = []
        if raw_s and raw_s != t:
            init_aliases.append(raw_s)
        node_entry = {
            "title": t,
            "level": level,
            "parent_title": parent_title,
            "aliases": init_aliases,
        }
        node_by_parent_key[dedupe_sig] = node_entry
        nodes.append(node_entry)
    return nodes


async def clean_and_structure_chapters_with_llm(
    titles: list[str],
    *,
    timeout_seconds: float = 30.0,
    raise_on_llm_unavailable: bool = False,
) -> list[dict[str, Any]]:
    """调用轻量 fast LLM 清洗候选章节（去书名/合并换行碎片）并构建 0..2 级树结构。

    当未配置 LLM、mock client、超时、异常或返回非法/空 JSON 时，静默降级至规则层级推导。
    """
    candidates = [str(t).strip() for t in titles if str(t or "").strip()][:200]
    if not candidates:
        return []

    try:
        from services.llm.router import get_llm_client

        client = get_llm_client("fast")
        if (
            getattr(client, "provider_name", None) == "mock"
            or client.__class__.__name__.startswith("Mock")
        ):
            return infer_chapter_hierarchy_by_rules(candidates)
    except Exception as exc:
        if raise_on_llm_unavailable:
            from libs.exceptions import LLMUnavailableError

            raise LLMUnavailableError(f"LLM chapter structuring unavailable: {exc}") from exc
        return infer_chapter_hierarchy_by_rules(candidates)

    from libs.text_utils import parse_llm_json

    try:
        raw, _ = await asyncio.wait_for(
            client.extract(
                _CHAPTER_TREE_LLM_PROMPT,
                json.dumps(candidates, ensure_ascii=False),
            ),
            timeout=timeout_seconds,
        )
        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
        if isinstance(parsed, dict):
            for key in ("chapters", "items", "nodes", "tree"):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
        if not isinstance(parsed, list):
            return infer_chapter_hierarchy_by_rules(candidates)
    except Exception as exc:
        logger.warning("LLM chapter tree structuring failed (%s), falling back to rules", type(exc).__name__)
        if raise_on_llm_unavailable:
            from libs.exceptions import LLMUnavailableError

            raise LLMUnavailableError(
                f"LLM chapter structuring failed ({type(exc).__name__})."
            ) from exc
        return infer_chapter_hierarchy_by_rules(candidates)

    # 后置强校验：仅允许指向前序已接受节点（天然无环），按 (parent_title, norm_key) 去重并合并 aliases，level 封顶 2
    accepted: list[dict[str, Any]] = []
    accepted_level_by_title: dict[str, int] = {}
    accepted_by_parent_key: dict[tuple[str | None, str], dict[str, Any]] = {}

    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        raw_entry_title = str(entry.get("title") or "").strip()
        title = clean_chapter_title(raw_entry_title)
        if not title or is_question_type_group_heading(title):
            continue
        nk = normalize_chapter_key(title)
        if not nk or nk in _IGNORED_CHAPTER_TITLES:
            continue

        raw_parent = entry.get("parent_title")
        parent_title = clean_chapter_title(str(raw_parent)) if raw_parent else None
        if parent_title and parent_title in accepted_level_by_title:
            level = min(accepted_level_by_title[parent_title] + 1, 2)
        else:
            parent_title = None
            level = 0

        raw_aliases = entry.get("aliases")
        aliases: list[str] = []
        if raw_entry_title and raw_entry_title != title:
            aliases.append(raw_entry_title)
        if isinstance(raw_aliases, list):
            for a in raw_aliases:
                a_str = str(a or "").strip()
                if a_str and a_str != title and a_str not in aliases:
                    aliases.append(a_str)

        dedupe_sig = (parent_title, nk)
        existing_entry = accepted_by_parent_key.get(dedupe_sig)
        if existing_entry is not None:
            target_aliases = existing_entry["aliases"]
            for cand in [raw_entry_title, title, *aliases]:
                if cand and cand != existing_entry["title"] and cand not in target_aliases:
                    target_aliases.append(cand)
            continue

        node_obj = {
            "title": title,
            "level": level,
            "parent_title": parent_title,
            "aliases": aliases,
        }
        accepted_by_parent_key[dedupe_sig] = node_obj
        accepted.append(node_obj)
        # 若同名节点多次出现（不同父节点下），保留首次出现的层级映射供后续子节点引用
        accepted_level_by_title.setdefault(title, level)

    if not accepted:
        return infer_chapter_hierarchy_by_rules(candidates)
    return accepted


_LLM_CHAPTER_ALIGN_PROMPT = """You are aligning extracted chapter/section headings from an uploaded study file to an existing course outline tree.

Rules:
1. Match a file chapter to an existing course node ONLY when they genuinely refer to the same teaching topic/chapter (e.g. "第5章 运输层" <-> "TCP/UDP与传输层", "Chapter 3 Relational Algebra" <-> "关系代数与SQL").
2. Be conservative: NEVER force-match unrelated topics. Leave genuinely new chapters unmatched.
3. Respect tree hierarchy:
   - Top-level chapters (level 0) should match top-level or parent chapters, NOT deep leaf nodes (level 2) if the file chapter has sub-sections.
   - Sub-sections under a matched parent should match child nodes under that SAME parent.
4. One-to-one matching only: each file_index and each node_id can appear at most once.
5. Output ONLY a valid JSON object:
   {"matches": [{"file_index": 0, "node_id": "<uuid>", "confidence": 0.92}]}"""


def _normalize_alignment_inputs(
    file_chapter_titles: list[str] | list[dict[str, Any]],
) -> tuple[bool, list[dict[str, Any]]]:
    """同源规范化文件章节输入，保证 align_chapters_with_llm_fallback 与 build_chapter_alignment_plan 索引一致。"""
    is_structured = bool(file_chapter_titles and isinstance(file_chapter_titles[0], dict))
    normalized_inputs: list[dict[str, Any]] = []
    for raw_entry in file_chapter_titles:
        if isinstance(raw_entry, dict):
            title = str(raw_entry.get("title") or "").strip()
            if not title:
                continue
            raw_parent = raw_entry.get("parent_title")
            parent_title = str(raw_parent).strip() if raw_parent else None
            raw_aliases = raw_entry.get("aliases")
            aliases = (
                [str(a).strip() for a in raw_aliases if str(a or "").strip()]
                if isinstance(raw_aliases, list)
                else []
            )
            normalized_inputs.append(
                {
                    "title": title,
                    "level": int(raw_entry.get("level") or 0),
                    "parent_title": parent_title,
                    "aliases": aliases,
                }
            )
        else:
            title = str(raw_entry or "").strip()
            if not title:
                continue
            normalized_inputs.append(
                {
                    "title": title,
                    "level": 0,
                    "parent_title": None,
                    "aliases": [],
                }
            )
    return is_structured, normalized_inputs


def _select_alignment_candidate_nodes(
    existing_nodes: list[CourseContentTree],
) -> tuple[list[CourseContentTree], list[CourseContentTree]]:
    """筛选活跃课程目录节点与参与对齐的候选节点（放宽至 level <= 2）。"""
    active_nodes = [
        n
        for n in existing_nodes
        if n.retired_at is None and (n.content_category or "") not in INFO_CATEGORIES
    ]
    candidate_nodes = [n for n in active_nodes if n.level <= 2] or active_nodes
    candidate_nodes.sort(key=lambda n: (n.level, n.order_index, n.created_at or 0))
    return active_nodes, candidate_nodes


def _try_claim_chapter_match(
    f_idx: int,
    node: CourseContentTree,
    score: float,
    *,
    normalized_inputs: list[dict[str, Any]],
    parent_titles_with_children: set[str],
    matched_by_fidx: dict[int, tuple[CourseContentTree, float]],
    claimed_node_ids: set[uuid.UUID],
    matched_node_by_title: dict[str, CourseContentTree],
) -> bool:
    """统一校验一对一唯一性与严格父子层级约束，通过则立即落盘并更新父节点映射。"""
    if f_idx < 0 or f_idx >= len(normalized_inputs):
        return False
    if f_idx in matched_by_fidx or node.id in claimed_node_ids:
        return False

    entry = normalized_inputs[f_idx]
    f_title = entry["title"]
    f_parent_title: str | None = entry.get("parent_title")

    # 有子节点的文件章禁止匹配到最底层叶子节点（level >= 2），防止子树倒挂/拍平
    if f_title in parent_titles_with_children and int(node.level or 0) >= 2:
        return False

    # 若文件节点的父节点已匹配到课程节点 P，则严格要求候选节点也是 P 的直接子节点
    if f_parent_title:
        matched_parent = matched_node_by_title.get(f_parent_title)
        if matched_parent is not None and node.parent_id != matched_parent.id:
            return False

    matched_by_fidx[f_idx] = (node, score)
    claimed_node_ids.add(node.id)
    matched_node_by_title.setdefault(f_title, node)
    return True


def _run_rule_match_tier(
    normalized_inputs: list[dict[str, Any]],
    candidate_nodes: list[CourseContentTree],
    *,
    min_sim: float,
    max_sim_exclusive: float | None,
    parent_titles_with_children: set[str],
    matched_by_fidx: dict[int, tuple[CourseContentTree, float]],
    claimed_node_ids: set[uuid.UUID],
    matched_node_by_title: dict[str, CourseContentTree],
) -> None:
    """按树层级优先（level 升序 -> 相似度降序 -> f_idx 升序）执行规则匹配层级。"""
    scored_pairs: list[tuple[int, float, int, CourseContentTree]] = []
    for f_idx, entry in enumerate(normalized_inputs):
        if f_idx in matched_by_fidx:
            continue
        f_title = entry["title"]
        f_level = int(entry.get("level") or 0)
        for node in candidate_nodes:
            if node.id in claimed_node_ids:
                continue
            sim = chapter_similarity(f_title, node.title)
            if sim < min_sim:
                continue
            if max_sim_exclusive is not None and sim >= max_sim_exclusive:
                continue
            scored_pairs.append((f_level, -sim, f_idx, node))

    scored_pairs.sort(key=lambda item: (item[0], item[1], item[2]))
    for _lvl, neg_sim, f_idx, node in scored_pairs:
        _try_claim_chapter_match(
            f_idx,
            node,
            -neg_sim,
            normalized_inputs=normalized_inputs,
            parent_titles_with_children=parent_titles_with_children,
            matched_by_fidx=matched_by_fidx,
            claimed_node_ids=claimed_node_ids,
            matched_node_by_title=matched_node_by_title,
        )


def build_chapter_alignment_plan(
    file_chapter_titles: list[str] | list[dict[str, Any]],
    existing_nodes: list[CourseContentTree],
    *,
    reorder_by_file: bool = False,
    extra_matches: dict[int, tuple[CourseContentTree, float]] | None = None,
) -> dict[str, Any]:
    """生成文件章节与课程现有章节的对齐草案。

    - 向后兼容 ``list[str]``（平铺模式）与 ``list[dict]``（含 ``title/level/parent_title/aliases`` 的结构化树模式）。
    - 三层优先级（每层均按树层级优先 + 严格父子层级校验）：
      1) 高置信规则（sim >= 0.85）；
      2) 外部 LLM 语义对齐（extra_matches）；
      3) 中置信规则兜底（0.55 <= sim < 0.85）。
    - 默认 ``reorder_by_file=False``：绝不打乱已有章节顺序，新章节按锚点或父子层级插入。
    - ``reorder_by_file=True``：标记将在同 parent_id 兄弟内按文件顺序重排。
    """
    is_structured, normalized_inputs = _normalize_alignment_inputs(file_chapter_titles)
    active_nodes, candidate_nodes = _select_alignment_candidate_nodes(existing_nodes)

    # 统计结构化树中哪些节点拥有子节点（作为子树根，避免被倒挂或匹配到叶子层）
    parent_titles_with_children = {
        entry["parent_title"] for entry in normalized_inputs if entry.get("parent_title")
    }

    matched_by_fidx: dict[int, tuple[CourseContentTree, float]] = {}
    claimed_node_ids: set[uuid.UUID] = set()
    matched_node_by_title: dict[str, CourseContentTree] = {}

    # 1. 第 1 层：高置信确定性规则（>= 0.85）
    _run_rule_match_tier(
        normalized_inputs,
        candidate_nodes,
        min_sim=0.85,
        max_sim_exclusive=None,
        parent_titles_with_children=parent_titles_with_children,
        matched_by_fidx=matched_by_fidx,
        claimed_node_ids=claimed_node_ids,
        matched_node_by_title=matched_node_by_title,
    )

    # 2. 第 2 层：合并外部 LLM 语义对齐（树层级优先，同层按置信度降序）
    if extra_matches:
        candidate_id_set = {n.id for n in candidate_nodes}
        ordered_extra: list[tuple[int, float, int, CourseContentTree]] = []
        for f_idx, (node, conf) in extra_matches.items():
            if not (0 <= f_idx < len(normalized_inputs)):
                continue
            if node.id not in candidate_id_set:
                continue
            f_level = int(normalized_inputs[f_idx].get("level") or 0)
            ordered_extra.append((f_level, -float(conf), f_idx, node))
        ordered_extra.sort(key=lambda item: (item[0], item[1], item[2]))
        for _lvl, neg_conf, f_idx, node in ordered_extra:
            _try_claim_chapter_match(
                f_idx,
                node,
                round(-neg_conf, 4),
                normalized_inputs=normalized_inputs,
                parent_titles_with_children=parent_titles_with_children,
                matched_by_fidx=matched_by_fidx,
                claimed_node_ids=claimed_node_ids,
                matched_node_by_title=matched_node_by_title,
            )

    # 3. 第 3 层：中置信规则兜底（0.55 <= sim < 0.85）
    _run_rule_match_tier(
        normalized_inputs,
        candidate_nodes,
        min_sim=0.55,
        max_sim_exclusive=0.85,
        parent_titles_with_children=parent_titles_with_children,
        matched_by_fidx=matched_by_fidx,
        claimed_node_ids=claimed_node_ids,
        matched_node_by_title=matched_node_by_title,
    )

    default_parent_id, default_level = _pick_default_parent_and_level(active_nodes)

    # 2. 为每个文件章节构建对齐项与锚点/父子定位
    items: list[dict[str, Any]] = []
    for f_idx, entry in enumerate(normalized_inputs):
        f_title = entry["title"]
        f_parent_title: str | None = entry.get("parent_title")
        f_level: int = int(entry.get("level") or 0)
        f_aliases: list[str] = list(entry.get("aliases") or [])

        if f_idx in matched_by_fidx:
            node, sim = matched_by_fidx[f_idx]
            items.append(
                {
                    "file_title": f_title,
                    "normalized_key": normalize_chapter_key(f_title),
                    "action": "match",
                    "matched_node_id": str(node.id),
                    "matched_node_title": node.title,
                    "confidence": sim,
                    "parent_id": str(node.parent_id) if node.parent_id else None,
                    "parent_title": None,
                    "level": node.level,
                    "aliases": f_aliases,
                    "insert_after_node_id": None,
                    "insert_before_node_id": None,
                }
            )
            continue

        # 结构化树模式下的子节点：跳过锚点继承，严格按父节点关系定位
        if is_structured and f_parent_title:
            matched_parent = matched_node_by_title.get(f_parent_title)
            if matched_parent is not None:
                items.append(
                    {
                        "file_title": f_title,
                        "normalized_key": normalize_chapter_key(f_title),
                        "action": "create",
                        "matched_node_id": None,
                        "matched_node_title": None,
                        "confidence": 0.0,
                        "parent_id": str(matched_parent.id),
                        "parent_title": None,
                        "level": min(matched_parent.level + 1, 2),
                        "aliases": f_aliases,
                        "insert_after_node_id": None,
                        "insert_before_node_id": None,
                    }
                )
            else:
                items.append(
                    {
                        "file_title": f_title,
                        "normalized_key": normalize_chapter_key(f_title),
                        "action": "create",
                        "matched_node_id": None,
                        "matched_node_title": None,
                        "confidence": 0.0,
                        "parent_id": None,
                        "parent_title": f_parent_title,
                        "level": min(max(f_level, 1), 2),
                        "aliases": f_aliases,
                        "insert_after_node_id": None,
                        "insert_before_node_id": None,
                    }
                )
            continue

        # 顶层节点（结构化树 parent_title=None）或平铺模式：
        # 结构化树顶层仅允许同为顶层的已匹配节点作锚点，防止误继承 level=1/2 子节导致整棵树倒挂
        prev_anchor: CourseContentTree | None = None
        for back in range(f_idx - 1, -1, -1):
            if back in matched_by_fidx:
                if is_structured and normalized_inputs[back].get("parent_title") is not None:
                    continue
                prev_anchor = matched_by_fidx[back][0]
                break

        next_anchor: CourseContentTree | None = None
        if prev_anchor is None:
            for fwd in range(f_idx + 1, len(normalized_inputs)):
                if fwd in matched_by_fidx:
                    if is_structured and normalized_inputs[fwd].get("parent_title") is not None:
                        continue
                    next_anchor = matched_by_fidx[fwd][0]
                    break

        anchor = prev_anchor or next_anchor
        if anchor is not None:
            target_parent = anchor.parent_id
            target_level = anchor.level
        elif is_structured and f_title in parent_titles_with_children:
            target_parent = None
            target_level = 0
        else:
            target_parent = default_parent_id
            target_level = default_level

        items.append(
            {
                "file_title": f_title,
                "normalized_key": normalize_chapter_key(f_title),
                "action": "create",
                "matched_node_id": None,
                "matched_node_title": None,
                "confidence": 0.0,
                "parent_id": str(target_parent) if target_parent else None,
                "parent_title": None,
                "level": target_level,
                "aliases": f_aliases,
                "insert_after_node_id": str(prev_anchor.id) if prev_anchor else None,
                "insert_before_node_id": str(next_anchor.id) if (prev_anchor is None and next_anchor) else None,
            }
        )

    return {
        "reorder_by_file": bool(reorder_by_file),
        "matched_count": sum(1 for it in items if it["action"] == "match"),
        "new_count": sum(1 for it in items if it["action"] == "create"),
        "existing_count": len(candidate_nodes),
        "items": items,
    }


async def align_chapters_with_llm_fallback(
    file_chapter_titles: list[str] | list[dict[str, Any]],
    existing_nodes: list[CourseContentTree],
    *,
    reorder_by_file: bool = False,
    use_llm_parser: bool = True,
    raise_on_llm_unavailable: bool = False,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """文件章节 ↔ 已有课程章节语义对齐（高置信规则 >= 0.85 -> LLM 语义匹配 -> 规则 >= 0.55 兜底）。"""
    if not use_llm_parser or not file_chapter_titles or not existing_nodes:
        return build_chapter_alignment_plan(
            file_chapter_titles,
            existing_nodes,
            reorder_by_file=reorder_by_file,
        )

    _is_structured, normalized_inputs = _normalize_alignment_inputs(file_chapter_titles)
    _active_nodes, candidate_nodes = _select_alignment_candidate_nodes(existing_nodes)
    if not normalized_inputs or not candidate_nodes:
        return build_chapter_alignment_plan(
            file_chapter_titles,
            existing_nodes,
            reorder_by_file=reorder_by_file,
        )

    parent_titles_with_children = {
        entry["parent_title"] for entry in normalized_inputs if entry.get("parent_title")
    }
    matched_by_fidx: dict[int, tuple[CourseContentTree, float]] = {}
    claimed_node_ids: set[uuid.UUID] = set()
    matched_node_by_title: dict[str, CourseContentTree] = {}

    # 预跑第 1 层高置信确定性规则（与 build_chapter_alignment_plan 完全同源）
    _run_rule_match_tier(
        normalized_inputs,
        candidate_nodes,
        min_sim=0.85,
        max_sim_exclusive=None,
        parent_titles_with_children=parent_titles_with_children,
        matched_by_fidx=matched_by_fidx,
        claimed_node_ids=claimed_node_ids,
        matched_node_by_title=matched_node_by_title,
    )

    unmatched_indices = [i for i in range(len(normalized_inputs)) if i not in matched_by_fidx]
    unclaimed_nodes = [n for n in candidate_nodes if n.id not in claimed_node_ids]
    if not unmatched_indices or not unclaimed_nodes:
        return build_chapter_alignment_plan(
            file_chapter_titles,
            existing_nodes,
            reorder_by_file=reorder_by_file,
        )

    from libs.exceptions import LLMUnavailableError
    from libs.text_utils import parse_llm_json
    from services.llm.router import get_llm_client

    try:
        client = get_llm_client()
    except Exception as exc:
        if raise_on_llm_unavailable:
            raise LLMUnavailableError("LLM client unavailable for chapter alignment.") from exc
        return build_chapter_alignment_plan(
            file_chapter_titles,
            existing_nodes,
            reorder_by_file=reorder_by_file,
        )

    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return build_chapter_alignment_plan(
            file_chapter_titles,
            existing_nodes,
            reorder_by_file=reorder_by_file,
        )

    all_nodes_by_id: dict[uuid.UUID, CourseContentTree] = {n.id: n for n in existing_nodes}
    unclaimed_by_str_id: dict[str, CourseContentTree] = {str(n.id): n for n in unclaimed_nodes}
    unmatched_set = set(unmatched_indices)

    file_payload = [
        {
            "file_index": idx,
            "title": normalized_inputs[idx]["title"],
            "parent_title": normalized_inputs[idx].get("parent_title"),
            "level": int(normalized_inputs[idx].get("level") or 0),
        }
        for idx in unmatched_indices
    ]
    course_payload = [
        {
            "node_id": str(n.id),
            "title": n.title,
            "parent_title": all_nodes_by_id[n.parent_id].title
            if n.parent_id and n.parent_id in all_nodes_by_id
            else None,
            "level": int(n.level or 0),
        }
        for n in unclaimed_nodes
    ]
    user_msg = json.dumps(
        {"file_chapters": file_payload, "existing_course_nodes": course_payload},
        ensure_ascii=False,
    )

    extra_matches: dict[int, tuple[CourseContentTree, float]] = {}
    last_align_exc: Exception | None = None
    for align_attempt in range(2):
        try:
            raw, _ = await asyncio.wait_for(
                client.chat(_LLM_CHAPTER_ALIGN_PROMPT, user_msg, temperature=0.0),
                timeout=timeout_seconds,
            )
            parsed = parse_llm_json(raw) if isinstance(raw, str) else None
            raw_matches = parsed.get("matches") if isinstance(parsed, dict) else parsed
            if isinstance(raw_matches, list):
                for row in raw_matches:
                    if not isinstance(row, dict):
                        continue
                    f_idx = row.get("file_index")
                    nid = str(row.get("node_id") or "").strip()
                    if not (isinstance(f_idx, int) and not isinstance(f_idx, bool)):
                        continue
                    if f_idx not in unmatched_set or f_idx in extra_matches:
                        continue
                    if nid not in unclaimed_by_str_id:
                        continue
                    try:
                        conf = float(row.get("confidence", 0.85))
                    except (TypeError, ValueError):
                        conf = 0.85
                    if conf < 0.70:
                        continue
                    conf = min(1.0, max(0.70, conf))
                    extra_matches[f_idx] = (unclaimed_by_str_id[nid], round(conf, 4))
            last_align_exc = None
            break
        except Exception as exc:
            from services.llm.errors import is_fatal_llm_error

            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                last_align_exc = LLMUnavailableError(fatal_msg)
                break
            last_align_exc = exc
            if align_attempt == 0:
                logger.warning("LLM chapter alignment attempt 1 failed (%s), retrying", type(exc).__name__)

    if last_align_exc is not None:
        if raise_on_llm_unavailable:
            if isinstance(last_align_exc, LLMUnavailableError):
                raise last_align_exc
            raise LLMUnavailableError(
                f"LLM chapter alignment failed ({type(last_align_exc).__name__})."
            ) from last_align_exc
        logger.warning(
            "LLM chapter alignment failed (%s), falling back to rule alignment",
            type(last_align_exc).__name__,
        )

    return build_chapter_alignment_plan(
        file_chapter_titles,
        existing_nodes,
        reorder_by_file=reorder_by_file,
        extra_matches=extra_matches or None,
    )


def _parse_uuid_or_none(raw: Any) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None


async def apply_chapter_alignment_plan(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    plan: dict[str, Any],
    reorder_by_file: bool = False,
    create_new_chapters: bool = True,
) -> dict[str, Any]:
    """将章节对齐方案落库（调用方应立即 commit 以释放 SQLite 写锁）。

    返回 ``{"title_to_node_id": dict[str, str], "created_count": int, "matched_count": int, "reordered": bool}``。
    """
    items = plan.get("items") if isinstance(plan, dict) else None
    if not isinstance(items, list) or not items:
        return {
            "title_to_node_id": {},
            "created_count": 0,
            "matched_count": 0,
            "reordered": False,
        }

    # 重新加载当前课程全部未退休节点（天然支持重试幂等）
    existing_rows = (
        await db.execute(
            select(CourseContentTree)
            .where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
            .order_by(CourseContentTree.order_index, CourseContentTree.created_at)
        )
    ).scalars().all()
    node_by_id: dict[uuid.UUID, CourseContentTree] = {n.id: n for n in existing_rows}
    existing_by_parent_key: dict[tuple[uuid.UUID | None, str], CourseContentTree] = {}
    for n in existing_rows:
        k = normalize_chapter_key(n.title)
        if k and (n.parent_id, k) not in existing_by_parent_key:
            existing_by_parent_key[(n.parent_id, k)] = n

    # 按 parent_id 分组维护兄弟列表
    siblings_by_parent: dict[uuid.UUID | None, list[CourseContentTree]] = {}
    for n in existing_rows:
        siblings_by_parent.setdefault(n.parent_id, []).append(n)

    title_to_node_id: dict[str, str] = {}
    file_order_ids_by_parent: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    created_count = 0
    matched_count = 0
    affected_parents: set[uuid.UUID | None] = set()

    # 记录同一个前驱锚点后面连续插入的新章节，保持它们在文件中的相对顺序
    last_inserted_after: dict[uuid.UUID, uuid.UUID] = {}

    def _register_title_aliases(
        node_id: uuid.UUID,
        file_title: str,
        norm_key: str,
        aliases: Any,
    ) -> None:
        nid_str = str(node_id)
        if file_title:
            title_to_node_id[file_title] = nid_str
        if norm_key:
            title_to_node_id[norm_key] = nid_str
        if isinstance(aliases, list):
            for raw_alias in aliases:
                alias = str(raw_alias or "").strip()
                if not alias:
                    continue
                title_to_node_id.setdefault(alias, nid_str)
                alias_key = normalize_chapter_key(alias)
                if alias_key:
                    title_to_node_id.setdefault(alias_key, nid_str)

    for item in items:
        if not isinstance(item, dict):
            continue
        file_title = str(item.get("file_title") or "").strip()
        if not file_title:
            continue
        norm_key = str(item.get("normalized_key") or normalize_chapter_key(file_title))
        action = str(item.get("action") or "create")
        aliases = item.get("aliases")

        matched_id = _parse_uuid_or_none(item.get("matched_node_id"))
        if action == "match" and matched_id and matched_id in node_by_id:
            node = node_by_id[matched_id]
            _register_title_aliases(node.id, file_title, norm_key, aliases)
            file_order_ids_by_parent.setdefault(node.parent_id, []).append(node.id)
            matched_count += 1
            continue

        # 在幂等复用检查之前先解析 target_parent / target_level，避免不同章下同名节串节点
        raw_parent_id = _parse_uuid_or_none(item.get("parent_id"))
        parent_title = str(item.get("parent_title") or "").strip() or None
        target_parent: uuid.UUID | None = None
        target_level: int = int(item.get("level") if item.get("level") is not None else 0)

        if raw_parent_id is not None:
            if raw_parent_id in node_by_id:
                target_parent = raw_parent_id
                target_level = min(node_by_id[raw_parent_id].level + 1, 2) if item.get("level") is None else min(max(target_level, 0), 2)
            else:
                # 失效 parent_id 回退为顶层，避免悬空高 level
                target_parent = None
                target_level = 0
        elif parent_title is not None:
            parent_id_str = title_to_node_id.get(parent_title) or title_to_node_id.get(normalize_chapter_key(parent_title))
            resolved_parent = _parse_uuid_or_none(parent_id_str)
            if resolved_parent is not None and resolved_parent in node_by_id:
                target_parent = resolved_parent
                target_level = min(node_by_id[resolved_parent].level + 1, 2)
            elif not create_new_chapters:
                # 父节点未创建且不允许新建章节时直接跳过，杜绝错复用顶层同名节点
                continue
            else:
                target_parent = None
                target_level = 0
        else:
            target_parent = None
            target_level = min(max(target_level, 0), 2)

        # 幂等保护：仅在同一 parent_id 下复用同名节点，允许不同章下存在同名节
        if norm_key and (target_parent, norm_key) in existing_by_parent_key:
            reused = existing_by_parent_key[(target_parent, norm_key)]
            _register_title_aliases(reused.id, file_title, norm_key, aliases)
            file_order_ids_by_parent.setdefault(reused.parent_id, []).append(reused.id)
            matched_count += 1
            continue

        if not create_new_chapters:
            continue

        new_node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course_id,
            parent_id=target_parent,
            title=file_title[:500],
            content=None,
            level=target_level,
            order_index=0,
            source_file="unified_import_center",
            source_type="import_center",
            content_category="textbook",
            identity_key=new_identity_key(),
        )
        db.add(new_node)
        node_by_id[new_node.id] = new_node
        if norm_key:
            existing_by_parent_key[(target_parent, norm_key)] = new_node

        sibs = siblings_by_parent.setdefault(target_parent, [])
        after_id = _parse_uuid_or_none(item.get("insert_after_node_id"))
        before_id = _parse_uuid_or_none(item.get("insert_before_node_id"))

        inserted = False
        if after_id is not None:
            effective_after = last_inserted_after.get(after_id, after_id)
            for idx, sib in enumerate(sibs):
                if sib.id == effective_after:
                    sibs.insert(idx + 1, new_node)
                    last_inserted_after[after_id] = new_node.id
                    inserted = True
                    break
        elif before_id is not None:
            for idx, sib in enumerate(sibs):
                if sib.id == before_id:
                    sibs.insert(idx, new_node)
                    inserted = True
                    break

        if not inserted:
            sibs.append(new_node)

        affected_parents.add(target_parent)
        file_order_ids_by_parent.setdefault(target_parent, []).append(new_node.id)
        _register_title_aliases(new_node.id, file_title, norm_key, aliases)
        created_count += 1

    # 仅在显式勾选 reorder_by_file=True 时，对同一 parent_id 兄弟集合按文件顺序重排
    reordered = False
    if reorder_by_file:
        for parent_id, desired_ids in file_order_ids_by_parent.items():
            sibs = siblings_by_parent.get(parent_id)
            if not sibs or len(desired_ids) < 2:
                continue
            rank = {nid: idx for idx, nid in enumerate(desired_ids)}
            in_file = [s for s in sibs if s.id in rank]
            in_file.sort(key=lambda s: rank[s.id])
            others = [s for s in sibs if s.id not in rank]
            siblings_by_parent[parent_id] = in_file + others
            affected_parents.add(parent_id)
            reordered = True

    # 为所有受影响的兄弟分组重写连续 order_index
    for parent_id in affected_parents:
        sibs = siblings_by_parent.get(parent_id) or []
        for idx, node in enumerate(sibs):
            node.order_index = idx

    await db.flush()
    return {
        "title_to_node_id": title_to_node_id,
        "created_count": created_count,
        "matched_count": matched_count,
        "reordered": reordered,
    }
