"""M1c 概念级 FSRS 幂等回填脚本。

从历史数据反向聚合/补齐 ``concept_mastery`` 的初始统计与 ``due_date``，覆盖三类存量场景：
1. 已存在 ``ConceptMastery`` 但 ``due_date IS NULL``：从 ``next_review_at``（或关联 ``ProblemSRS``）补填；
2. 无 ``ConceptMastery`` 但存在历史 ``PracticeResult``：按题目的 ``knowledge_points`` 反向聚合；
3. 无 ``PracticeResult`` 但存在 ``ProblemSRS``：按关联题的 ``ProblemSRS`` 兜底初始化，防止切换后静默消失。

用法：
  python scripts/backfill_concept_mastery.py --dry-run
  python scripts/backfill_concept_mastery.py --verify-only
  python scripts/backfill_concept_mastery.py --course-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
API_DIR = REPO_ROOT / "apps" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session
from libs.datetime_utils import as_utc
from libs.schedule_clock import due_date_from_scheduled_days, study_day_for
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.loom_mastery import (
    extract_problem_concept_names,
    upsert_backfilled_concept_mastery,
)


async def backfill_concept_mastery(
    db: AsyncSession,
    *,
    course_id: uuid.UUID | None = None,
    dry_run: bool = False,
    verify_only: bool = False,
) -> dict:
    """执行幂等概念掌握度回填并输出结构化对账报告。"""
    node_stmt = select(KnowledgeNode)
    if course_id is not None:
        node_stmt = node_stmt.where(KnowledgeNode.course_id == course_id)
    nodes = (await db.execute(node_stmt)).scalars().all()

    node_by_course_canon: dict[tuple[uuid.UUID, str], KnowledgeNode] = {}
    node_by_id: dict[uuid.UUID, KnowledgeNode] = {}
    for node in nodes:
        node_by_id[node.id] = node
        canon = node.canonical_name or canonicalize_concept_name(node.name)
        if canon:
            node_by_course_canon.setdefault((node.course_id, canon), node)

    prob_stmt = select(PracticeProblem).where(PracticeProblem.is_archived.is_(False))
    if course_id is not None:
        prob_stmt = prob_stmt.where(PracticeProblem.course_id == course_id)
    problems = (await db.execute(prob_stmt)).scalars().all()
    problem_by_id = {p.id: p for p in problems}

    # 建立 problem_id -> 主概念 KnowledgeNode 映射
    problem_to_node: dict[uuid.UUID, KnowledgeNode] = {}
    problems_without_concept = 0
    for p in problems:
        kps = extract_problem_concept_names(p.knowledge_points)
        matched = None
        for kp in kps:
            canon = canonicalize_concept_name(kp)
            if canon and (p.course_id, canon) in node_by_course_canon:
                matched = node_by_course_canon[(p.course_id, canon)]
                break
        if matched is not None:
            problem_to_node[p.id] = matched
        else:
            problems_without_concept += 1

    # 汇总每个 (user_id, knowledge_node_id) 的 PracticeResult 与 ProblemSRS 证据
    problem_ids = list(problem_by_id.keys())
    results_by_pair: dict[tuple[uuid.UUID, uuid.UUID], list[PracticeResult]] = {}
    srs_by_pair: dict[tuple[uuid.UUID, uuid.UUID], list[ProblemSRS]] = {}
    if problem_ids:
        pr_rows = (
            await db.execute(
                select(PracticeResult).where(PracticeResult.problem_id.in_(problem_ids))
            )
        ).scalars().all()
        for pr in pr_rows:
            node = problem_to_node.get(pr.problem_id)
            if node is not None:
                results_by_pair.setdefault((pr.user_id, node.id), []).append(pr)

        srs_rows = (
            await db.execute(
                select(ProblemSRS).where(ProblemSRS.problem_id.in_(problem_ids))
            )
        ).scalars().all()
        for srs in srs_rows:
            node = problem_to_node.get(srs.problem_id)
            if node is not None:
                srs_by_pair.setdefault((srs.user_id, node.id), []).append(srs)

    # 现有 ConceptMastery（用于覆盖 due_date IS NULL 的存量行）
    cm_stmt = select(ConceptMastery)
    if node_by_id:
        cm_stmt = cm_stmt.where(ConceptMastery.knowledge_node_id.in_(list(node_by_id.keys())))
    elif course_id is not None:
        cm_stmt = cm_stmt.where(False)
    existing_masteries = (await db.execute(cm_stmt)).scalars().all()
    existing_by_pair = {(m.user_id, m.knowledge_node_id): m for m in existing_masteries}

    all_pairs = set(existing_by_pair.keys()) | set(results_by_pair.keys()) | set(srs_by_pair.keys())

    created = 0
    updated_due_date = 0
    unchanged = 0
    null_due_before = sum(1 for m in existing_masteries if m.due_date is None and m.next_review_at is not None)

    if not verify_only:
        for uid, kn_id in sorted(all_pairs, key=lambda pair: (str(pair[0]), str(pair[1]))):
            existing = existing_by_pair.get((uid, kn_id))
            prs = results_by_pair.get((uid, kn_id), [])
            srs_list = srs_by_pair.get((uid, kn_id), [])

            # 统计练习次数与掌握度
            if prs:
                practice_count = len(prs)
                correct_count = sum(1 for r in prs if r.is_correct)
                wrong_count = practice_count - correct_count
                mastery_score = max(0.05, min(0.95, correct_count / practice_count))
                answered_times = [as_utc(r.answered_at) for r in prs if r.answered_at is not None]
                last_practiced = max(answered_times) if answered_times else None
            elif srs_list:
                practice_count = sum(s.total_reviews or 0 for s in srs_list)
                correct_count = sum(s.total_correct or 0 for s in srs_list)
                wrong_count = max(0, practice_count - correct_count)
                mastery_score = (
                    max(0.05, min(0.95, correct_count / practice_count))
                    if practice_count > 0
                    else 0.3
                )
                rev_times = [as_utc(s.last_reviewed_at) for s in srs_list if s.last_reviewed_at is not None]
                last_practiced = max(rev_times) if rev_times else None
            elif existing is not None:
                practice_count = existing.practice_count or 0
                correct_count = existing.correct_count or 0
                wrong_count = existing.wrong_count or 0
                mastery_score = existing.mastery_score or 0.0
                last_practiced = as_utc(existing.last_practiced_at) if existing.last_practiced_at else None
            else:
                continue

            # 推导 next_review_at / stability / difficulty / due_date
            srs_due_times = [as_utc(s.next_review_at) for s in srs_list if s.next_review_at is not None]
            srs_stabilities = [float(s.fsrs_stability) for s in srs_list if (s.fsrs_stability or 0.0) > 0]
            srs_difficulties = [float(s.fsrs_difficulty) for s in srs_list if (s.fsrs_difficulty or 0.0) > 0]

            if existing is not None and existing.next_review_at is not None:
                next_review_at = as_utc(existing.next_review_at)
                due_date = study_day_for(next_review_at)
            elif srs_due_times:
                next_review_at = min(srs_due_times)
                due_date = study_day_for(next_review_at)
            elif last_practiced is not None:
                next_review_at = last_practiced + timedelta(days=1)
                due_date = due_date_from_scheduled_days(last_practiced, 1)
            else:
                next_review_at = None
                due_date = None

            stability_days = (
                min(srs_stabilities)
                if srs_stabilities
                else (existing.stability_days if (existing and existing.stability_days) else 1.0)
            )
            fsrs_difficulty = (
                sum(srs_difficulties) / len(srs_difficulties)
                if srs_difficulties
                else 5.0
            )

            status = await upsert_backfilled_concept_mastery(
                db,
                user_id=uid,
                knowledge_node_id=kn_id,
                practice_count=practice_count,
                correct_count=correct_count,
                wrong_count=wrong_count,
                mastery_score=mastery_score,
                stability_days=stability_days,
                fsrs_difficulty=fsrs_difficulty,
                last_practiced_at=last_practiced,
                next_review_at=next_review_at,
                due_date=due_date,
            )
            if status == "created":
                created += 1
            elif status == "updated_due_date":
                updated_due_date += 1
            else:
                unchanged += 1

        await db.flush()

    # 最终核对统计
    post_masteries = (await db.execute(cm_stmt)).scalars().all()
    null_due_after = sum(1 for m in post_masteries if m.due_date is None and m.next_review_at is not None)
    concepts_with_problems = {node.id for node in problem_to_node.values()}
    concepts_without_problem = sum(1 for nid in node_by_id if nid not in concepts_with_problems)

    if dry_run and not verify_only:
        await db.rollback()
    elif not verify_only:
        await db.commit()

    return {
        "mode": "verify_only" if verify_only else ("dry_run" if dry_run else "apply"),
        "course_id": str(course_id) if course_id else None,
        "knowledge_nodes": len(node_by_id),
        "active_problems": len(problems),
        "problems_without_concept": problems_without_concept,
        "concepts_without_problem": concepts_without_problem,
        "created": created,
        "updated_due_date": updated_due_date,
        "unchanged": unchanged,
        "null_due_with_next_review_before": null_due_before,
        "null_due_with_next_review_after": null_due_after,
        "zero_null_due_gate_passed": null_due_after == 0,
    }


async def _main() -> int:
    parser = argparse.ArgumentParser(description="Backfill ConceptMastery due_date and initial FSRS stats.")
    parser.add_argument("--course-id", type=str, default=None, help="Restrict backfill to one course UUID.")
    parser.add_argument("--dry-run", action="store_true", help="Run backfill inside a rolled-back transaction.")
    parser.add_argument("--verify-only", action="store_true", help="Check current state without writing.")
    args = parser.parse_args()

    cid = uuid.UUID(args.course_id) if args.course_id else None
    async with async_session() as db:
        report = await backfill_concept_mastery(
            db,
            course_id=cid,
            dry_run=args.dry_run,
            verify_only=args.verify_only,
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["zero_null_due_gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
