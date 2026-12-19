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
    extract_chapters_from_text,
    normalize_chapter_key,
)
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)

# 匹配题号：如 "1." / "1、" / "(1)" / "（1）" / "R2-9" / "Q12" / "第1题"
_QUESTION_NO_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"(?:第\s*(\d+)\s*题)"
    r"|(?:[（(]\s*(\d+)\s*[)）])"
    r"|([A-Za-z]\d+(?:-\d+)+)"
    r"|(?:[Qq]\s*(\d+))"
    r"|(\d{1,4})"
    r")\s*[.、:：\-)\s]\s*(.*)$"
)

_ANSWER_LABEL_RE = re.compile(
    r"^(?:【\s*(?:参考)?答案\s*】|(?:参考)?答案\s*[:：]|Answer\s*[:：])\s*(.*)$",
    re.IGNORECASE,
)

_EXPLANATION_SPLIT_RE = re.compile(
    r"(?:【\s*(?:解析|详解|解答|分析)\s*】|(?:解析|详解|解答|分析|Explanation)\s*[:：])",
    re.IGNORECASE,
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
    m_lbl = _ANSWER_LABEL_RE.match(cleaned)
    if m_lbl:
        cleaned = m_lbl.group(1).strip()
    parts = _EXPLANATION_SPLIT_RE.split(cleaned, maxsplit=1)
    ans = parts[0].strip()
    exp = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    return ans, exp


def extract_answer_entries(
    text: str,
    *,
    default_chapter: str | None = None,
) -> list[AnswerEntry]:
    """从独立答案文件或混合文档的答案段提取结构化答案列表。"""
    if not text or not text.strip():
        return []

    chapters = extract_chapters_from_text(text)

    def _chapter_at(pos: int) -> str | None:
        for ch in chapters:
            if ch.start_offset <= pos < ch.end_offset:
                return ch.title
        return default_chapter

    entries: list[AnswerEntry] = []
    current_no: str | None = None
    current_chapter: str | None = default_chapter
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
                    chapter_hint=current_chapter,
                    chapter_key=normalize_chapter_key(current_chapter or ""),
                    question_no=current_no,
                    answer=ans[:2000],
                    explanation=exp[:5000] if exp else None,
                )
            )
        current_no = None
        current_lines = []

    offset = 0
    chapter_offsets = {ch.start_offset for ch in chapters}
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if offset in chapter_offsets:
            _flush()
            current_chapter = _chapter_at(offset)
            offset += len(line)
            continue

        if not stripped:
            offset += len(line)
            continue

        # 支持同行多题简短答案：如 "1. A  2. B  3. C  4. D"
        inline_pairs = re.findall(
            r"(?:^|\s)(\d{1,4})\s*[.、:：]\s*([A-Fa-f]{1,6}|对|错|√|×|True|False|T|F)(?=\s|$)",
            stripped,
        )
        if len(inline_pairs) >= 2:
            _flush()
            ch_here = _chapter_at(offset)
            for num, ans_val in inline_pairs:
                entries.append(
                    AnswerEntry(
                        chapter_hint=ch_here,
                        chapter_key=normalize_chapter_key(ch_here or ""),
                        question_no=normalize_question_no(num),
                        answer=ans_val.strip(),
                        explanation=None,
                    )
                )
            offset += len(line)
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
                current_chapter = _chapter_at(offset)
                if rest:
                    current_lines.append(rest)
                offset += len(line)
                continue

        if current_no is not None:
            current_lines.append(stripped)
        offset += len(line)

    _flush()
    return entries


def match_questions_with_answers(
    problems: list[dict[str, Any]],
    answers: list[AnswerEntry],
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """将独立答案集确定性地匹配回候选题目。

    返回 ``(updated_problems, report_dict, matched_pairs_for_verify)``。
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
                "matched_by_unique_no": 0,
                "unmatched_problems": len(updated),
                "unmatched_answers": len(answers),
                "already_had_answer": sum(1 for p in updated if str(p.get("correct_answer") or "").strip()),
            },
            [],
        )

    # 索引答案：(chapter_key, qno) -> list[int]
    ans_by_ch_no: dict[tuple[str, str], list[int]] = {}
    for idx, entry in enumerate(answers):
        if entry.chapter_key and entry.question_no:
            ans_by_ch_no.setdefault((entry.chapter_key, entry.question_no), []).append(idx)

    used_answer_indices: set[int] = set()
    matched_problem_indices: set[int] = set()
    matched_by_ch_no = 0
    matched_by_unique_no = 0
    matched_pairs: list[dict[str, Any]] = []

    def _apply_match(p_idx: int, a_idx: int, strategy: str) -> None:
        prob = updated[p_idx]
        ans = answers[a_idx]
        had_ans = bool(str(prob.get("correct_answer") or "").strip())
        if not had_ans:
            prob["correct_answer"] = ans.answer
        if not str(prob.get("explanation") or "").strip() and ans.explanation:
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

    # 第一级：(chapter_key, question_no) 精确匹配
    for p_idx, prob in enumerate(updated):
        qno = normalize_question_no(prob.get("question_no")) or extract_question_no_from_text(
            str(prob.get("question") or "")
        )
        ch_key = normalize_chapter_key(str(prob.get("chapter_hint") or ""))
        if not qno or not ch_key:
            continue
        candidates = [i for i in ans_by_ch_no.get((ch_key, qno), []) if i not in used_answer_indices]
        if len(candidates) == 1:
            _apply_match(p_idx, candidates[0], "chapter_and_no")
            matched_by_ch_no += 1

    # 第二级：全局唯一题号匹配（仅当该题号在剩余题集和剩余答案集中均唯一出现，防止跨章错配）
    rem_prob_no: dict[int, str] = {}
    for p_idx, prob in enumerate(updated):
        if p_idx in matched_problem_indices:
            continue
        qno = normalize_question_no(prob.get("question_no")) or extract_question_no_from_text(
            str(prob.get("question") or "")
        )
        if qno:
            rem_prob_no[p_idx] = qno

    prob_no_counts = Counter(rem_prob_no.values())
    rem_ans_by_no: dict[str, list[int]] = {}
    for a_idx, entry in enumerate(answers):
        if a_idx in used_answer_indices or not entry.question_no:
            continue
        rem_ans_by_no.setdefault(entry.question_no, []).append(a_idx)

    for p_idx, qno in rem_prob_no.items():
        if prob_no_counts[qno] != 1:
            continue
        cand = rem_ans_by_no.get(qno) or []
        if len(cand) == 1 and cand[0] not in used_answer_indices:
            _apply_match(p_idx, cand[0], "unique_no")
            matched_by_unique_no += 1

    report = {
        "total_problems": len(updated),
        "total_answers": len(answers),
        "matched_count": len(matched_problem_indices),
        "matched_by_chapter_and_no": matched_by_ch_no,
        "matched_by_unique_no": matched_by_unique_no,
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
