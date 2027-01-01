"""v0.48.0 Fork 上游差异对比与轻量勘误拉取引擎（R9 Pull Upstream）。

安全护栏：
1. 仅限目标 Fork 题集的可编辑者调用；
2. 严格尊重墓碑（deleted_section_ids、ignored_problem_ids 及失效 section_map 映射），绝不复活用户已删内容；
3. 仅对「本地未修改题」（current_hash == cloned_content_hash）应用上游勘误，本地已改题明确跳过；
4. 已映射的既有本地套卷不自动覆写，防止破坏用户本地组卷调整；
5. 按 set_id 维度加 asyncio.Lock 防止连续双击重复克隆；
6. 绝不触碰用户作答历史、错题本、SRS 与个人模考保护覆盖。
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from typing import Any
import uuid
import weakref

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models.practice import PracticeProblem
from models.problem_set import ProblemSet, ProblemSetSection
from models.user import User
from services.problem_sets.access import (
    can_read_problem_set,
    get_problem_set_for_edit_or_404,
)
from services.problem_sets.mounting import compute_fork_content_hash
from services.problem_sets.service import validate_and_normalize_paper_config

_UPSTREAM_PULL_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _get_pull_lock(set_id: uuid.UUID) -> asyncio.Lock:
    key = str(set_id)
    lock = _UPSTREAM_PULL_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _UPSTREAM_PULL_LOCKS[key] = lock
    return lock


def _parse_uuid(raw: Any) -> uuid.UUID | None:
    if isinstance(raw, uuid.UUID):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return uuid.UUID(raw.strip())
        except ValueError:
            return None
    return None


def _paper_problem_id_sequence(paper_config: Any) -> list[str]:
    if not isinstance(paper_config, dict):
        return []
    out: list[str] = []
    for sec in paper_config.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        for pid in sec.get("problem_ids") or []:
            s = str(pid).strip()
            if s:
                out.append(s)
    return out


async def _compute_diff_internal(
    db: AsyncSession,
    *,
    ps: ProblemSet,
    user: User,
) -> dict[str, Any]:
    meta = ps.metadata_ if isinstance(ps.metadata_, dict) else {}
    raw_sync = meta.get("upstream_sync") if isinstance(meta.get("upstream_sync"), dict) else None
    forked_from_id = _parse_uuid(
        (raw_sync or {}).get("forked_from_id") or meta.get("forked_from_id")
    )
    forked_from_title = str(
        (raw_sync or {}).get("forked_from_title") or meta.get("forked_from_title") or ""
    ).strip() or None
    last_synced_at = (raw_sync or {}).get("last_synced_at")

    base_resp: dict[str, Any] = {
        "problem_set_id": str(ps.id),
        "status": "not_a_fork",
        "forked_from_id": str(forked_from_id) if forked_from_id else None,
        "forked_from_title": forked_from_title,
        "last_synced_at": last_synced_at,
        "new_sections": [],
        "new_problems": [],
        "errata_safe_updates": [],
        "errata_skipped_local_modified": [],
        "existing_paper_changed_count": 0,
        "existing_paper_changed_titles": [],
        "summary": {
            "new_section_count": 0,
            "new_problem_count": 0,
            "errata_safe_count": 0,
            "errata_skipped_count": 0,
        },
        # 内部执行句柄（序列化给 API 前由调用方剥离）
        "_internal": None,
    }

    if forked_from_id is None:
        return base_resp

    if raw_sync is None:
        base_resp["status"] = "legacy_fork_no_lineage"
        return base_resp

    src = await db.get(ProblemSet, forked_from_id)
    if src is None or src.is_archived or not can_read_problem_set(src, user):
        base_resp["status"] = "upstream_unavailable"
        return base_resp

    base_resp["forked_from_title"] = src.title

    raw_sec_map = raw_sync.get("section_map") if isinstance(raw_sync.get("section_map"), dict) else {}
    deleted_section_ids: set[str] = {
        str(x) for x in (raw_sync.get("deleted_section_ids") or []) if x
    }
    ignored_problem_ids: set[str] = {
        str(x) for x in (raw_sync.get("ignored_problem_ids") or []) if x
    }

    # 加载本地所有活跃节，识别失效映射并纳入有效墓碑集合
    local_sections = list(
        (
            await db.execute(
                select(ProblemSetSection).where(ProblemSetSection.problem_set_id == ps.id)
            )
        ).scalars().all()
    )
    local_sec_by_id = {str(s.id): s for s in local_sections}
    live_section_map: dict[str, str] = {}
    stale_mapped_up_ids: set[str] = set()
    for up_sid, loc_sid in raw_sec_map.items():
        up_key = str(up_sid)
        loc_key = str(loc_sid)
        if loc_key in local_sec_by_id:
            live_section_map[up_key] = loc_key
        else:
            stale_mapped_up_ids.add(up_key)

    effective_deleted_section_ids = deleted_section_ids | stale_mapped_up_ids

    # 加载上游所有节
    upstream_sections = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(ProblemSetSection.problem_set_id == src.id)
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        ).scalars().all()
    )

    new_section_objs: list[ProblemSetSection] = []
    for up_sec in upstream_sections:
        up_sid = str(up_sec.id)
        if up_sid in live_section_map or up_sid in effective_deleted_section_ids:
            continue
        new_section_objs.append(up_sec)

    # 加载本地所有活跃非诊断题，建立 cloned_from_problem_id -> local PracticeProblem 索引
    local_problems = list(
        (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).scalars().all()
    )
    local_by_upstream_id: dict[str, PracticeProblem] = {}
    for lp in local_problems:
        lmeta = lp.problem_metadata if isinstance(lp.problem_metadata, dict) else {}
        src_pid = str(lmeta.get("cloned_from_problem_id") or "").strip()
        if src_pid and src_pid not in local_by_upstream_id:
            local_by_upstream_id[src_pid] = lp

    # 加载上游所有活跃非诊断题
    upstream_problems = list(
        (
            await db.execute(
                select(PracticeProblem)
                .where(
                    PracticeProblem.problem_set_id == src.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
                .order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        ).scalars().all()
    )

    new_problem_objs: list[PracticeProblem] = []
    errata_safe_pairs: list[tuple[PracticeProblem, PracticeProblem, str]] = []
    errata_skipped_items: list[dict[str, Any]] = []

    for up_p in upstream_problems:
        up_pid = str(up_p.id)
        if up_pid in ignored_problem_ids:
            continue
        local_p = local_by_upstream_id.get(up_pid)
        if local_p is None:
            # 若该上游题属于用户已删章节，则不复活
            if up_p.section_id is not None and str(up_p.section_id) in effective_deleted_section_ids:
                continue
            new_problem_objs.append(up_p)
            continue

        up_hash = compute_fork_content_hash(
            up_p.question, up_p.options, up_p.correct_answer, up_p.explanation
        )
        local_hash = compute_fork_content_hash(
            local_p.question, local_p.options, local_p.correct_answer, local_p.explanation
        )
        if up_hash == local_hash:
            continue

        lmeta = local_p.problem_metadata if isinstance(local_p.problem_metadata, dict) else {}
        baseline_hash = str(lmeta.get("cloned_content_hash") or "").strip()
        if baseline_hash and local_hash == baseline_hash and up_hash != baseline_hash:
            errata_safe_pairs.append((local_p, up_p, up_hash))
        else:
            errata_skipped_items.append(
                {
                    "local_problem_id": str(local_p.id),
                    "upstream_problem_id": up_pid,
                    "question_preview": (local_p.question or "")[:100],
                    "reason": "local_modified" if baseline_hash else "missing_baseline_hash",
                }
            )

    # 检测已映射且未删的既有套卷在上游是否有题目编排变更（仅提示，不自动覆写）
    existing_paper_changed_titles: list[str] = []
    for up_sec in upstream_sections:
        if up_sec.section_type != "paper":
            continue
        up_sid = str(up_sec.id)
        loc_sid = live_section_map.get(up_sid)
        if not loc_sid:
            continue
        loc_sec = local_sec_by_id.get(loc_sid)
        if loc_sec is None:
            continue
        up_seq = _paper_problem_id_sequence(up_sec.paper_config)
        # 将上游序列映射到当前本地已知题 ID 后对比长度/成员差异
        mapped_up_seq = [
            str(local_by_upstream_id[pid].id)
            for pid in up_seq
            if pid in local_by_upstream_id and pid not in ignored_problem_ids
        ]
        loc_seq = _paper_problem_id_sequence(loc_sec.paper_config)
        has_unmapped_new = any(
            pid not in local_by_upstream_id and pid not in ignored_problem_ids
            for pid in up_seq
        )
        if has_unmapped_new or mapped_up_seq != loc_seq:
            existing_paper_changed_titles.append(loc_sec.title)

    base_resp["new_sections"] = [
        {
            "upstream_section_id": str(s.id),
            "title": s.title,
            "section_type": s.section_type,
        }
        for s in new_section_objs
    ]
    base_resp["new_problems"] = [
        {
            "upstream_problem_id": str(p.id),
            "question_type": p.question_type,
            "question_preview": (p.question or "")[:100],
        }
        for p in new_problem_objs
    ]
    base_resp["errata_safe_updates"] = [
        {
            "local_problem_id": str(lp.id),
            "upstream_problem_id": str(up.id),
            "question_preview": (up.question or "")[:100],
        }
        for lp, up, _h in errata_safe_pairs
    ]
    base_resp["errata_skipped_local_modified"] = errata_skipped_items
    base_resp["existing_paper_changed_count"] = len(existing_paper_changed_titles)
    base_resp["existing_paper_changed_titles"] = existing_paper_changed_titles
    base_resp["summary"] = {
        "new_section_count": len(new_section_objs),
        "new_problem_count": len(new_problem_objs),
        "errata_safe_count": len(errata_safe_pairs),
        "errata_skipped_count": len(errata_skipped_items),
    }

    has_actionable = bool(new_section_objs or new_problem_objs or errata_safe_pairs)
    base_resp["status"] = "updates_available" if has_actionable else "up_to_date"
    base_resp["_internal"] = {
        "src": src,
        "live_section_map": live_section_map,
        "effective_deleted_section_ids": effective_deleted_section_ids,
        "ignored_problem_ids": ignored_problem_ids,
        "local_by_upstream_id": local_by_upstream_id,
        "new_section_objs": new_section_objs,
        "new_problem_objs": new_problem_objs,
        "errata_safe_pairs": errata_safe_pairs,
    }
    return base_resp


async def get_upstream_diff(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
) -> dict[str, Any]:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    res = await _compute_diff_internal(db, ps=ps, user=user)
    res.pop("_internal", None)
    return res


def _topological_sort_sections(sections: list[ProblemSetSection]) -> list[ProblemSetSection]:
    by_id = {s.id: s for s in sections}
    visited: set[uuid.UUID] = set()
    ordered: list[ProblemSetSection] = []

    def _visit(sec: ProblemSetSection, stack: set[uuid.UUID]) -> None:
        if sec.id in visited or sec.id in stack:
            return
        stack.add(sec.id)
        if sec.parent_id is not None and sec.parent_id in by_id:
            _visit(by_id[sec.parent_id], stack)
        stack.discard(sec.id)
        visited.add(sec.id)
        ordered.append(sec)

    for s in sections:
        _visit(s, set())
    return ordered


async def pull_upstream_updates(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    pull_new_sections: bool = True,
    pull_new_problems: bool = True,
    apply_safe_errata: bool = True,
) -> dict[str, Any]:
    """事务性拉取上游新内容与未修改题安全勘误（按 set_id 加锁防并发双击重复克隆）。"""
    lock = _get_pull_lock(problem_set_id)
    async with lock:
        ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
        diff = await _compute_diff_internal(db, ps=ps, user=user)
        internal = diff.pop("_internal", None)
        status = diff["status"]
        if status in ("not_a_fork", "legacy_fork_no_lineage", "upstream_unavailable") or internal is None:
            return {
                "problem_set_id": str(ps.id),
                "status": status,
                "sections_pulled": 0,
                "problems_pulled": 0,
                "errata_applied": 0,
                "errata_skipped_local_modified": diff["summary"]["errata_skipped_count"],
                "last_synced_at": diff["last_synced_at"],
            }

        src: ProblemSet = internal["src"]
        live_section_map: dict[str, str] = dict(internal["live_section_map"])
        effective_deleted_section_ids: set[str] = set(internal["effective_deleted_section_ids"])
        ignored_problem_ids: set[str] = set(internal["ignored_problem_ids"])
        local_by_upstream_id: dict[str, PracticeProblem] = internal["local_by_upstream_id"]
        new_section_objs: list[ProblemSetSection] = internal["new_section_objs"]
        new_problem_objs: list[PracticeProblem] = internal["new_problem_objs"]
        errata_safe_pairs: list[tuple[PracticeProblem, PracticeProblem, str]] = internal["errata_safe_pairs"]

        now_utc = datetime.now(timezone.utc)
        sections_pulled = 0
        problems_pulled = 0
        errata_applied = 0

        # 1. 先按拓扑序创建新增章节/套卷（套卷 paper_config 待新题 flush 后再重映射）
        newly_created_papers: list[tuple[ProblemSetSection, ProblemSetSection]] = []
        if pull_new_sections and new_section_objs:
            max_sec_order = int(
                (
                    await db.execute(
                        select(func.coalesce(func.max(ProblemSetSection.order_index), -1)).where(
                            ProblemSetSection.problem_set_id == ps.id
                        )
                    )
                ).scalar_one()
                or -1
            )
            next_sec_order = max_sec_order + 1
            for up_sec in _topological_sort_sections(new_section_objs):
                mapped_parent_id: uuid.UUID | None = None
                if up_sec.section_type == "chapter" and up_sec.parent_id is not None:
                    up_parent_str = str(up_sec.parent_id)
                    if up_parent_str not in effective_deleted_section_ids:
                        loc_parent_str = live_section_map.get(up_parent_str)
                        if loc_parent_str:
                            mapped_parent_id = _parse_uuid(loc_parent_str)
                new_sec = ProblemSetSection(
                    id=uuid.uuid4(),
                    problem_set_id=ps.id,
                    parent_id=mapped_parent_id,
                    title=up_sec.title,
                    section_type=up_sec.section_type,
                    order_index=next_sec_order,
                    paper_config=None,
                )
                next_sec_order += 1
                db.add(new_sec)
                live_section_map[str(up_sec.id)] = str(new_sec.id)
                sections_pulled += 1
                if up_sec.section_type == "paper":
                    newly_created_papers.append((new_sec, up_sec))
            await db.flush()

        # 2. 克隆上游新增题目（写入完整血缘与最新内容哈希）
        upstream_to_local_pid: dict[str, uuid.UUID] = {
            up_pid: lp.id for up_pid, lp in local_by_upstream_id.items()
        }
        if pull_new_problems and new_problem_objs:
            max_prob_order = int(
                (
                    await db.execute(
                        select(func.coalesce(func.max(PracticeProblem.order_index), -1)).where(
                            PracticeProblem.problem_set_id == ps.id
                        )
                    )
                ).scalar_one()
                or -1
            )
            next_prob_order = max_prob_order + 1
            for up_p in new_problem_objs:
                mapped_sec_id: uuid.UUID | None = None
                if up_p.section_id is not None:
                    loc_sid = live_section_map.get(str(up_p.section_id))
                    if loc_sid:
                        mapped_sec_id = _parse_uuid(loc_sid)
                up_hash = compute_fork_content_hash(
                    up_p.question, up_p.options, up_p.correct_answer, up_p.explanation
                )
                base_meta = copy.deepcopy(up_p.problem_metadata) if isinstance(up_p.problem_metadata, dict) else {}
                base_meta["cloned_from_problem_id"] = str(up_p.id)
                base_meta["cloned_from_set_id"] = str(src.id)
                base_meta["cloned_content_hash"] = up_hash
                new_p = PracticeProblem(
                    id=uuid.uuid4(),
                    course_id=None,
                    problem_set_id=ps.id,
                    section_id=mapped_sec_id,
                    content_node_id=None,
                    question_type=up_p.question_type,
                    question=up_p.question,
                    options=copy.deepcopy(up_p.options) if up_p.options is not None else None,
                    correct_answer=up_p.correct_answer,
                    explanation=up_p.explanation,
                    order_index=next_prob_order,
                    knowledge_points=list(up_p.knowledge_points) if up_p.knowledge_points else None,
                    source=up_p.source,
                    difficulty_layer=up_p.difficulty_layer,
                    problem_metadata=base_meta,
                    parent_problem_id=None,
                    is_diagnostic=False,
                    is_archived=False,
                )
                next_prob_order += 1
                db.add(new_p)
                upstream_to_local_pid[str(up_p.id)] = new_p.id
                problems_pulled += 1
            # 必须先 flush 再校验新套卷的 paper_config 引用
            await db.flush()

        # 3. 对本轮新拉取的套卷重映射 paper_config.sections[].problem_ids 并清洗 legacy_asset_id
        for new_paper_sec, up_paper_sec in newly_created_papers:
            if not isinstance(up_paper_sec.paper_config, dict):
                continue
            remapped_cfg = copy.deepcopy(up_paper_sec.paper_config)
            remapped_cfg.pop("legacy_asset_id", None)
            remapped_sections: list[dict[str, Any]] = []
            for raw_s in remapped_cfg.get("sections") or []:
                if not isinstance(raw_s, dict):
                    continue
                new_pids: list[str] = []
                for old_pid in raw_s.get("problem_ids") or []:
                    old_str = str(old_pid).strip()
                    if not old_str or old_str in ignored_problem_ids:
                        continue
                    mapped_pid = upstream_to_local_pid.get(old_str)
                    if mapped_pid is not None:
                        new_pids.append(str(mapped_pid))
                if new_pids:
                    remapped_sections.append({**raw_s, "problem_ids": new_pids})
            if remapped_sections:
                remapped_cfg["sections"] = remapped_sections
                new_paper_sec.paper_config = await validate_and_normalize_paper_config(
                    db,
                    problem_set_id=ps.id,
                    raw_config=remapped_cfg,
                )
            else:
                remapped_cfg["sections"] = []
                remapped_cfg["total_points"] = 0.0
                new_paper_sec.paper_config = remapped_cfg

        # 4. 仅对本地未修改题应用上游勘误，并刷新 cloned_content_hash
        if apply_safe_errata and errata_safe_pairs:
            for local_p, up_p, up_hash in errata_safe_pairs:
                local_p.question = up_p.question
                local_p.options = copy.deepcopy(up_p.options) if up_p.options is not None else None
                local_p.correct_answer = up_p.correct_answer
                local_p.explanation = up_p.explanation
                if up_p.knowledge_points is not None:
                    local_p.knowledge_points = list(up_p.knowledge_points)
                lmeta = dict(local_p.problem_metadata) if isinstance(local_p.problem_metadata, dict) else {}
                lmeta["cloned_content_hash"] = up_hash
                local_p.problem_metadata = lmeta
                flag_modified(local_p, "problem_metadata")
                errata_applied += 1

        # 5. 更新 upstream_sync（持久化清理后的 section_map 与 deleted_section_ids）
        meta = dict(ps.metadata_) if isinstance(ps.metadata_, dict) else {}
        sync_obj = dict(meta.get("upstream_sync") or {})
        sync_obj["forked_from_id"] = str(src.id)
        sync_obj["forked_from_title"] = src.title
        sync_obj["section_map"] = live_section_map
        sync_obj["deleted_section_ids"] = sorted(effective_deleted_section_ids)
        sync_obj["ignored_problem_ids"] = sorted(ignored_problem_ids)
        sync_obj["last_synced_at"] = now_utc.isoformat()
        meta["forked_from_id"] = str(src.id)
        meta["forked_from_title"] = src.title
        meta["upstream_sync"] = sync_obj
        ps.metadata_ = meta
        ps.updated_at = now_utc
        flag_modified(ps, "metadata_")

        await db.commit()
        return {
            "problem_set_id": str(ps.id),
            "status": "synced",
            "sections_pulled": sections_pulled,
            "problems_pulled": problems_pulled,
            "errata_applied": errata_applied,
            "errata_skipped_local_modified": diff["summary"]["errata_skipped_count"],
            "last_synced_at": sync_obj["last_synced_at"],
        }
