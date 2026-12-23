"""v0.48.0 统一导入中心套卷构建器（R7：单卷 / 多卷成卷与跨卷指纹复用引用）。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.practice import PracticeProblem
from models.problem_set import ProblemSet, ProblemSetSection
from services.practice.annotation import build_problem_content_fingerprint
from services.practice.exam_papers import (
    create_exam_paper_asset,
    group_imported_problems_into_sections,
)
from services.problem_sets.service import validate_and_normalize_paper_config


async def load_existing_fingerprint_map(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
) -> dict[str, uuid.UUID]:
    """加载目标题目集（或课程默认题集）内所有活跃非诊断题的组合指纹 -> problem_id 映射。"""
    rows = (
        await db.execute(
            select(PracticeProblem.id, PracticeProblem.question, PracticeProblem.options).where(
                PracticeProblem.problem_set_id == problem_set_id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).all()
    fp_map: dict[str, uuid.UUID] = {}
    for pid, q, opts in rows:
        fp = build_problem_content_fingerprint(q, opts)
        if fp not in fp_map:
            fp_map[fp] = pid
    return fp_map


def partition_candidates_for_paper_import(
    candidate_problems: list[dict[str, Any]],
    *,
    existing_fp_to_id: dict[str, uuid.UUID],
) -> tuple[list[dict[str, Any]], list[str], dict[str, list[str]]]:
    """将多卷候选题拆分为「需新建的唯一题」与「按分卷组保留顺序的指纹序列」。

    返回：
    - unique_new_items: 未命中已有题库且跨卷去重后的唯一待新建候选题列表（保序）
    - unique_new_fps: 与 unique_new_items 一一对应的指纹列表
    - group_ordered_fps: { group_id: [fp1, fp2, ...] }（单卷内保序去重，跨卷保留各自完整引用）
    """
    unique_new_items: list[dict[str, Any]] = []
    unique_new_fps: list[str] = []
    seen_new_fps: set[str] = set()
    group_ordered_fps: dict[str, list[str]] = {}
    group_seen_fps: dict[str, set[str]] = {}

    for item in candidate_problems:
        if not isinstance(item, dict):
            continue
        fp = build_problem_content_fingerprint(item.get("question"), item.get("options"))
        gid = str(item.get("_paper_group_id") or "__default__")
        g_seen = group_seen_fps.setdefault(gid, set())
        if fp not in g_seen:
            g_seen.add(fp)
            group_ordered_fps.setdefault(gid, []).append(fp)
        if fp not in existing_fp_to_id and fp not in seen_new_fps:
            seen_new_fps.add(fp)
            unique_new_items.append(item)
            unique_new_fps.append(fp)

    return unique_new_items, unique_new_fps, group_ordered_fps


def resolve_paper_group_specs(
    *,
    import_mode: str,
    group_ordered_fps: dict[str, list[str]],
    paper_groups_config: list[dict[str, Any]] | None,
    single_paper_config: dict[str, Any] | None,
    fallback_title: str,
) -> list[dict[str, Any]]:
    """根据 import_mode 与用户配置解析出待落盘的套卷规格清单（每项含 ordered_fps）。"""
    cfg_by_gid = {
        str(g.get("group_id")): g
        for g in (paper_groups_config or [])
        if isinstance(g, dict) and g.get("group_id")
    }

    if import_mode == "single_paper":
        merged_fps: list[str] = []
        seen: set[str] = set()
        for fps in group_ordered_fps.values():
            for fp in fps:
                if fp not in seen:
                    seen.add(fp)
                    merged_fps.append(fp)
        if not merged_fps:
            return []
        cfg = dict(single_paper_config or {})
        if not cfg and paper_groups_config:
            cfg = dict(paper_groups_config[0])
        return [
            {
                "group_id": str(cfg.get("group_id") or "single"),
                "title": str(cfg.get("title") or fallback_title or "导入试卷").strip()[:200],
                "paper_kind": cfg.get("paper_kind") or "past_exam",
                "exam_shield": cfg.get("exam_shield"),
                "duration_minutes": int(cfg.get("duration_minutes") or 90),
                "year": cfg.get("year"),
                "ordered_fps": merged_fps,
            }
        ]

    # multi_paper：按 paper_groups_config 顺序优先，补充未在配置中列出的实际分组
    specs: list[dict[str, Any]] = []
    handled_gids: set[str] = set()
    ordered_gids = [
        str(g.get("group_id"))
        for g in (paper_groups_config or [])
        if isinstance(g, dict) and g.get("group_id")
    ]
    for gid in list(group_ordered_fps.keys()):
        if gid not in ordered_gids:
            ordered_gids.append(gid)

    for idx, gid in enumerate(ordered_gids, start=1):
        if gid in handled_gids:
            continue
        fps = group_ordered_fps.get(gid) or []
        if not fps:
            continue
        handled_gids.add(gid)
        cfg = cfg_by_gid.get(gid) or {}
        specs.append(
            {
                "group_id": gid,
                "title": str(cfg.get("title") or f"{fallback_title} ({idx})").strip()[:200],
                "paper_kind": cfg.get("paper_kind") or "past_exam",
                "exam_shield": cfg.get("exam_shield"),
                "duration_minutes": int(cfg.get("duration_minutes") or 90),
                "year": cfg.get("year"),
                "ordered_fps": fps,
            }
        )
    return specs


async def materialize_imported_papers(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    target_mode: str,
    course_id: uuid.UUID | None,
    target_problem_set: ProblemSet,
    paper_specs: list[dict[str, Any]],
    fp_to_problem_id: dict[str, uuid.UUID],
    source_priority: str,
    source_label: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按解析好的套卷规格创建题目集套卷（ProblemSetSection）或课程试卷（exam_paper）。

    返回：(created_paper_sections, created_course_papers)
    """
    created_paper_sections: list[dict[str, Any]] = []
    created_course_papers: list[dict[str, Any]] = []
    if not paper_specs:
        return created_paper_sections, created_course_papers

    all_pids: list[uuid.UUID] = []
    for spec in paper_specs:
        for fp in spec["ordered_fps"]:
            pid = fp_to_problem_id.get(fp)
            if pid is not None:
                all_pids.append(pid)
    if not all_pids:
        return created_paper_sections, created_course_papers

    prob_rows = (
        await db.execute(
            select(PracticeProblem).where(PracticeProblem.id.in_(list(dict.fromkeys(all_pids))))
        )
    ).scalars().all()
    prob_by_id = {p.id: p for p in prob_rows}

    if target_mode == "course_default" and course_id is not None:
        for spec in paper_specs:
            ordered_pids = [
                fp_to_problem_id[fp]
                for fp in spec["ordered_fps"]
                if fp in fp_to_problem_id and fp_to_problem_id[fp] in prob_by_id
            ]
            if not ordered_pids:
                continue
            sections = group_imported_problems_into_sections(ordered_pids, prob_by_id)
            if not sections:
                continue
            asset = await create_exam_paper_asset(
                db,
                user_id=user_id,
                course_id=course_id,
                title=spec["title"],
                duration_minutes=spec["duration_minutes"],
                sections=sections,
                origin="imported",
                source_label=source_label,
                source_priority=source_priority,
                paper_kind=spec["paper_kind"],
                exam_shield=spec["exam_shield"],
                year=spec.get("year"),
            )
            meta = asset.metadata_ if isinstance(asset.metadata_, dict) else {}
            created_course_papers.append(
                {
                    "id": str(asset.id),
                    "title": asset.title,
                    "problem_count": int(meta.get("total_questions") or len(ordered_pids)),
                    "total_points": float(meta.get("total_points") or 0.0),
                    "paper_kind": meta.get("paper_kind"),
                    "exam_shield": (
                        bool(meta["exam_shield"])
                        if isinstance(meta.get("exam_shield"), bool)
                        else (meta.get("paper_kind") != "practice")
                    ),
                }
            )
        return created_paper_sections, created_course_papers

    # 题目集目标（new_set / existing_set）：创建 ProblemSetSection(section_type="paper")
    max_order = int(
        (
            await db.execute(
                select(func.coalesce(func.max(ProblemSetSection.order_index), -1)).where(
                    ProblemSetSection.problem_set_id == target_problem_set.id
                )
            )
        ).scalar_one()
        or -1
    )
    next_order = max_order + 1

    for spec in paper_specs:
        ordered_pids = [
            fp_to_problem_id[fp]
            for fp in spec["ordered_fps"]
            if fp in fp_to_problem_id and fp_to_problem_id[fp] in prob_by_id
        ]
        if not ordered_pids:
            continue
        sections = group_imported_problems_into_sections(ordered_pids, prob_by_id)
        if not sections:
            continue
        raw_cfg: dict[str, Any] = {
            "origin": "imported",
            "duration_minutes": spec["duration_minutes"],
            "year": spec.get("year"),
            "paper_kind": spec["paper_kind"],
            "exam_shield": spec["exam_shield"],
            "sections": sections,
        }
        normalized_cfg = await validate_and_normalize_paper_config(
            db,
            problem_set_id=target_problem_set.id,
            raw_config=raw_cfg,
        )
        sec_row = ProblemSetSection(
            id=uuid.uuid4(),
            problem_set_id=target_problem_set.id,
            parent_id=None,
            title=spec["title"],
            section_type="paper",
            order_index=next_order,
            paper_config=normalized_cfg,
        )
        next_order += 1
        db.add(sec_row)
        await db.flush()
        created_paper_sections.append(
            {
                "id": str(sec_row.id),
                "title": sec_row.title,
                "problem_count": len(ordered_pids),
                "total_points": float((normalized_cfg or {}).get("total_points") or 0.0),
                "paper_kind": (normalized_cfg or {}).get("paper_kind"),
                "exam_shield": (
                    bool((normalized_cfg or {})["exam_shield"])
                    if isinstance((normalized_cfg or {}).get("exam_shield"), bool)
                    else ((normalized_cfg or {}).get("paper_kind") != "practice")
                ),
            }
        )

    return created_paper_sections, created_course_papers
