"""v0.37.0 导入中心解析问题诊断日志（纯函数、零 DB、零 LLM）。

针对导入预览中的未匹配、抽样告警、无原题号或规则降级题目，结合答案池分布
自动归因并输出结构化诊断日志，帮助用户快速定位 OCR 漏标题/题号冲突/降级问题。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from services.import_center.chapter_alignment import normalize_chapter_key
from services.import_center.qa_matcher import AnswerEntry, normalize_section_type
from services.practice.question_types import normalize_question_type


def _diag_type_bucket(raw: Any) -> str:
    """诊断分组统计键：将 calculation 与 short_answer 合并至同一解答题统计桶，保证分子分母口径一致。"""
    norm_st = normalize_section_type(raw)
    if norm_st in {"calculation", "short_answer"}:
        return "short_answer"
    return norm_st


def _has_valid_options(raw_opts: Any) -> bool:
    if not isinstance(raw_opts, dict) or not raw_opts:
        return False
    return any(str(v or "").strip() for v in raw_opts.values())


def build_import_diagnostic_log(
    problems: list[dict[str, Any]],
    answers: list[AnswerEntry] | None = None,
    qa_verification: dict[str, Any] | None = None,
    *,
    max_items: int = 200,
) -> dict[str, Any]:
    """构建结构化解析诊断日志。

    归因优先级（从高到低）：
    1. ``qa_verify_flagged`` — 抽样语义核验标记为疑似错配；
    2. ``missing_question_no`` — 未匹配答案且缺失原题号（含顺序兜底编号）；
    3. ``missing_sub_group`` — 未匹配答案、题目无分组，但同章答案池含分组条目；
    4. ``answer_subgroup_missing`` — 未匹配答案、题目有分组，但同章答案池该分组/题型答案缺失或远少于题量；
    5. ``missing_answer_entry`` — 未匹配答案、答案池同章无对应题号（疑似 OCR 漏题号/粘连）；
    6. ``llm_degraded_to_rules`` — 该题来自规则降级分块。
    """
    ans_list = list(answers or [])
    has_answer_pool = len(ans_list) > 0

    # 按章节汇总答案池的分组、题型计数与题号集合
    ans_subgroups_by_ch: dict[str, set[str]] = defaultdict(set)
    ans_count_by_ch_sg_type: dict[tuple[str, str, str], int] = Counter()
    ans_nos_by_ch: dict[str, set[str]] = defaultdict(set)
    for entry in ans_list:
        ck = entry.chapter_key or normalize_chapter_key(str(entry.chapter_hint or ""))
        if not ck:
            continue
        if entry.sub_group:
            ans_subgroups_by_ch[ck].add(entry.sub_group)
        norm_st = _diag_type_bucket(entry.section_type)
        if entry.sub_group:
            ans_count_by_ch_sg_type[(ck, entry.sub_group, norm_st)] += 1
        qno = str(entry.question_no or "").strip()
        if qno:
            ans_nos_by_ch[ck].add(qno)

    # 统计每章 (sub_group, norm_type) 的题目数量，用于检测答案池分组缺失/冲突覆盖
    prob_count_by_ch_sg_type: dict[tuple[str, str, str], int] = Counter()
    for prob in problems:
        ck = normalize_chapter_key(str(prob.get("chapter_hint") or ""))
        sg = str(prob.get("sub_group") or "").strip()
        norm_st = _diag_type_bucket(prob.get("section_type") or prob.get("question_type"))
        if ck and sg:
            prob_count_by_ch_sg_type[(ck, sg, norm_st)] += 1

    # 收集抽样核验告警定位（优先 problem_index，其次 (question_no, question_prefix)）
    flagged_by_index: dict[int, str] = {}
    flagged_by_fallback: dict[tuple[str, str], str] = {}
    if isinstance(qa_verification, dict):
        for sample in qa_verification.get("flagged_samples") or []:
            if not isinstance(sample, dict):
                continue
            reason = str(sample.get("reason") or "Potential QA mismatch")
            p_idx = sample.get("problem_index")
            if isinstance(p_idx, int) and not isinstance(p_idx, bool):
                flagged_by_index[p_idx] = reason
            else:
                qno = str(sample.get("question_no") or "").strip()
                qprefix = str(sample.get("question") or "").strip()[:40]
                if qno or qprefix:
                    flagged_by_fallback[(qno, qprefix)] = reason

    all_issues: list[dict[str, Any]] = []
    reason_counts: Counter[str] = Counter()

    for idx, prob in enumerate(problems):
        qno = str(prob.get("question_no") or "").strip()
        qtext = str(prob.get("question") or "").strip()
        chapter_hint = prob.get("chapter_hint")
        ck = normalize_chapter_key(str(chapter_hint or ""))
        sg = str(prob.get("sub_group") or "").strip() or None
        qtype = normalize_question_type(str(prob.get("question_type") or "short_answer"))
        norm_st = _diag_type_bucket(prob.get("section_type") or qtype)
        has_answer = bool(str(prob.get("correct_answer") or "").strip())
        qno_inferred = bool(prob.get("_question_no_inferred"))
        rule_fallback = bool(prob.get("_parsed_by_rule_fallback"))

        reason_code: str | None = None
        severity: str = "warning"
        detail: str = ""

        # 1. 抽样语义核验告警（最高优先级）
        flag_reason = flagged_by_index.get(idx) or flagged_by_fallback.get((qno, qtext[:40]))
        if flag_reason:
            reason_code = "qa_verify_flagged"
            severity = "warning"
            detail = flag_reason
        # 2. 选择题缺少有效选项（无论有无答案）
        elif qtype in {"mc", "select_all"} and not _has_valid_options(prob.get("options")):
            reason_code = "missing_options"
            severity = "warning"
            detail = "选择题未识别到有效选项"
        elif not has_answer:
            if has_answer_pool:
                # 3. 存在独立答案池时的跨文件匹配失败归因
                if not qno or qno_inferred:
                    reason_code = "missing_question_no"
                    severity = "warning"
                    detail = "原题干未识别到明确题号（使用了顺序兜底编号）"
                else:
                    ch_sgs = ans_subgroups_by_ch.get(ck, set()) if ck else set()
                    # 4. 题册无分组，但同章答案池有分组
                    if not sg and ch_sgs:
                        reason_code = "missing_sub_group"
                        severity = "warning"
                        detail = f"同章答案池存在分组（{'/'.join(sorted(ch_sgs))}），但本题无分组标记"
                    # 5. 题目带分组，但同章答案池该分组题型答案数为 0 或显著不足
                    elif sg and ck:
                        ans_cnt = ans_count_by_ch_sg_type.get((ck, sg, norm_st), 0)
                        prob_cnt = prob_count_by_ch_sg_type.get((ck, sg, norm_st), 0)
                        if ans_cnt == 0 or (prob_cnt >= 3 and ans_cnt < prob_cnt * 0.5):
                            reason_code = "answer_subgroup_missing"
                            severity = "warning"
                            detail = f"同章答案池分组 {sg}（{norm_st or qtype}）仅提取到 {ans_cnt} 条答案，对应 {prob_cnt} 道题"
                        else:
                            reason_code = "missing_answer_entry"
                            severity = "warning"
                            detail = f"答案池同章未匹配到题号 #{qno}"
                    else:
                        reason_code = "missing_answer_entry"
                        severity = "warning"
                        detail = f"答案池同章未匹配到题号 #{qno}" if qno else "答案池未匹配到对应答案"
            else:
                # 6. 无独立答案文件但原题未提取到参考答案
                reason_code = "no_answer_extracted"
                severity = "info"
                detail = "原文件未提取到参考答案，可入库后手动补充或上传答案文件"
        elif rule_fallback:
            reason_code = "llm_degraded_to_rules"
            severity = "info"
            detail = "该题来自 LLM 暂停后的规则降级分块"

        if reason_code is None:
            continue

        reason_counts[reason_code] += 1
        if len(all_issues) < max_items:
            all_issues.append(
                {
                    "index": idx + 1,
                    "question_no": qno or None,
                    "chapter_hint": str(chapter_hint) if chapter_hint else None,
                    "sub_group": sg,
                    "question_type": qtype,
                    "question": qtext[:160],
                    "severity": severity,
                    "reason_code": reason_code,
                    "detail": detail,
                }
            )

    total_issues = sum(reason_counts.values())
    summary_by_reason = [
        {"code": code, "count": cnt}
        for code, cnt in reason_counts.most_common()
    ]
    return {
        "total_issues": total_issues,
        "truncated": total_issues > len(all_issues),
        "summary_by_reason": summary_by_reason,
        "items": all_issues,
    }
