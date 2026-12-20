"""v0.30.0 跨文件题↔答确定性匹配与抽样 LLM 语义校验引擎。

设计要点：
1. 第一级按 ``(normalized_chapter_key, normalized_question_no)`` 精确匹配；
2. 第二级仅当 ``question_no`` 在未匹配题集与未匹配答案集中均唯一出现时，才按题号匹配，
   杜绝不同章节的“第 1 题”互相错配；
3. 合并时仅填充缺失的 ``correct_answer`` 与 ``explanation``，绝不覆盖题目自身已有答案；
4. 抽样 3–5 对（首、中、尾）单次批量调用 LLM 做语义一致性校验，捕获题号整体偏移风险。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
import json
import logging
import re
from typing import Any

from libs.text_utils import parse_llm_json
from services.import_center.chapter_alignment import (
    HeadingClassification,
    chapter_similarity,
    extract_section_spans,
    normalize_chapter_key,
)
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)

# 匹配题号：如 "1." / "## 1." / "1、" / "(1)" / "（1）" / "R2-9" / "Q12" / "第1题"
_QUESTION_NO_PREFIX_RE = re.compile(
    r"^\s*(?:#{1,6}\s+)?(?:"
    r"(?:第\s*(\d+)\s*题)"
    r"|(?:[（(]\s*(\d+)\s*[)）])"
    r"|([A-Za-z]\d+(?:-\d+)+)"
    r"|(?:[Qq]\s*(\d+))"
    r"|(\d{1,4})"
    r")\s*[.、:：\-)\s]\s*(.*)$"
)

_ANSWER_LABEL_PREFIX_RE = re.compile(
    r"^(?:[【\[]\s*(?:参考)?答案\s*[】\]]|(?:参考)?答案\s*[:：]|Answer\s*[:：])\s*",
    re.IGNORECASE,
)

_EXPLANATION_SPLIT_RE = re.compile(
    r"(?:[【\[]\s*(?:精析|解析|详解|解答|分析|点拨|思路|证明)\s*[】\]]"
    r"|(?:精析|解析|详解|解答|分析|点拨|思路|证明|Explanation)\s*[:：])",
    re.IGNORECASE,
)

_UPPER_CHOICE_ANSWER_RE = re.compile(r"^[A-F](?:\s*[,，、/]\s*[A-F])*$")
_LEADING_UPPER_CHOICE_RE = re.compile(r"^[A-F](?:\b|\s|[,，、/\.])")
_RANGE_QUICK_ANSWER_RE = re.compile(
    r"^\s*(?:#{1,6}\s+)?[（(]?\d{1,4}\s*[-–—~～]+\s*\d{1,4}[)）]?\s*[:：.、\s]\s*"
    r"(?:[A-F]{2,}|(?:[A-F][\s,，、/]+)+[A-F])(?=\s|$|\d|[,，、.])"
)

_VERIFY_PROMPT = """You are auditing whether each exam question was matched to the RIGHT answer from a separate answer-key file (detecting off-by-one shifts or cross-chapter mismatches).

For each sample pair (index, question, options, matched_answer), determine if `matched_answer` plausibly corresponds to `question`:
- Check question type compatibility (e.g. single-choice should have an option letter present in options; true/false should be true/false/T/F/对/错; short answer should match topic).
- Check semantic/domain relevance.

Return ONLY a JSON array of objects:
[{"index": 0, "consistent": true, "reason": "brief reason"}]"""


@dataclass(frozen=True)
class AnswerEntry:
    chapter_hint: str | None
    chapter_key: str
    question_no: str
    answer: str
    explanation: str | None = None
    section_type: str | None = None
    sub_group: str | None = None


def normalize_section_type(raw: str | None) -> str:
    """将题型归一为同构匹配键（free_response 与 calculation 在数学大题场景下互通）。"""
    val = (raw or "").strip().lower()
    if val in {"free_response", "calculation"}:
        return "calculation"
    if val in {"mc", "select_all", "tf", "fill_blank", "short_answer", "matching", "coding"}:
        return val
    return ""


def normalize_question_no(raw: str | None) -> str:
    """规范化题号，如 '01' -> '1'，'R2-9' -> 'r2-9'。"""
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if s.isdigit():
        return str(int(s))
    return re.sub(r"\s+", "", s)


def extract_question_no_from_text(text: str) -> str:
    """从题干开头提取题号（无题号返回空字符串）。"""
    first_line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    m = _QUESTION_NO_PREFIX_RE.match(first_line)
    if not m:
        return ""
    for g in m.groups()[:5]:
        if g:
            return normalize_question_no(g)
    return ""


def _split_answer_and_explanation(body: str) -> tuple[str, str | None]:
    cleaned = body.strip()
    cleaned = _ANSWER_LABEL_PREFIX_RE.sub("", cleaned, count=1).strip()
    parts = _EXPLANATION_SPLIT_RE.split(cleaned, maxsplit=1)
    ans = parts[0].strip()
    exp = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    return ans, exp


def _norm_ans_body(ans: str) -> str:
    """归一化答案主体用于速查表与逐题详答的等价去重判定。"""
    s = re.sub(r"\s+", "", (ans or "").strip())
    if re.fullmatch(r"[A-Fa-f](?:[,，、/][A-Fa-f])*", s):
        return re.sub(r"[,，、/]", ",", s.upper())
    return s.lower()


def _pick_better_entry(a: AnswerEntry, b: AnswerEntry) -> AnswerEntry:
    """两条等价答案合并时，优先保留带非空 section_type 与更长解析的条目。"""
    a_exp = len((a.explanation or "").strip())
    b_exp = len((b.explanation or "").strip())
    best = a if a_exp >= b_exp else b
    other = b if best is a else a
    sec_type = best.section_type or other.section_type
    exp = best.explanation if len((best.explanation or "").strip()) >= len((other.explanation or "").strip()) else other.explanation
    if sec_type == best.section_type and exp == best.explanation:
        return best
    return AnswerEntry(
        chapter_hint=best.chapter_hint or other.chapter_hint,
        chapter_key=best.chapter_key or other.chapter_key,
        question_no=best.question_no,
        answer=best.answer,
        explanation=exp,
        section_type=sec_type,
        sub_group=best.sub_group or other.sub_group,
    )


def _dedupe_quick_and_detailed_entries(entries: list[AnswerEntry]) -> list[AnswerEntry]:
    """两阶段去重合并同键速查表与逐题详答，避免重复候选引发歧义漏配；矛盾答案保留原状不盲合并。"""
    if len(entries) < 2:
        return entries

    # 第一阶段：按四元组 (chapter_key, sub_group, section_type, question_no) 合并同答案条目
    stage1: list[AnswerEntry] = []
    seen4: dict[tuple[str, str, str, str, str], int] = {}
    for entry in entries:
        qno = entry.question_no
        norm_ans = _norm_ans_body(entry.answer)
        if not (qno and norm_ans):
            stage1.append(entry)
            continue
        key4 = (entry.chapter_key, entry.sub_group or "", normalize_section_type(entry.section_type), qno, norm_ans)
        if key4 in seen4:
            idx = seen4[key4]
            stage1[idx] = _pick_better_entry(stage1[idx], entry)
        else:
            seen4[key4] = len(stage1)
            stage1.append(entry)

    # 第二阶段：按三元组 (chapter_key, sub_group, question_no) 合并“空 section_type 速查”与“唯一非空 section_type 详答”
    by_triple_ans: dict[tuple[str, str, str, str], list[int]] = {}
    for idx, entry in enumerate(stage1):
        norm_ans = _norm_ans_body(entry.answer)
        if entry.question_no and norm_ans:
            by_triple_ans.setdefault((entry.chapter_key, entry.sub_group or "", entry.question_no, norm_ans), []).append(idx)

    drop_indices: set[int] = set()
    for idxs in by_triple_ans.values():
        if len(idxs) < 2:
            continue
        empty_sec = [i for i in idxs if not normalize_section_type(stage1[i].section_type)]
        typed_sec = [i for i in idxs if normalize_section_type(stage1[i].section_type)]
        if empty_sec and len(typed_sec) == 1:
            target = typed_sec[0]
            for ei in empty_sec:
                stage1[target] = _pick_better_entry(stage1[target], stage1[ei])
                drop_indices.add(ei)

    if not drop_indices:
        return stage1
    return [e for idx, e in enumerate(stage1) if idx not in drop_indices]


def extract_answer_entries(
    text: str,
    *,
    default_chapter: str | None = None,
    heading_map: HeadingClassification | None = None,
) -> list[AnswerEntry]:
    """从独立答案文件或混合文档的答案段提取结构化答案列表（自动携带 chapter_hint、sub_group 与 section_type）。"""
    if not text or not text.strip():
        return []

    spans = extract_section_spans(text, heading_map=heading_map)
    if not spans:
        return []

    entries: list[AnswerEntry] = []

    for span in spans:
        span_chapter = span.chapter_title or default_chapter
        span_ch_key = normalize_chapter_key(span_chapter or "")
        span_sec_type = normalize_section_type(span.section_type) or None
        span_sub_group = span.sub_group

        current_no: str | None = None
        current_lines: list[str] = []

        def _flush() -> None:
            nonlocal current_no, current_lines
            if not current_no or not current_lines:
                current_no = None
                current_lines = []
                return
            body = "\n".join(current_lines).strip()
            ans, exp = _split_answer_and_explanation(body)
            if ans:
                entries.append(
                    AnswerEntry(
                        chapter_hint=span_chapter,
                        chapter_key=span_ch_key,
                        question_no=current_no,
                        answer=ans[:2000],
                        explanation=exp[:5000] if exp else None,
                        section_type=span_sec_type,
                        sub_group=span_sub_group,
                    )
                )
            current_no = None
            current_lines = []

        for line in span.text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue

            # 跳过区间速查字母串（如 "1 - 5 DBDBD" / "1-5 AAACD 6-8 ACA"），避免误抽为单题污染逐题详答
            if _RANGE_QUICK_ANSWER_RE.match(stripped):
                _flush()
                continue

            # 支持同行多题简短答案：如 "1. A  2. B  3. C  4. D"
            inline_pairs = re.findall(
                r"(?:^|\s)(\d{1,4})\s*[.、:：]\s*([A-Fa-f]{1,6}|对|错|√|×|True|False|T|F)(?=\s|$)",
                stripped,
            )
            if len(inline_pairs) >= 2:
                _flush()
                for num, ans_val in inline_pairs:
                    entries.append(
                        AnswerEntry(
                            chapter_hint=span_chapter,
                            chapter_key=span_ch_key,
                            question_no=normalize_question_no(num),
                            answer=ans_val.strip(),
                            explanation=None,
                            section_type=span_sec_type,
                            sub_group=span_sub_group,
                        )
                    )
                continue

            m = _QUESTION_NO_PREFIX_RE.match(stripped)
            if m:
                qno = ""
                for g in m.groups()[:5]:
                    if g:
                        qno = normalize_question_no(g)
                        break
                rest = (m.group(6) or "").strip()
                if qno:
                    _flush()
                    current_no = qno
                    if rest:
                        current_lines.append(rest)
                    continue

            if current_no is not None:
                current_lines.append(stripped)

        _flush()
    return _dedupe_quick_and_detailed_entries(entries)


def _sub_group_compatible(prob_sg: str | None, ans_sg: str | None) -> bool:
    """两方同组或至少一方未标组时兼容；两方均标组且不同时严禁跨组匹配。"""
    return (not prob_sg) or (not ans_sg) or (prob_sg == ans_sg)


def _is_answer_type_compatible(prob: dict[str, Any], ans: AnswerEntry) -> bool:
    """校验候选答案与题目的题型兼容性，杜绝单选题字母错配计算题等张冠李戴。"""
    prob_stype = normalize_section_type(prob.get("section_type") or prob.get("question_type"))
    ans_stype = normalize_section_type(ans.section_type)
    raw_opts = prob.get("options")
    has_options = isinstance(raw_opts, dict) and len(raw_opts) > 0
    ans_text = (ans.answer or "").strip()

    # 1. 显式题型优先校验
    if ans_stype in {"mc", "select_all"}:
        if not has_options and prob_stype not in {"mc", "select_all", ""}:
            return False
    elif ans_stype in {"fill_blank", "calculation"}:
        if prob_stype in {"mc", "select_all"} and has_options:
            return False
        if prob_stype in {"fill_blank", "calculation", "short_answer"}:
            # 显式标注为填空/计算答案时，不因单字母（如 e / C）误杀
            return True

    # 2. 缺失显式答案题型时的启发式守卫
    if not ans_stype and _UPPER_CHOICE_ANSWER_RE.match(ans_text):
        if not has_options and prob_stype in {"fill_blank", "calculation", "short_answer", "coding"}:
            return False

    if prob_stype in {"mc", "select_all"} and has_options:
        opt_keys = {str(k).strip().upper() for k in raw_opts.keys()}
        if _UPPER_CHOICE_ANSWER_RE.match(ans_text):
            letters = re.findall(r"[A-F]", ans_text)
            if letters and not all(ch in opt_keys for ch in letters):
                return False
        elif len(ans_text) > 40 and not _LEADING_UPPER_CHOICE_RE.match(ans_text):
            return False

    if prob_stype == "tf" and re.fullmatch(r"[C-F]", ans_text):
        return False

    return True


def match_questions_with_answers(
    problems: list[dict[str, Any]],
    answers: list[AnswerEntry],
    *,
    prefer_external_answers: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """将独立答案集按五级安全策略匹配回候选题目（支持同节子分组、防跨题型与跨章错配）。

    1. (chapter_key, sub_group, section_type, question_no) 精确匹配；
    2. (chapter_key, sub_group, question_no) 同章同子分组匹配；
    3. (chapter_key, section_type, question_no) 与 (模糊章节 >= 0.65, section_type, question_no) 匹配；
    4. (chapter_key, question_no) 同章唯一匹配；
    5. 无章节单卷唯一题号匹配（至少一方无 chapter_key，杜绝跨章盲配）。
    """
    updated = [dict(p) for p in problems]
    if not updated or not answers:
        return (
            updated,
            {
                "total_problems": len(updated),
                "total_answers": len(answers),
                "matched_count": 0,
                "matched_by_chapter_and_no": 0,
                "matched_by_subgroup": 0,
                "matched_by_chapter_type_no": 0,
                "matched_by_fuzzy_chapter_type_no": 0,
                "matched_by_unique_no": 0,
                "overwritten_llm_answers": 0,
                "unmatched_problems": len(updated),
                "unmatched_answers": len(answers),
                "already_had_answer": sum(1 for p in updated if str(p.get("correct_answer") or "").strip()),
            },
            [],
        )

    ans_by_ch_sg_type_no: dict[tuple[str, str, str, str], list[int]] = {}
    ans_by_ch_sg_no: dict[tuple[str, str, str], list[int]] = {}
    ans_by_ch_type_no: dict[tuple[str, str, str], list[int]] = {}
    ans_by_ch_no: dict[tuple[str, str], list[int]] = {}
    ans_by_type_no: dict[tuple[str, str], list[int]] = {}
    for idx, entry in enumerate(answers):
        stype = normalize_section_type(entry.section_type)
        sg = entry.sub_group or ""
        if entry.chapter_key and sg and stype and entry.question_no:
            ans_by_ch_sg_type_no.setdefault((entry.chapter_key, sg, stype, entry.question_no), []).append(idx)
        if entry.chapter_key and sg and entry.question_no:
            ans_by_ch_sg_no.setdefault((entry.chapter_key, sg, entry.question_no), []).append(idx)
        if entry.chapter_key and stype and entry.question_no:
            ans_by_ch_type_no.setdefault((entry.chapter_key, stype, entry.question_no), []).append(idx)
        if entry.chapter_key and entry.question_no:
            ans_by_ch_no.setdefault((entry.chapter_key, entry.question_no), []).append(idx)
        if stype and entry.question_no:
            ans_by_type_no.setdefault((stype, entry.question_no), []).append(idx)

    used_answer_indices: set[int] = set()
    matched_problem_indices: set[int] = set()
    matched_by_subgroup = 0
    matched_by_ch_type_no = 0
    matched_by_fuzzy_ch_type_no = 0
    matched_by_ch_no = 0
    matched_by_unique_no = 0
    overwritten_llm_answers = 0
    matched_pairs: list[dict[str, Any]] = []

    def _prob_keys(prob: dict[str, Any]) -> tuple[str, str, str, str, str]:
        qno = normalize_question_no(prob.get("question_no")) or extract_question_no_from_text(
            str(prob.get("question") or "")
        )
        ch_raw = str(prob.get("chapter_hint") or "")
        ch_key = normalize_chapter_key(ch_raw)
        stype = normalize_section_type(prob.get("section_type") or prob.get("question_type"))
        sg = str(prob.get("sub_group") or "").strip()
        return ch_raw, ch_key, sg, stype, qno

    def _apply_match(p_idx: int, a_idx: int, strategy: str) -> None:
        nonlocal overwritten_llm_answers
        prob = updated[p_idx]
        ans = answers[a_idx]
        had_ans = bool(str(prob.get("correct_answer") or "").strip())
        had_exp = bool(str(prob.get("explanation") or "").strip())
        can_overwrite = (
            prefer_external_answers
            and (str(prob.get("_source_role") or "") != "mixed" or not had_exp)
        )
        if not had_ans:
            prob["correct_answer"] = ans.answer
            if not had_exp and ans.explanation:
                prob["explanation"] = ans.explanation
        elif can_overwrite:
            prob["correct_answer"] = ans.answer
            overwritten_llm_answers += 1
            if ans.explanation:
                prob["explanation"] = ans.explanation
        else:
            if not had_exp and ans.explanation:
                prob["explanation"] = ans.explanation
        prob["_qa_match_strategy"] = strategy
        used_answer_indices.add(a_idx)
        matched_problem_indices.add(p_idx)
        matched_pairs.append(
            {
                "problem_index": p_idx,
                "question_no": ans.question_no,
                "chapter_hint": prob.get("chapter_hint") or ans.chapter_hint,
                "question": str(prob.get("question") or "")[:300],
                "options": prob.get("options"),
                "matched_answer": ans.answer[:200],
                "strategy": strategy,
            }
        )

    # 第一级：(chapter_key, sub_group, section_type, question_no) 精确四元组匹配
    for p_idx, prob in enumerate(updated):
        _, ch_key, sg, stype, qno = _prob_keys(prob)
        if not (ch_key and sg and stype and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_sg_type_no.get((ch_key, sg, stype, qno), [])
            if i not in used_answer_indices and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_subgroup_type_no")
            matched_by_subgroup += 1

    # 第二级：(chapter_key, sub_group, question_no) 同章同子分组匹配（适配组内跨单选+填空连续编号）
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, _, qno = _prob_keys(prob)
        if not (ch_key and sg and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_sg_no.get((ch_key, sg, qno), [])
            if i not in used_answer_indices and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_subgroup_no")
            matched_by_subgroup += 1

    # 第三级 A：(chapter_key, section_type, question_no) 匹配（校验 sub_group 与题型兼容）
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, stype, qno = _prob_keys(prob)
        if not (ch_key and stype and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_type_no.get((ch_key, stype, qno), [])
            if i not in used_answer_indices
            and _sub_group_compatible(sg, answers[i].sub_group)
            and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_type_no")
            matched_by_ch_type_no += 1

    # 第三级 B：(模糊章节 similarity >= 0.65, section_type, question_no) 匹配
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        ch_raw, ch_key, sg, stype, qno = _prob_keys(prob)
        if not (ch_key and stype and qno):
            continue
        scored: list[tuple[float, int]] = []
        for a_idx in ans_by_type_no.get((stype, qno), []):
            if a_idx in used_answer_indices:
                continue
            if not _sub_group_compatible(sg, answers[a_idx].sub_group):
                continue
            if not _is_answer_type_compatible(prob, answers[a_idx]):
                continue
            ans_ch = answers[a_idx].chapter_hint or ""
            if not ans_ch:
                continue
            sim = chapter_similarity(ch_raw, ans_ch)
            if sim >= 0.65:
                scored.append((sim, a_idx))
        if scored:
            scored.sort(key=lambda x: -x[0])
            if len(scored) == 1 or (scored[0][0] - scored[1][0] >= 0.1):
                _apply_match(p_idx, scored[0][1], "fuzzy_chapter_type_no")
                matched_by_fuzzy_ch_type_no += 1

    # 第四级：(chapter_key, question_no) 同章唯一匹配（先过滤已用+子分组+题型兼容再判唯一）
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, _, qno = _prob_keys(prob)
        if not (ch_key and qno):
            continue
        cands = [
            i
            for i in ans_by_ch_no.get((ch_key, qno), [])
            if i not in used_answer_indices
            and _sub_group_compatible(sg, answers[i].sub_group)
            and _is_answer_type_compatible(prob, answers[i])
        ]
        if len(cands) == 1:
            _apply_match(p_idx, cands[0], "chapter_and_no")
            matched_by_ch_no += 1

    # 第五级：无章节单卷唯一题号匹配（至少一方无 chapter_key，彻底杜绝跨章错配）
    rem_prob_no: dict[int, tuple[str, str, str]] = {}
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        _, ch_key, sg, _, qno = _prob_keys(prob)
        if qno:
            rem_prob_no[p_idx] = (qno, ch_key, sg)

    prob_no_counts = Counter(val[0] for val in rem_prob_no.values())
    rem_ans_by_no: dict[str, list[int]] = {}
    for a_idx, entry in enumerate(answers):
        if a_idx in used_answer_indices or not entry.question_no:
            continue
        rem_ans_by_no.setdefault(entry.question_no, []).append(a_idx)

    for p_idx, (qno, p_ch_key, p_sg) in rem_prob_no.items():
        if prob_no_counts[qno] != 1:
            continue
        cand = rem_ans_by_no.get(qno) or []
        if len(cand) == 1 and cand[0] not in used_answer_indices:
            a_entry = answers[cand[0]]
            # 若双方都有明确 chapter_key 且不同，绝不跨章盲配
            if p_ch_key and a_entry.chapter_key and p_ch_key != a_entry.chapter_key:
                continue
            if not _sub_group_compatible(p_sg, a_entry.sub_group):
                continue
            if not _is_answer_type_compatible(updated[p_idx], a_entry):
                continue
            _apply_match(p_idx, cand[0], "unique_no")
            matched_by_unique_no += 1

    report = {
        "total_problems": len(updated),
        "total_answers": len(answers),
        "matched_count": len(matched_problem_indices),
        "matched_by_chapter_and_no": (
            matched_by_subgroup + matched_by_ch_type_no + matched_by_fuzzy_ch_type_no + matched_by_ch_no
        ),
        "matched_by_subgroup": matched_by_subgroup,
        "matched_by_chapter_type_no": matched_by_ch_type_no,
        "matched_by_fuzzy_chapter_type_no": matched_by_fuzzy_ch_type_no,
        "matched_by_unique_no": matched_by_unique_no,
        "overwritten_llm_answers": overwritten_llm_answers,
        "unmatched_problems": len(updated) - len(matched_problem_indices),
        "unmatched_answers": len(answers) - len(used_answer_indices),
        "already_had_answer": sum(1 for p in problems if str(p.get("correct_answer") or "").strip()),
    }
    return updated, report, matched_pairs


def _pick_stratified_samples(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if len(items) <= limit:
        return list(items)
    if limit <= 1:
        return [items[0]]
    step = (len(items) - 1) / float(limit - 1)
    indices = sorted({round(i * step) for i in range(limit)})
    return [items[idx] for idx in indices]


async def verify_qa_matches_sampled(
    matched_pairs: list[dict[str, Any]],
    *,
    sample_size: int = 5,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """从已匹配的题↔答对中分层抽样 3-5 题做单次批量 LLM 语义一致性校验。"""
    if not matched_pairs:
        return {
            "status": "skipped",
            "sampled_count": 0,
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "No cross-file matches to verify.",
        }

    samples = _pick_stratified_samples(matched_pairs, max(1, min(sample_size, 5)))
    try:
        client = get_llm_client()
    except Exception:
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "LLM client unavailable; skipped semantic QA verification.",
        }
    if getattr(client, "provider_name", None) == "mock":
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "Mock LLM provider active; skipped semantic QA verification.",
        }

    payload = [
        {
            "index": idx,
            "question_no": item.get("question_no"),
            "question": item.get("question"),
            "options": item.get("options"),
            "matched_answer": item.get("matched_answer"),
        }
        for idx, item in enumerate(samples)
    ]

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(
                _VERIFY_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                temperature=0.0,
            ),
            timeout=timeout_seconds,
        )
        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    except Exception as exc:
        logger.warning("Sampled QA verification skipped due to LLM error (%s)", type(exc).__name__)
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": f"Verification skipped ({type(exc).__name__}).",
        }

    if not isinstance(parsed, list) or not parsed:
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "Verification response could not be parsed.",
        }

    passed = 0
    flagged: list[dict[str, Any]] = []
    verdict_by_idx = {
        int(row["index"]): row
        for row in parsed
        if isinstance(row, dict) and isinstance(row.get("index"), int)
    }

    evaluated = 0
    for idx, sample in enumerate(samples):
        verdict = verdict_by_idx.get(idx)
        if verdict is None:
            continue
        evaluated += 1
        if bool(verdict.get("consistent")):
            passed += 1
        else:
            flagged.append(
                {
                    "question_no": sample.get("question_no"),
                    "question": sample.get("question"),
                    "matched_answer": sample.get("matched_answer"),
                    "reason": str(verdict.get("reason") or "Potential mismatch"),
                }
            )

    if evaluated == 0:
        return {
            "status": "skipped",
            "sampled_count": len(samples),
            "passed_count": 0,
            "pass_rate": None,
            "flagged_samples": [],
            "message": "No sample verdicts returned.",
        }

    pass_rate = round(passed / evaluated, 3)
    status = "passed" if pass_rate >= 0.6 else "warning"
    return {
        "status": status,
        "sampled_count": evaluated,
        "passed_count": passed,
        "pass_rate": pass_rate,
        "flagged_samples": flagged,
        "message": (
            "Sampled QA verification passed."
            if status == "passed"
            else "Potential question-answer offset or mismatch detected in sampled pairs."
        ),
    }
