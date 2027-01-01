"""题目集（ProblemSet）核心 CRUD、分组（章节/套卷）管理、题目列表与用户偏好服务。"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import case, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from libs.sql_utils import chunked_values
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem, PracticeResult
from models.problem_set import (
    CourseProblemSet,
    ProblemSet,
    ProblemSetSection,
    UserProblemSetPreference,
)
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.guest import is_guest_user
from services.auth.roles import is_admin_user
from services.loom_mastery import extract_problem_concept_names
from services.practice.annotation import (
    build_practice_problem,
    normalize_mc_answer,
    normalize_question_options,
    normalize_tf_answer,
)
from services.practice.question_types import (
    expand_question_types_aliases,
    get_question_type_spec,
    normalize_question_type,
)
from services.practice.source_policy import (
    SOURCE_IMPORTED,
    SOURCE_PRIORITY_ORDER,
    VALID_SOURCE_PRIORITIES,
    extract_note_coverage,
    normalize_source_label,
    problem_bank_status,
    problem_source_category,
    problem_source_label,
    problem_source_priority,
    problem_source_weight,
)
from services.practice.exam_shield import (
    SHIELD_TARGET_SECTION,
    clean_paper_kind_and_shield,
    compute_exam_shield_context,
    compute_paper_shield_states,
    delete_paper_preferences,
    extract_config_problem_ids,
)
from services.problem_sets.access import (
    VALID_ORGANIZATION_MODES,
    VALID_SECTION_TYPES,
    can_edit_problem_set,
    can_moderate_problem_set,
    get_problem_set_for_edit_or_404,
    get_problem_set_for_moderate_or_404,
    get_problem_set_for_read_or_404,
    validate_visibility_change,
)


def _clean_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        s = str(t or "").strip()[:40]
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out[:20]


def _normalize_paper_config(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    sections_in = raw.get("sections") if isinstance(raw.get("sections"), list) else []
    cleaned_sections: list[dict[str, Any]] = []
    computed_total = 0.0
    for idx, sec in enumerate(sections_in, start=1):
        if not isinstance(sec, dict):
            continue
        pids: list[str] = []
        seen_pids: set[str] = set()
        for raw_pid in sec.get("problem_ids") or []:
            try:
                pid_str = str(uuid.UUID(str(raw_pid)))
            except ValueError:
                continue
            if pid_str not in seen_pids:
                seen_pids.add(pid_str)
                pids.append(pid_str)
        pts = round(float(sec.get("points_per_question", 1.0) or 1.0), 2)
        computed_total += len(pids) * pts
        target_cnt = sec.get("target_count")
        cleaned_target = int(target_cnt) if isinstance(target_cnt, int) and 1 <= target_cnt <= 200 else None
        cleaned_sections.append(
            {
                "id": str(sec.get("id") or f"sec-{idx}"),
                "title": str(sec.get("title") or f"Section {idx}")[:200],
                "question_type": normalize_question_type(str(sec.get("question_type") or "mc")),
                "points_per_question": pts,
                "target_count": cleaned_target,
                "problem_ids": pids,
            }
        )
    if cleaned_sections:
        total_pts = round(computed_total, 2)
    else:
        raw_total = raw.get("total_points")
        total_pts = round(float(raw_total), 2) if raw_total is not None else 0.0
    return {
        "duration_minutes": raw.get("duration_minutes"),
        "total_points": total_pts,
        "year": raw.get("year"),
        "source_label": raw.get("source_label"),
        "origin": raw.get("origin") or "manual",
        "legacy_asset_id": raw.get("legacy_asset_id"),
        **clean_paper_kind_and_shield(raw),
        "sections": cleaned_sections,
    }


async def validate_and_normalize_paper_config(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    raw_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """严格校验并规范化 section_type='paper' 的 paper_config（归属、去重、数值范围与权威总分）。"""
    if raw_config is None:
        return None

    duration = raw_config.get("duration_minutes")
    if duration is not None:
        if not isinstance(duration, int) or duration < 5 or duration > 600:
            raise ValidationError("duration_minutes must be an integer between 5 and 600.")

    year = raw_config.get("year")
    if year is not None:
        if not isinstance(year, int) or year < 1900 or year > 2100:
            raise ValidationError("year must be an integer between 1900 and 2100.")

    sections_in = raw_config.get("sections") if isinstance(raw_config.get("sections"), list) else []
    cleaned_sections: list[dict[str, Any]] = []
    global_seen: set[uuid.UUID] = set()
    all_pids: list[uuid.UUID] = []
    computed_total = 0.0

    for idx, sec in enumerate(sections_in, start=1):
        if not isinstance(sec, dict):
            continue
        sec_title = str(sec.get("title") or "").strip()[:200]
        if not sec_title:
            raise ValidationError(f"Paper section #{idx} title cannot be empty.")
        raw_pts = sec.get("points_per_question", 1.0)
        try:
            pts = float(raw_pts)
        except (TypeError, ValueError) as exc:
            raise ValidationError("points_per_question must be a valid number.") from exc
        if not math.isfinite(pts) or pts <= 0 or pts > 200:
            raise ValidationError("points_per_question must be a finite number in (0, 200].")
        pts = round(pts, 2)

        raw_target = sec.get("target_count")
        cleaned_target: int | None = None
        if raw_target is not None:
            if not isinstance(raw_target, int) or raw_target < 1 or raw_target > 200:
                raise ValidationError("target_count must be an integer between 1 and 200.")
            cleaned_target = raw_target

        sec_pids: list[str] = []
        for raw_pid in sec.get("problem_ids") or []:
            try:
                pid = uuid.UUID(str(raw_pid))
            except ValueError as exc:
                raise ValidationError(f"Invalid problem_id '{raw_pid}' in paper_config.") from exc
            if pid in global_seen:
                raise ValidationError(f"Duplicate problem_id '{pid}' across sections in the same paper.")
            global_seen.add(pid)
            all_pids.append(pid)
            sec_pids.append(str(pid))

        computed_total += len(sec_pids) * pts
        cleaned_sections.append(
            {
                "id": str(sec.get("id") or f"sec-{idx}"),
                "title": sec_title,
                "question_type": normalize_question_type(str(sec.get("question_type") or "mc")),
                "points_per_question": pts,
                "target_count": cleaned_target,
                "problem_ids": sec_pids,
            }
        )

    if all_pids:
        found_ids = set(
            (
                await db.execute(
                    select(PracticeProblem.id).where(
                        PracticeProblem.problem_set_id == problem_set_id,
                        PracticeProblem.id.in_(all_pids),
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        missing = [str(pid) for pid in all_pids if pid not in found_ids]
        if missing:
            raise ValidationError(
                f"Some problems do not belong to this problem set or are archived/diagnostic: {missing[:3]}"
            )

    if cleaned_sections:
        total_pts = round(computed_total, 2)
    else:
        raw_total = raw_config.get("total_points")
        if raw_total is not None:
            try:
                t_val = float(raw_total)
            except (TypeError, ValueError) as exc:
                raise ValidationError("total_points must be a valid number.") from exc
            if not math.isfinite(t_val) or t_val < 0 or t_val > 10000:
                raise ValidationError("total_points must be in [0, 10000].")
            total_pts = round(t_val, 2)
        else:
            total_pts = 0.0

    src_label = raw_config.get("source_label")
    cleaned_label = str(src_label).strip()[:120] if isinstance(src_label, str) and src_label.strip() else None
    return {
        "duration_minutes": duration,
        "total_points": total_pts,
        "year": year,
        "source_label": cleaned_label,
        "origin": str(raw_config.get("origin") or "manual")[:30],
        "legacy_asset_id": raw_config.get("legacy_asset_id"),
        **clean_paper_kind_and_shield(raw_config),
        "sections": cleaned_sections,
    }


def count_paper_section_problems(sec: ProblemSetSection, direct_count: int) -> int:
    if sec.section_type == "paper" and isinstance(sec.paper_config, dict):
        secs = sec.paper_config.get("sections")
        if isinstance(secs, list) and secs:
            unique_pids: set[str] = set()
            for s in secs:
                if isinstance(s, dict):
                    for pid in s.get("problem_ids") or []:
                        unique_pids.add(str(pid))
            if unique_pids:
                return len(unique_pids)
    return direct_count


def compute_section_rollup_counts(
    sec_rows: list[ProblemSetSection],
    direct_counts: dict[uuid.UUID, int],
) -> dict[uuid.UUID, int]:
    """计算题目集各分组展示题数：章节节点自动向下汇总自身 + 全部子孙章节，套卷保持 paper_config 去重题数。"""
    chapter_children: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    chapter_ids: set[uuid.UUID] = set()
    for sec in sec_rows:
        if sec.section_type == "chapter":
            chapter_ids.add(sec.id)
    for sec in sec_rows:
        if sec.section_type == "chapter" and sec.parent_id in chapter_ids and sec.parent_id != sec.id:
            chapter_children[sec.parent_id].append(sec.id)

    memo: dict[uuid.UUID, int] = {}

    def _chapter_total(sid: uuid.UUID, visiting: set[uuid.UUID]) -> int:
        if sid in memo:
            return memo[sid]
        if sid in visiting:
            return 0
        visiting.add(sid)
        total = direct_counts.get(sid, 0)
        for cid in chapter_children.get(sid, ()):
            total += _chapter_total(cid, visiting)
        visiting.remove(sid)
        memo[sid] = total
        return total

    out: dict[uuid.UUID, int] = {}
    for sec in sec_rows:
        if sec.section_type == "chapter":
            out[sec.id] = _chapter_total(sec.id, set())
        else:
            out[sec.id] = count_paper_section_problems(sec, direct_counts.get(sec.id, 0))
    return out


_count_paper_section_problems = count_paper_section_problems
_validate_and_normalize_paper_config = validate_and_normalize_paper_config


# ── v0.47.0：套卷死引用级联清理与 Fork 上游壓碑 ──


async def prune_problem_ids_from_set_papers(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    removed_problem_ids: Any,
) -> int:
    """R4：从集内全部套卷 paper_config 剔除已删/已移出题目并重算总分，返回被更新的套卷数。"""
    removed = {str(pid) for pid in (removed_problem_ids or []) if pid is not None}
    if not removed:
        return 0
    papers = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.problem_set_id == problem_set_id,
                ProblemSetSection.section_type == "paper",
            )
        )
    ).scalars().all()
    touched = 0
    for sec in papers:
        cfg = sec.paper_config if isinstance(sec.paper_config, dict) else None
        if not cfg or not isinstance(cfg.get("sections"), list):
            continue
        changed = False
        new_secs: list[dict[str, Any]] = []
        total = 0.0
        for s in cfg["sections"]:
            if not isinstance(s, dict):
                continue
            pids = [str(p) for p in (s.get("problem_ids") or [])]
            kept = [p for p in pids if p not in removed]
            if len(kept) != len(pids):
                changed = True
            pts = float(s.get("points_per_question", 1.0) or 1.0)
            total += len(kept) * pts
            new_secs.append({**s, "problem_ids": kept})
        if changed:
            new_cfg = dict(cfg)
            new_cfg["sections"] = new_secs
            new_cfg["total_points"] = round(total, 2)
            sec.paper_config = new_cfg
            flag_modified(sec, "paper_config")
            touched += 1
    if touched:
        await db.flush()
    return touched


def record_upstream_tombstones(
    ps: ProblemSet,
    *,
    deleted_local_section_ids: Any = (),
    ignored_upstream_problem_ids: Any = (),
) -> bool:
    """R9：在 Fork 副本的 upstream_sync 中记录删除壓碑，防止后续拉取上游时复活。非 Fork 集直接跳过。"""
    meta = ps.metadata_ if isinstance(ps.metadata_, dict) else None
    if not meta or not isinstance(meta.get("upstream_sync"), dict):
        return False
    sync = dict(meta["upstream_sync"])
    changed = False
    local_to_upstream = {
        str(v): str(k) for k, v in (sync.get("section_map") or {}).items() if k and v
    }
    deleted = list(sync.get("deleted_section_ids") or [])
    for local_id in deleted_local_section_ids or ():
        up = local_to_upstream.get(str(local_id))
        if up and up not in deleted:
            deleted.append(up)
            changed = True
    ignored = list(sync.get("ignored_problem_ids") or [])
    for up_pid in ignored_upstream_problem_ids or ():
        if up_pid and str(up_pid) not in ignored:
            ignored.append(str(up_pid))
            changed = True
    if changed:
        sync["deleted_section_ids"] = deleted
        sync["ignored_problem_ids"] = ignored
        new_meta = dict(meta)
        new_meta["upstream_sync"] = sync
        ps.metadata_ = new_meta
        flag_modified(ps, "metadata_")
    return changed


def upstream_problem_ids_of(problems: Any) -> list[str]:
    out: list[str] = []
    for p in problems or []:
        meta = p.problem_metadata if isinstance(p.problem_metadata, dict) else {}
        raw = meta.get("cloned_from_problem_id")
        if raw:
            out.append(str(raw))
    return out


async def cascade_after_problems_removed(
    db: AsyncSession,
    problems: Any,
) -> None:
    """删除/归档题目后按题集分组：清理套卷死引用 + 写入 Fork 壓碑。"""
    by_set: dict[uuid.UUID, list[PracticeProblem]] = defaultdict(list)
    for p in problems or []:
        if p.problem_set_id is not None:
            by_set[p.problem_set_id].append(p)
    if not by_set:
        return
    sets = (
        await db.execute(select(ProblemSet).where(ProblemSet.id.in_(list(by_set.keys()))))
    ).scalars().all()
    ps_by_id = {s.id: s for s in sets}
    for set_id, probs in by_set.items():
        await prune_problem_ids_from_set_papers(
            db, problem_set_id=set_id, removed_problem_ids=[p.id for p in probs]
        )
        ps = ps_by_id.get(set_id)
        if ps is not None:
            record_upstream_tombstones(ps, ignored_upstream_problem_ids=upstream_problem_ids_of(probs))
    await db.flush()


async def _batch_load_set_metrics(
    db: AsyncSession,
    *,
    sets: list[ProblemSet],
    user: User | None,
) -> dict[uuid.UUID, dict[str, Any]]:
    """零 N+1 批量聚合题目数、章节/套卷数、作者名、挂载数、用户今日队列偏好与作答进度。"""
    if not sets:
        return {}
    set_ids = [ps.id for ps in sets]
    owner_ids = list({ps.owner_id for ps in sets})
    guest = is_guest_user(user)

    owner_rows = (
        await db.execute(select(User.id, User.name).where(User.id.in_(owner_ids)))
    ).all()
    owner_names = {uid: name for uid, name in owner_rows}

    prob_counts_rows = (
        await db.execute(
            select(PracticeProblem.problem_set_id, func.count(PracticeProblem.id))
            .where(
                PracticeProblem.problem_set_id.in_(set_ids),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
            .group_by(PracticeProblem.problem_set_id)
        )
    ).all()
    prob_counts = {psid: int(cnt) for psid, cnt in prob_counts_rows if psid is not None}

    sec_counts_rows = (
        await db.execute(
            select(
                ProblemSetSection.problem_set_id,
                ProblemSetSection.section_type,
                func.count(ProblemSetSection.id),
            )
            .where(ProblemSetSection.problem_set_id.in_(set_ids))
            .group_by(ProblemSetSection.problem_set_id, ProblemSetSection.section_type)
        )
    ).all()
    chapter_counts: dict[uuid.UUID, int] = defaultdict(int)
    paper_counts: dict[uuid.UUID, int] = defaultdict(int)
    for psid, stype, cnt in sec_counts_rows:
        if stype == "paper":
            paper_counts[psid] = int(cnt)
        else:
            chapter_counts[psid] = int(cnt)

    mounted_counts: dict[uuid.UUID, int] = defaultdict(int)
    total_mount_counts: dict[uuid.UUID, int] = defaultdict(int)
    today_prefs: dict[uuid.UUID, bool] = {}
    answered_counts: dict[uuid.UUID, int] = defaultdict(int)
    wrong_counts: dict[uuid.UUID, int] = defaultdict(int)

    # 全站挂载课程数（供广场热度徽章与访客浏览使用，零 N+1）
    tm_rows = (
        await db.execute(
            select(CourseProblemSet.problem_set_id, func.count(CourseProblemSet.id))
            .where(CourseProblemSet.problem_set_id.in_(set_ids))
            .group_by(CourseProblemSet.problem_set_id)
        )
    ).all()
    for psid, cnt in tm_rows:
        total_mount_counts[psid] = int(cnt)

    if user is not None and not guest:
        # 当前用户的挂载次数（经课程 owner 过滤）
        from models.course import Course

        m_rows = (
            await db.execute(
                select(CourseProblemSet.problem_set_id, func.count(CourseProblemSet.id))
                .join(Course, Course.id == CourseProblemSet.course_id)
                .where(
                    Course.user_id == user.id,
                    CourseProblemSet.problem_set_id.in_(set_ids),
                )
                .group_by(CourseProblemSet.problem_set_id)
            )
        ).all()
        for psid, cnt in m_rows:
            mounted_counts[psid] = int(cnt)

        pref_rows = (
            await db.execute(
                select(
                    UserProblemSetPreference.problem_set_id,
                    UserProblemSetPreference.include_in_today_queue,
                ).where(
                    UserProblemSetPreference.user_id == user.id,
                    UserProblemSetPreference.problem_set_id.in_(set_ids),
                )
            )
        ).all()
        for psid, inc in pref_rows:
            today_prefs[psid] = bool(inc)

        ans_rows = (
            await db.execute(
                select(
                    PracticeProblem.problem_set_id,
                    func.count(func.distinct(PracticeResult.problem_id)),
                )
                .join(PracticeProblem, PracticeProblem.id == PracticeResult.problem_id)
                .where(
                    PracticeResult.user_id == user.id,
                    PracticeProblem.problem_set_id.in_(set_ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
                .group_by(PracticeProblem.problem_set_id)
            )
        ).all()
        for psid, cnt in ans_rows:
            if psid is not None:
                answered_counts[psid] = int(cnt)

        wa_rows = (
            await db.execute(
                select(
                    PracticeProblem.problem_set_id,
                    func.count(func.distinct(WrongAnswer.problem_id)),
                )
                .join(PracticeProblem, PracticeProblem.id == WrongAnswer.problem_id)
                .where(
                    WrongAnswer.user_id == user.id,
                    WrongAnswer.mastered.is_(False),
                    PracticeProblem.problem_set_id.in_(set_ids),
                    PracticeProblem.is_archived.is_(False),
                )
                .group_by(PracticeProblem.problem_set_id)
            )
        ).all()
        for psid, cnt in wa_rows:
            if psid is not None:
                wrong_counts[psid] = int(cnt)

    out: dict[uuid.UUID, dict[str, Any]] = {}
    for ps in sets:
        out[ps.id] = {
            "owner_name": owner_names.get(ps.owner_id),
            "problem_count": prob_counts.get(ps.id, 0),
            "chapter_count": chapter_counts.get(ps.id, 0),
            "paper_count": paper_counts.get(ps.id, 0),
            "mounted_course_count": mounted_counts.get(ps.id, 0),
            "total_mount_count": total_mount_counts.get(ps.id, 0),
            "include_in_today_queue": today_prefs.get(ps.id, False),
            "user_answered_count": answered_counts.get(ps.id, 0),
            "user_wrong_count": wrong_counts.get(ps.id, 0),
        }
    return out


def _serialize_set_summary(
    ps: ProblemSet,
    metrics: dict[str, Any],
    user: User | None,
) -> dict[str, Any]:
    meta = ps.metadata_ if isinstance(ps.metadata_, dict) else {}
    raw_sync = meta.get("upstream_sync") if isinstance(meta.get("upstream_sync"), dict) else None
    forked_from_raw = (raw_sync or {}).get("forked_from_id") or meta.get("forked_from_id")
    forked_from_uuid: uuid.UUID | None = None
    if isinstance(forked_from_raw, str) and forked_from_raw.strip():
        try:
            forked_from_uuid = uuid.UUID(forked_from_raw.strip())
        except ValueError:
            forked_from_uuid = None
    forked_from_title = str(
        (raw_sync or {}).get("forked_from_title") or meta.get("forked_from_title") or ""
    ).strip() or None
    last_synced_raw = (raw_sync or {}).get("last_synced_at")
    last_synced_dt: datetime | None = None
    if isinstance(last_synced_raw, str) and last_synced_raw.strip():
        try:
            last_synced_dt = as_utc(datetime.fromisoformat(last_synced_raw.replace("Z", "+00:00")))
        except ValueError:
            last_synced_dt = None

    return {
        "id": ps.id,
        "owner_id": ps.owner_id,
        "owner_name": metrics.get("owner_name"),
        "title": ps.title,
        "description": ps.description,
        "organization_mode": ps.organization_mode,
        "visibility": ps.visibility,
        "is_featured": bool(ps.is_featured),
        "is_course_default": bool(ps.is_course_default),
        "tags": list(ps.tags) if isinstance(ps.tags, list) else [],
        "problem_count": metrics.get("problem_count", 0),
        "chapter_count": metrics.get("chapter_count", 0),
        "paper_count": metrics.get("paper_count", 0),
        "mounted_course_count": metrics.get("mounted_course_count", 0),
        "total_mount_count": metrics.get("total_mount_count", 0),
        "include_in_today_queue": bool(metrics.get("include_in_today_queue", False)),
        "user_answered_count": metrics.get("user_answered_count", 0),
        "user_wrong_count": metrics.get("user_wrong_count", 0),
        "forked_from_id": forked_from_uuid,
        "forked_from_title": forked_from_title,
        "has_upstream_lineage": raw_sync is not None,
        "last_synced_at": last_synced_dt,
        "can_edit": can_edit_problem_set(ps, user),
        "can_moderate": can_moderate_problem_set(ps, user),
        "created_at": as_utc(ps.created_at),
        "updated_at": as_utc(ps.updated_at),
    }


async def list_problem_sets(
    db: AsyncSession,
    *,
    user: User | None,
    scope: str = "discover",
    mode: str | None = None,
    visibility: str | None = None,
    featured_only: bool = False,
    q: str | None = None,
    sort_by: str = "updated",
    limit: int = 50,
    offset: int = 0,
    include_empty_course_defaults: bool = False,
) -> dict[str, Any]:
    guest = is_guest_user(user) or user is None
    stmt = select(ProblemSet).where(ProblemSet.is_archived.is_(False))

    if scope == "mine":
        if guest or user is None:
            return {"total": 0, "items": []}
        stmt = stmt.where(ProblemSet.owner_id == user.id)
        if not include_empty_course_defaults:
            # R10：SQL 层隐藏 0 题课程默认空壳，保证分页 total 精准
            has_active_problem = exists(
                select(PracticeProblem.id).where(
                    PracticeProblem.problem_set_id == ProblemSet.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
            stmt = stmt.where(or_(ProblemSet.is_course_default.is_(False), has_active_problem))
    else:
        # discover 广场：访客仅 guest_public；登录用户可见 internal_public + guest_public
        if guest:
            stmt = stmt.where(ProblemSet.visibility == "guest_public")
        else:
            stmt = stmt.where(ProblemSet.visibility.in_(("internal_public", "guest_public")))

    if mode:
        cleaned_mode = mode.strip().lower()
        if cleaned_mode in VALID_ORGANIZATION_MODES:
            stmt = stmt.where(ProblemSet.organization_mode == cleaned_mode)

    if visibility:
        cleaned_vis = visibility.strip().lower()
        if guest and cleaned_vis != "guest_public":
            return {"total": 0, "items": []}
        stmt = stmt.where(ProblemSet.visibility == cleaned_vis)

    if featured_only:
        stmt = stmt.where(ProblemSet.is_featured.is_(True))

    if q and q.strip():
        kw = f"%{q.strip()}%"
        stmt = stmt.where(or_(ProblemSet.title.ilike(kw), ProblemSet.description.ilike(kw)))

    total = int(
        (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    cleaned_sort = (sort_by or "updated").strip().lower()
    if cleaned_sort == "popular":
        mount_subq = (
            select(func.count(CourseProblemSet.id))
            .where(CourseProblemSet.problem_set_id == ProblemSet.id)
            .correlate(ProblemSet)
            .scalar_subquery()
        )
        stmt = stmt.order_by(
            func.coalesce(mount_subq, 0).desc(),
            ProblemSet.is_featured.desc(),
            ProblemSet.updated_at.desc(),
            ProblemSet.created_at.desc(),
        )
    elif cleaned_sort == "problems":
        prob_subq = (
            select(func.count(PracticeProblem.id))
            .where(
                PracticeProblem.problem_set_id == ProblemSet.id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
            .correlate(ProblemSet)
            .scalar_subquery()
        )
        stmt = stmt.order_by(
            func.coalesce(prob_subq, 0).desc(),
            ProblemSet.updated_at.desc(),
            ProblemSet.created_at.desc(),
        )
    elif scope == "mine":
        stmt = stmt.order_by(ProblemSet.updated_at.desc(), ProblemSet.created_at.desc())
    else:
        stmt = stmt.order_by(
            ProblemSet.is_featured.desc(),
            ProblemSet.updated_at.desc(),
            ProblemSet.created_at.desc(),
        )

    rows = list((await db.execute(stmt.offset(offset).limit(limit))).scalars().all())
    metrics_map = await _batch_load_set_metrics(db, sets=rows, user=user)
    items = [_serialize_set_summary(ps, metrics_map.get(ps.id, {}), user) for ps in rows]
    return {"total": total, "items": items}


async def _serialize_problem_set_detail(
    db: AsyncSession,
    *,
    ps: ProblemSet,
    user: User | None,
) -> dict[str, Any]:
    metrics_map = await _batch_load_set_metrics(db, sets=[ps], user=user)
    summary = _serialize_set_summary(ps, metrics_map.get(ps.id, {}), user)

    sec_rows = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(ProblemSetSection.problem_set_id == ps.id)
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        ).scalars().all()
    )

    sec_direct_counts_rows = (
        await db.execute(
            select(PracticeProblem.section_id, func.count(PracticeProblem.id))
            .where(
                PracticeProblem.problem_set_id == ps.id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
                PracticeProblem.section_id.isnot(None),
            )
            .group_by(PracticeProblem.section_id)
        )
    ).all()
    direct_counts = {sid: int(cnt) for sid, cnt in sec_direct_counts_rows if sid is not None}
    rollup_counts = compute_section_rollup_counts(sec_rows, direct_counts)

    shield_states: dict[uuid.UUID, dict[str, Any]] = {}
    if any(sec.section_type == "paper" for sec in sec_rows):
        shield_states = await compute_paper_shield_states(
            db,
            user_id=user.id if user is not None else None,
            is_guest=is_guest_user(user) or user is None,
            problem_set_ids=[ps.id],
        )

    sections_payload = [
        {
            "id": sec.id,
            "problem_set_id": sec.problem_set_id,
            "parent_id": sec.parent_id,
            "section_type": sec.section_type,
            "title": sec.title,
            "description": sec.description,
            "order_index": sec.order_index,
            "problem_count": rollup_counts.get(sec.id, 0),
            "paper_config": sec.paper_config if isinstance(sec.paper_config, dict) else None,
            "paper_shield": shield_states.get(sec.id),
            "created_at": as_utc(sec.created_at),
            "updated_at": as_utc(sec.updated_at),
        }
        for sec in sec_rows
    ]

    # 聚合题型、难度、知识点分布
    prob_meta_rows = (
        await db.execute(
            select(
                PracticeProblem.question_type,
                PracticeProblem.difficulty_layer,
                PracticeProblem.knowledge_points,
            ).where(
                PracticeProblem.problem_set_id == ps.id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).all()
    by_qtype: dict[str, int] = defaultdict(int)
    by_diff: dict[str, int] = defaultdict(int)
    kp_counter: dict[str, int] = defaultdict(int)
    for qtype, diff, raw_kps in prob_meta_rows:
        canon = normalize_question_type(qtype)
        by_qtype[canon] += 1
        by_diff[str(diff or 2)] += 1
        for kp in extract_problem_concept_names(raw_kps):
            kp_counter[kp] += 1

    sorted_kps = [kp for kp, _ in sorted(kp_counter.items(), key=lambda x: (-x[1], x[0]))[:100]]

    return {
        **summary,
        "can_publish_guest": is_admin_user(user),
        "sections": sections_payload,
        "by_question_type": dict(by_qtype),
        "by_difficulty": dict(by_diff),
        "knowledge_points": sorted_kps,
    }


async def get_problem_set_detail(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User | None,
) -> dict[str, Any]:
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    return await _serialize_problem_set_detail(db, ps=ps, user=user)


async def create_problem_set(
    db: AsyncSession,
    *,
    user: User,
    title: str,
    description: str | None = None,
    organization_mode: str = "flat",
    visibility: str = "private",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot create problem sets.")
    if organization_mode not in VALID_ORGANIZATION_MODES:
        raise ValidationError(f"Unsupported organization_mode: {organization_mode}")

    # 构造临时对象校验可见性（如普通用户禁止直接建 guest_public）
    temp = ProblemSet(owner_id=user.id, visibility="private", is_featured=False)
    target_vis, _ = validate_visibility_change(
        temp, user, new_visibility=visibility, new_featured=False
    )

    ps = ProblemSet(
        owner_id=user.id,
        title=title.strip()[:200],
        description=description.strip() if isinstance(description, str) and description.strip() else None,
        organization_mode=organization_mode,
        visibility=target_vis,
        is_featured=False,
        is_course_default=False,
        tags=_clean_tags(tags),
        is_archived=False,
    )
    db.add(ps)
    await db.flush()
    return await get_problem_set_detail(db, problem_set_id=ps.id, user=user)


async def update_problem_set(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    title: str | None = None,
    description: str | None = None,
    organization_mode: str | None = None,
    visibility: str | None = None,
    is_featured: bool | None = None,
    tags: list[str] | None = None,
    fields_set: set[str] | None = None,
) -> dict[str, Any]:
    ps = await get_problem_set_for_moderate_or_404(db, problem_set_id, user)
    is_owner = can_edit_problem_set(ps, user)
    provided = fields_set or set()

    # 管理员对他人公开题集仅允许治理 visibility / is_featured，严禁篡改题集内容元信息
    content_fields = {"title", "description", "organization_mode", "tags"}
    if not is_owner and (provided & content_fields):
        raise PermissionDeniedError(
            "Administrators can only moderate visibility and featured status of another user's problem set."
        )

    if is_owner:
        if "title" in provided and title is not None:
            cleaned = title.strip()
            if not cleaned:
                raise ValidationError("Title cannot be empty.")
            ps.title = cleaned[:200]
        if "description" in provided:
            ps.description = description.strip() if isinstance(description, str) and description.strip() else None
        if "organization_mode" in provided and organization_mode is not None:
            if organization_mode not in VALID_ORGANIZATION_MODES:
                raise ValidationError(f"Unsupported organization_mode: {organization_mode}")
            ps.organization_mode = organization_mode
        if "tags" in provided:
            ps.tags = _clean_tags(tags)

    if "visibility" in provided or "is_featured" in provided:
        target_vis, target_featured = validate_visibility_change(
            ps,
            user,
            new_visibility=visibility if "visibility" in provided else None,
            new_featured=is_featured if "is_featured" in provided else None,
        )
        ps.visibility = target_vis
        ps.is_featured = target_featured

    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return await _serialize_problem_set_detail(db, ps=ps, user=user)


async def delete_problem_set(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
) -> None:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    # 严守方案约束：动态检查 CourseProblemSet(is_default=True) 而非静态 ps.is_course_default，
    # 保证删课后原默认题集可正常软归档。
    active_default_link = (
        await db.execute(
            select(CourseProblemSet.id)
            .where(
                CourseProblemSet.problem_set_id == ps.id,
                CourseProblemSet.is_default.is_(True),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if active_default_link is not None:
        raise ConflictError(
            "This problem set is still bound as the default set of an active course; delete the course first."
        )

    ps.is_archived = True
    ps.visibility = "private"
    ps.is_featured = False
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()


async def create_section(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    title: str,
    section_type: str = "chapter",
    parent_id: uuid.UUID | None = None,
    description: str | None = None,
    order_index: int | None = None,
    paper_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    if section_type not in VALID_SECTION_TYPES:
        raise ValidationError(f"Unsupported section_type: {section_type}")
    if parent_id is not None:
        if section_type == "paper":
            raise ValidationError("A paper section cannot have a parent section.")
        parent = (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.id == parent_id,
                    ProblemSetSection.problem_set_id == ps.id,
                )
            )
        ).scalar_one_or_none()
        if parent is None:
            raise NotFoundError("ProblemSetSection", parent_id)
        if parent.section_type != "chapter":
            raise ValidationError("Parent section must be a chapter.")

    if order_index is None:
        max_ord = (
            await db.execute(
                select(func.max(ProblemSetSection.order_index)).where(
                    ProblemSetSection.problem_set_id == ps.id
                )
            )
        ).scalar_one_or_none()
        order_index = (int(max_ord) + 1) if max_ord is not None else 0

    validated_paper_cfg = (
        await _validate_and_normalize_paper_config(
            db, problem_set_id=ps.id, raw_config=paper_config
        )
        if section_type == "paper"
        else None
    )
    sec = ProblemSetSection(
        problem_set_id=ps.id,
        parent_id=parent_id if section_type == "chapter" else None,
        section_type=section_type,
        title=title.strip()[:200],
        description=description.strip() if isinstance(description, str) and description.strip() else None,
        order_index=order_index,
        paper_config=validated_paper_cfg,
    )
    db.add(sec)
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return {
        "id": sec.id,
        "problem_set_id": sec.problem_set_id,
        "parent_id": sec.parent_id,
        "section_type": sec.section_type,
        "title": sec.title,
        "description": sec.description,
        "order_index": sec.order_index,
        "problem_count": _count_paper_section_problems(sec, 0),
        "paper_config": sec.paper_config,
        "created_at": as_utc(sec.created_at),
        "updated_at": as_utc(sec.updated_at),
    }


async def update_section(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User,
    title: str | None = None,
    parent_id: uuid.UUID | None = None,
    clear_parent: bool = False,
    description: str | None = None,
    order_index: int | None = None,
    paper_config: dict[str, Any] | None = None,
    fields_set: set[str] | None = None,
) -> dict[str, Any]:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    sec = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.id == section_id,
                ProblemSetSection.problem_set_id == ps.id,
            )
        )
    ).scalar_one_or_none()
    if sec is None:
        raise NotFoundError("ProblemSetSection", section_id)

    provided = fields_set or set()
    if "title" in provided and title is not None:
        cleaned = title.strip()
        if not cleaned:
            raise ValidationError("Section title cannot be empty.")
        sec.title = cleaned[:200]
    if "description" in provided:
        sec.description = description.strip() if isinstance(description, str) and description.strip() else None
    if "order_index" in provided and order_index is not None:
        sec.order_index = order_index
    if clear_parent:
        sec.parent_id = None
    elif "parent_id" in provided and parent_id is not None:
        if parent_id == sec.id:
            raise ValidationError("A section cannot be its own parent.")
        if sec.section_type == "paper":
            raise ValidationError("A paper section cannot have a parent section.")
        all_secs = (
            await db.execute(
                select(ProblemSetSection).where(ProblemSetSection.problem_set_id == ps.id)
            )
        ).scalars().all()
        by_id = {s.id: s for s in all_secs}
        parent = by_id.get(parent_id)
        if parent is None:
            raise NotFoundError("ProblemSetSection", parent_id)
        if parent.section_type != "chapter":
            raise ValidationError("Parent section must be a chapter.")
        # 环路检测：沿新父节点向上遍历，若回到自身即成环
        cursor: ProblemSetSection | None = parent
        guard = 0
        while cursor is not None and guard <= len(by_id):
            if cursor.id == sec.id:
                raise ValidationError("Moving this section here would create a cycle.")
            cursor = by_id.get(cursor.parent_id) if cursor.parent_id else None
            guard += 1
        sec.parent_id = parent_id
    if "paper_config" in provided and sec.section_type == "paper":
        sec.paper_config = await _validate_and_normalize_paper_config(
            db, problem_set_id=ps.id, raw_config=paper_config
        )
        flag_modified(sec, "paper_config")

    now_utc = datetime.now(timezone.utc)
    sec.updated_at = now_utc
    ps.updated_at = now_utc
    await db.flush()

    if sec.section_type == "chapter":
        _, subtree_ids = await resolve_section_subtree_ids(db, ps.id, sec.id)
        section_problem_count = int(
            (
                await db.execute(
                    select(func.count(PracticeProblem.id)).where(
                        PracticeProblem.problem_set_id == ps.id,
                        PracticeProblem.section_id.in_(subtree_ids),
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            ).scalar_one()
        )
    else:
        direct_count = int(
            (
                await db.execute(
                    select(func.count(PracticeProblem.id)).where(
                        PracticeProblem.problem_set_id == ps.id,
                        PracticeProblem.section_id == sec.id,
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            ).scalar_one()
        )
        section_problem_count = _count_paper_section_problems(sec, direct_count)
    return {
        "id": sec.id,
        "problem_set_id": sec.problem_set_id,
        "parent_id": sec.parent_id,
        "section_type": sec.section_type,
        "title": sec.title,
        "description": sec.description,
        "order_index": sec.order_index,
        "problem_count": section_problem_count,
        "paper_config": sec.paper_config,
        "created_at": as_utc(sec.created_at),
        "updated_at": as_utc(sec.updated_at),
    }


async def compute_paper_exclusive_problem_ids(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section: ProblemSetSection,
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """R4：返回 (该分组关联题, 该套卷严格独有题)。

    独有题：关联于本卷（paper_config 引用或直属 section_id），且不归属任何 chapter / 其他 paper，
    且不被集内其他任意套卷引用。章节分组无独有题语义。
    """
    rows = (
        await db.execute(
            select(PracticeProblem.id, PracticeProblem.section_id).where(
                PracticeProblem.problem_set_id == problem_set_id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).all()
    if section.section_type != "paper":
        return {pid for pid, sid in rows if sid == section.id}, set()
    this_refs = extract_config_problem_ids(section.paper_config)
    associated = {pid for pid, sid in rows if pid in this_refs or sid == section.id}
    others = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.problem_set_id == problem_set_id,
                ProblemSetSection.section_type == "paper",
                ProblemSetSection.id != section.id,
            )
        )
    ).scalars().all()
    other_ids = {o.id for o in others}
    other_refs: set[uuid.UUID] = set()
    for o in others:
        other_refs |= extract_config_problem_ids(o.paper_config)
    other_refs |= {pid for pid, sid in rows if sid in other_ids}
    exclusive = {
        pid
        for pid, sid in rows
        if pid in associated and (sid is None or sid == section.id) and pid not in other_refs
    }
    return associated, exclusive


async def get_section_delete_preview(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User,
) -> dict[str, Any]:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    sec = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.id == section_id,
                ProblemSetSection.problem_set_id == ps.id,
            )
        )
    ).scalar_one_or_none()
    if sec is None:
        raise NotFoundError("ProblemSetSection", section_id)
    associated, exclusive = await compute_paper_exclusive_problem_ids(
        db, problem_set_id=ps.id, section=sec
    )
    return {
        "section_id": sec.id,
        "section_type": sec.section_type,
        "total_referenced_count": len(associated),
        "exclusive_problem_count": len(exclusive),
    }


async def reorder_sections(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """批量重排章节/套卷的顺序与父子关系（全图合并环路检测 + 严禁套卷参与父子嵌套）。"""
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    all_sections = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(ProblemSetSection.problem_set_id == ps.id)
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        ).scalars().all()
    )
    sec_by_id = {s.id: s for s in all_sections}
    seen_ids: set[uuid.UUID] = set()
    # 先拷贝库中全量父指针，再叠加本次增量覆盖，确保局部重排也做全图环路检测
    merged_parent: dict[uuid.UUID, uuid.UUID | None] = {s.id: s.parent_id for s in all_sections}
    order_overrides: dict[uuid.UUID, int] = {}

    for entry in items:
        sid = entry["id"] if isinstance(entry["id"], uuid.UUID) else uuid.UUID(str(entry["id"]))
        if sid in seen_ids:
            raise ValidationError("Duplicate section id in reorder request.")
        seen_ids.add(sid)
        sec = sec_by_id.get(sid)
        if sec is None:
            raise ValidationError(f"Section {sid} does not belong to this problem set.")
        raw_pid = entry.get("parent_id")
        pid = (
            raw_pid
            if isinstance(raw_pid, uuid.UUID)
            else (uuid.UUID(str(raw_pid)) if raw_pid is not None else None)
        )
        if pid is not None:
            if pid == sid:
                raise ValidationError("A section cannot be its own parent.")
            parent_sec = sec_by_id.get(pid)
            if parent_sec is None:
                raise ValidationError(f"Parent section {pid} does not belong to this problem set.")
            if sec.section_type == "paper" or parent_sec.section_type == "paper":
                raise ValidationError("Paper sections cannot have a parent or child sections.")
        merged_parent[sid] = pid
        order_overrides[sid] = int(entry.get("order_index", sec.order_index))

    # 全图环路检测（DFS 祖先遍历）
    for sid in merged_parent:
        visited: set[uuid.UUID] = set()
        curr: uuid.UUID | None = sid
        while curr is not None:
            if curr in visited:
                raise ValidationError("Section hierarchy cannot contain a cycle.")
            visited.add(curr)
            curr = merged_parent.get(curr)

    now_utc = datetime.now(timezone.utc)
    for sid in seen_ids:
        sec = sec_by_id[sid]
        sec.parent_id = merged_parent[sid]
        sec.order_index = order_overrides[sid]
        sec.updated_at = now_utc
    ps.updated_at = now_utc
    await db.flush()

    refreshed = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(ProblemSetSection.problem_set_id == ps.id)
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        ).scalars().all()
    )
    return [
        {
            "id": s.id,
            "problem_set_id": s.problem_set_id,
            "parent_id": s.parent_id,
            "title": s.title,
            "section_type": s.section_type,
            "description": s.description,
            "order_index": s.order_index,
            "problem_count": 0,
            "paper_config": s.paper_config,
            "created_at": as_utc(s.created_at),
            "updated_at": as_utc(s.updated_at),
        }
        for s in refreshed
    ]


async def batch_manage_chapter_sections(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    action: str,
    section_ids: list[uuid.UUID],
    target_parent_id: uuid.UUID | None = None,
    target_section_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """题目集章节批量管理：批量删除（delete）、批量调层级（reparent）、合并章节（merge）。

    - 严格全量原子校验：所有涉及节点必须属于当前题目集且为 ``chapter`` 类型（禁止操作 ``paper`` 套卷）。
    - 先统计活跃非诊断题数作为 ``reassigned_problems``，再全量更新题目 ``section_id``（含归档/诊断题），杜绝状态分裂。
    - 统一通过 ORM 更新父指针并先 ``flush()`` 再删源节点，保障 SQLite 自引用外键与上游墓碑一致性。
    """
    if action not in {"delete", "reparent", "merge"}:
        raise ValidationError(f"Unsupported section batch action: {action}")

    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    unique_ids: list[uuid.UUID] = list(dict.fromkeys(section_ids))
    if not unique_ids:
        raise ValidationError("section_ids cannot be empty.")

    all_sections = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(ProblemSetSection.problem_set_id == ps.id)
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    sec_by_id: dict[uuid.UUID, ProblemSetSection] = {s.id: s for s in all_sections}

    def _require_chapter(sid: uuid.UUID, label: str = "Section") -> ProblemSetSection:
        sec = sec_by_id.get(sid)
        if sec is None:
            raise ValidationError(f"{label} {sid} does not belong to this problem set.")
        if sec.section_type != "chapter":
            raise ValidationError(f"{label} '{sec.title}' is not a chapter section.")
        return sec

    for sid in unique_ids:
        _require_chapter(sid, "Section")

    def _assert_acyclic(parent_map: dict[uuid.UUID, uuid.UUID | None]) -> None:
        for node_id in parent_map:
            visited: set[uuid.UUID] = set()
            curr: uuid.UUID | None = node_id
            while curr is not None:
                if curr in visited:
                    raise ValidationError("Section hierarchy cannot contain a cycle.")
                visited.add(curr)
                curr = parent_map.get(curr)

    now_utc = datetime.now(timezone.utc)
    selected_set = set(unique_ids)

    if action == "delete":
        reassigned_problems = int(
            (
                await db.execute(
                    select(func.count(PracticeProblem.id)).where(
                        PracticeProblem.problem_set_id == ps.id,
                        PracticeProblem.section_id.in_(unique_ids),
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            ).scalar_one()
        )
        # 1) 清空所有指向待删节点的 parent_id（含存活子章节与待删节点间自引用），并先 flush
        for sec in all_sections:
            if sec.parent_id in selected_set or sec.id in selected_set:
                if sec.parent_id is not None:
                    sec.parent_id = None
                    sec.updated_at = now_utc
        await db.flush()

        # 2) 删章不删题：全量置空题目 section_id（含归档/诊断题）
        await db.execute(
            update(PracticeProblem)
            .where(
                PracticeProblem.problem_set_id == ps.id,
                PracticeProblem.section_id.in_(unique_ids),
            )
            .values(section_id=None)
        )
        # 3) 记录 Fork 上游墓碑并删除章节
        record_upstream_tombstones(ps, deleted_local_section_ids=unique_ids)
        for sid in unique_ids:
            await db.delete(sec_by_id[sid])
        ps.updated_at = now_utc
        await db.flush()
        return {
            "action": "delete",
            "affected_sections": len(unique_ids),
            "reassigned_problems": reassigned_problems,
            "target_section_id": None,
        }

    if action == "reparent":
        if target_parent_id is not None:
            _require_chapter(target_parent_id, "Target parent section")
            if target_parent_id in selected_set:
                raise ValidationError("Target parent section cannot be one of the moved sections.")

        merged_parent: dict[uuid.UUID, uuid.UUID | None] = {
            s.id: (target_parent_id if s.id in selected_set else s.parent_id)
            for s in all_sections
        }
        _assert_acyclic(merged_parent)

        # 按原 (order_index, created_at) 顺序追加到目标父节点现有非选中子级末尾
        existing_max_order = max(
            (
                int(s.order_index or 0)
                for s in all_sections
                if s.section_type == "chapter"
                and s.parent_id == target_parent_id
                and s.id not in selected_set
            ),
            default=-1,
        )
        ordered_selected = [s for s in all_sections if s.id in selected_set]
        next_order = existing_max_order + 1
        for sec in ordered_selected:
            sec.parent_id = target_parent_id
            sec.order_index = next_order
            sec.updated_at = now_utc
            next_order += 1
        ps.updated_at = now_utc
        await db.flush()
        return {
            "action": "reparent",
            "affected_sections": len(ordered_selected),
            "reassigned_problems": 0,
            "target_section_id": target_parent_id,
        }

    # action == "merge"
    if target_section_id is None:
        raise ValidationError("target_section_id is required when action is 'merge'.")
    target_sec = _require_chapter(target_section_id, "Target section")
    source_ids = [sid for sid in unique_ids if sid != target_section_id]
    if not source_ids:
        raise ValidationError("At least one source section different from target_section_id is required for merge.")
    source_set = set(source_ids)

    # 1) 内存计算目标章节的新 parent_id（若其祖先链命中 source_ids，则向上跳过最高层被删祖先）
    new_target_parent_id = target_sec.parent_id
    anc_visited: set[uuid.UUID] = {target_section_id}
    curr_anc = target_sec.parent_id
    highest_deleted_anc: uuid.UUID | None = None
    while curr_anc is not None and curr_anc not in anc_visited:
        anc_visited.add(curr_anc)
        if curr_anc in source_set:
            highest_deleted_anc = curr_anc
        curr_anc = sec_by_id[curr_anc].parent_id if curr_anc in sec_by_id else None
    if highest_deleted_anc is not None:
        safe_parent = sec_by_id[highest_deleted_anc].parent_id
        while safe_parent is not None and safe_parent in source_set:
            safe_parent = sec_by_id[safe_parent].parent_id if safe_parent in sec_by_id else None
        new_target_parent_id = safe_parent

    surviving_children_to_reparent = [
        s
        for s in all_sections
        if s.section_type == "chapter"
        and s.parent_id in source_set
        and s.id not in source_set
        and s.id != target_section_id
    ]
    surviving_child_ids = {s.id for s in surviving_children_to_reparent}

    remaining_parent_map: dict[uuid.UUID, uuid.UUID | None] = {}
    for s in all_sections:
        if s.id in source_set:
            continue
        if s.id == target_section_id:
            remaining_parent_map[s.id] = new_target_parent_id
        elif s.id in surviving_child_ids:
            remaining_parent_map[s.id] = target_section_id
        else:
            remaining_parent_map[s.id] = s.parent_id
    _assert_acyclic(remaining_parent_map)

    # 2) 先统计源章节下的活跃非诊断题数
    reassigned_problems = int(
        (
            await db.execute(
                select(func.count(PracticeProblem.id)).where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.section_id.in_(source_ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).scalar_one()
    )

    # 3) 按 SQLite 外键安全顺序落库：更新目标与存活子章节 parent_id -> 清空源章节 parent_id -> flush
    if target_sec.parent_id != new_target_parent_id:
        target_sec.parent_id = new_target_parent_id
        target_sec.updated_at = now_utc
    for child_sec in surviving_children_to_reparent:
        child_sec.parent_id = target_section_id
        child_sec.updated_at = now_utc
    for sid in source_ids:
        src_sec = sec_by_id[sid]
        if src_sec.parent_id is not None:
            src_sec.parent_id = None
            src_sec.updated_at = now_utc
    await db.flush()

    # 4) 迁移源章节下全部题目（含归档/诊断题）到目标章节
    await db.execute(
        update(PracticeProblem)
        .where(
            PracticeProblem.problem_set_id == ps.id,
            PracticeProblem.section_id.in_(source_ids),
        )
        .values(section_id=target_section_id)
    )

    # 5) 记录源章节上游墓碑并删除源章节
    record_upstream_tombstones(ps, deleted_local_section_ids=source_ids)
    for sid in source_ids:
        await db.delete(sec_by_id[sid])
    ps.updated_at = now_utc
    await db.flush()

    return {
        "action": "merge",
        "affected_sections": len(source_ids),
        "reassigned_problems": reassigned_problems,
        "target_section_id": target_section_id,
    }


async def delete_section(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User,
    archive_exclusive_problems: bool = False,
) -> int:
    """删除分组；套卷可选连同严格独有题一并归档，返回归档题数。"""
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    sec = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.id == section_id,
                ProblemSetSection.problem_set_id == ps.id,
            )
        )
    ).scalar_one_or_none()
    if sec is None:
        raise NotFoundError("ProblemSetSection", section_id)

    archived_count = 0
    # 必须在清空 section_id 之前计算独有题（整卷导入题的 section_id == 套卷 id）
    if archive_exclusive_problems and sec.section_type == "paper":
        _, exclusive = await compute_paper_exclusive_problem_ids(
            db, problem_set_id=ps.id, section=sec
        )
        if exclusive:
            probs = (
                await db.execute(
                    select(PracticeProblem).where(PracticeProblem.id.in_(list(exclusive)))
                )
            ).scalars().all()
            for p in probs:
                p.is_archived = True
            archived_count = len(probs)
            record_upstream_tombstones(ps, ignored_upstream_problem_ids=upstream_problem_ids_of(probs))

    # 删节不删题，显式清空题目与子节引用
    await db.execute(
        update(PracticeProblem)
        .where(
            PracticeProblem.problem_set_id == ps.id,
            PracticeProblem.section_id == sec.id,
        )
        .values(section_id=None)
    )
    await db.execute(
        update(ProblemSetSection)
        .where(
            ProblemSetSection.problem_set_id == ps.id,
            ProblemSetSection.parent_id == sec.id,
        )
        .values(parent_id=None)
    )
    if sec.section_type == "paper":
        await delete_paper_preferences(db, target_type=SHIELD_TARGET_SECTION, target_ids=[sec.id])
    record_upstream_tombstones(ps, deleted_local_section_ids=[sec.id])
    await db.delete(sec)
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return archived_count


async def resolve_section_subtree_ids(
    db: AsyncSession,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
) -> tuple[ProblemSetSection, list[uuid.UUID]]:
    """返回目标分组及全部后代分组 ID（用于 workbook 树状章节筛选）。"""
    all_secs = list(
        (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.problem_set_id == problem_set_id
                )
            )
        ).scalars().all()
    )
    by_id = {s.id: s for s in all_secs}
    target = by_id.get(section_id)
    if target is None:
        raise NotFoundError("ProblemSetSection", section_id)

    children: dict[uuid.UUID | None, list[uuid.UUID]] = defaultdict(list)
    for s in all_secs:
        children[s.parent_id].append(s.id)

    result: list[uuid.UUID] = []
    stack = [section_id]
    seen: set[uuid.UUID] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        result.append(cur)
        stack.extend(children.get(cur, []))
    return target, result


def extract_paper_problem_ids(sec: ProblemSetSection) -> list[uuid.UUID]:
    """从 section_type='paper' 的 paper_config 提取去重有序 problem_ids。"""
    if sec.section_type != "paper" or not isinstance(sec.paper_config, dict):
        return []
    raw_secs = sec.paper_config.get("sections")
    if not isinstance(raw_secs, list):
        return []
    out: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for s in raw_secs:
        if not isinstance(s, dict):
            continue
        for raw_pid in s.get("problem_ids") or []:
            try:
                pid = uuid.UUID(str(raw_pid))
            except ValueError:
                continue
            if pid not in seen:
                seen.add(pid)
                out.append(pid)
    return out


async def _load_user_problem_stats(
    db: AsyncSession,
    *,
    user: User | None,
    problem_ids: list[uuid.UUID],
) -> tuple[dict[uuid.UUID, tuple[int, int, int]], set[uuid.UUID], set[uuid.UUID]]:
    if not problem_ids or user is None or is_guest_user(user):
        return {}, set(), set()

    graded_expr = case(
        (or_(PracticeResult.judge_mode.is_(None), PracticeResult.judge_mode != "manual"), 1),
        else_=0,
    )
    correct_graded_expr = case(
        (
            PracticeResult.is_correct.is_(True)
            & or_(PracticeResult.judge_mode.is_(None), PracticeResult.judge_mode != "manual"),
            1,
        ),
        else_=0,
    )
    stats: dict[uuid.UUID, tuple[int, int, int]] = {}
    suspended_pids: set[uuid.UUID] = set()
    unmastered_wrong_pids: set[uuid.UUID] = set()

    for pid_chunk in chunked_values(problem_ids):
        rows = (
            await db.execute(
                select(
                    PracticeResult.problem_id,
                    func.count(PracticeResult.id),
                    func.sum(correct_graded_expr),
                    func.sum(graded_expr),
                )
                .where(
                    PracticeResult.user_id == user.id,
                    PracticeResult.problem_id.in_(pid_chunk),
                )
                .group_by(PracticeResult.problem_id)
            )
        ).all()
        for pid, total, correct, graded in rows:
            stats[pid] = (int(total or 0), int(correct or 0), int(graded or 0))

        suspended_pids.update(
            (
                await db.execute(
                    select(ProblemSRS.problem_id).where(
                        ProblemSRS.user_id == user.id,
                        ProblemSRS.problem_id.in_(pid_chunk),
                        ProblemSRS.review_suspended.is_(True),
                    )
                )
            ).scalars().all()
        )
        unmastered_wrong_pids.update(
            (
                await db.execute(
                    select(WrongAnswer.problem_id).where(
                        WrongAnswer.user_id == user.id,
                        WrongAnswer.problem_id.in_(pid_chunk),
                        WrongAnswer.mastered.is_(False),
                    )
                )
            ).scalars().all()
        )
    return stats, suspended_pids, unmastered_wrong_pids


def serialize_set_problem_item(
    problem: PracticeProblem,
    *,
    section_titles: dict[uuid.UUID, str],
    stats_by_pid: dict[uuid.UUID, tuple[int, int, int]],
    suspended_pids: set[uuid.UUID],
    can_edit: bool = False,
    shield_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """D23 零答案泄漏序列化：绝不批量返回 correct_answer / explanation 正文。"""
    total, correct, graded = stats_by_pid.get(problem.id, (0, 0, 0))
    accuracy = round(correct / graded, 4) if graded > 0 else None
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    priority = problem_source_priority(problem.source, meta)
    bank_status = problem_bank_status(problem.source, meta, total_attempts=total)
    kps = extract_problem_concept_names(problem.knowledge_points)
    shield = shield_payload or {
        "is_exam_protected": False,
        "protected_paper_ids": [],
        "protected_paper_titles": [],
    }

    return {
        "id": str(problem.id),
        "course_id": str(problem.course_id) if problem.course_id else None,
        "problem_set_id": str(problem.problem_set_id) if problem.problem_set_id else None,
        "section_id": str(problem.section_id) if problem.section_id else None,
        "section_title": section_titles.get(problem.section_id) if problem.section_id else None,
        "content_node_id": str(problem.content_node_id) if problem.content_node_id else None,
        # 独立题目集语境下不存在课程章节（分组名使用 section_title）
        "chapter_title": None,
        "question_type": normalize_question_type(problem.question_type),
        "question": problem.question,
        "options": normalize_question_options(problem.options),
        "difficulty_layer": problem.difficulty_layer or 2,
        "knowledge_points": kps,
        "source": problem.source,
        "source_category": problem_source_category(problem.source),
        "source_priority": priority,
        "source_label": problem_source_label(meta),
        "source_weight": problem_source_weight(problem.source, meta),
        "bank_status": bank_status,
        "is_daily_eligible": not shield["is_exam_protected"],
        "is_exam_protected": shield["is_exam_protected"],
        "protected_paper_ids": shield["protected_paper_ids"],
        "protected_paper_titles": shield["protected_paper_titles"],
        "can_edit": can_edit,
        "has_answer": bool((problem.correct_answer or "").strip()),
        "has_explanation": bool((problem.explanation or "").strip()),
        "is_unclassified": False,
        "review_suspended": problem.id in suspended_pids,
        "note_coverage": extract_note_coverage(meta),
        "total_attempts": total,
        "correct_attempts": correct,
        "accuracy": accuracy,
        "created_at": problem.created_at.isoformat() if problem.created_at else None,
    }


def match_set_attempt_status(
    status: str | None,
    *,
    total: int,
    correct: int,
    graded: int,
    unmastered_wrong: bool,
    accuracy_threshold: float = 0.6,
) -> bool:
    """统一作答状态筛选（兼容题目集与课程题库两套枚举别名）。"""
    s = (status or "all").strip().lower()
    if s == "all":
        return True
    if s == "unanswered":
        return total == 0
    if s in ("answered", "attempted"):
        return total > 0
    if s in ("wrong", "wrong_ever"):
        return unmastered_wrong or (graded > 0 and correct < graded)
    if s == "low_accuracy":
        return graded > 0 and (correct / graded) < accuracy_threshold
    if s == "mastered":
        return graded > 0 and correct == graded and not unmastered_wrong
    return True


async def list_set_problems(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User | None,
    section_id: uuid.UUID | None = None,
    question_type: str | None = None,
    difficulty_layer: int | None = None,
    knowledge_point: str | None = None,
    source_priority: str | None = None,
    exam_eligible_only: bool = False,
    status: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
    source_label: str | None = None,
    missing_solution_only: bool = False,
    unassigned_section_only: bool = False,
    include_exam_protected: bool = False,
    unlocked_paper_ids: Any = (),
    locked_paper_ids: Any = (),
    sort_by: str = "order_index",
) -> dict[str, Any]:
    from services.practice.exam_papers import is_exam_paper_eligible_problem

    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    has_answer_expr = case(
        (func.length(func.trim(func.coalesce(PracticeProblem.correct_answer, ""))) > 0, 1),
        else_=0,
    )
    has_exp_expr = case(
        (func.length(func.trim(func.coalesce(PracticeProblem.explanation, ""))) > 0, 1),
        else_=0,
    )
    select_cols: list[Any] = [
        PracticeProblem.id,
        PracticeProblem.question_type,
        PracticeProblem.difficulty_layer,
        PracticeProblem.source,
        PracticeProblem.problem_metadata,
        PracticeProblem.knowledge_points,
        PracticeProblem.order_index,
        PracticeProblem.created_at,
        PracticeProblem.section_id,
        has_answer_expr.label("has_answer"),
        has_exp_expr.label("has_explanation"),
    ]
    if exam_eligible_only:
        select_cols.append(PracticeProblem.options)
        select_cols.append(PracticeProblem.correct_answer)

    stmt = select(*select_cols).where(
        PracticeProblem.problem_set_id == ps.id,
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )

    if section_id is not None:
        sec, subtree_ids = await resolve_section_subtree_ids(db, ps.id, section_id)
        paper_pids = extract_paper_problem_ids(sec)
        if paper_pids:
            stmt = stmt.where(
                or_(
                    PracticeProblem.id.in_(paper_pids),
                    PracticeProblem.section_id.in_(subtree_ids),
                )
            )
        else:
            stmt = stmt.where(PracticeProblem.section_id.in_(subtree_ids))

    if question_type and question_type.strip():
        aliases = expand_question_types_aliases([question_type.strip()])
        if aliases:
            stmt = stmt.where(PracticeProblem.question_type.in_(aliases))

    if difficulty_layer in (1, 2, 3):
        stmt = stmt.where(PracticeProblem.difficulty_layer == difficulty_layer)

    if q and q.strip():
        kw = f"%{q.strip()}%"
        stmt = stmt.where(PracticeProblem.question.ilike(kw))

    if unassigned_section_only:
        chapter_ids = list(
            (
                await db.execute(
                    select(ProblemSetSection.id).where(
                        ProblemSetSection.problem_set_id == ps.id,
                        ProblemSetSection.section_type == "chapter",
                    )
                )
            ).scalars().all()
        )
        # 未归入任何 chapter（整卷导入题 section_id == 套卷 id 也视为未归章，避免幽灵题）
        if chapter_ids:
            stmt = stmt.where(
                or_(
                    PracticeProblem.section_id.is_(None),
                    PracticeProblem.section_id.notin_(chapter_ids),
                )
            )

    # 阶段 1：轻列投影筛选、屏蔽与排序分页，绝不水化整集大文本正文与解析
    all_rows = list(
        (
            await db.execute(
                stmt.order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        ).mappings().all()
    )

    if knowledge_point and knowledge_point.strip():
        target_kp = knowledge_point.strip().lower()
        all_rows = [
            r
            for r in all_rows
            if any(kp.lower() == target_kp for kp in extract_problem_concept_names(r["knowledge_points"]))
        ]

    if source_priority and source_priority != "all":
        all_rows = [
            r
            for r in all_rows
            if problem_source_priority(r["source"], r["problem_metadata"]) == source_priority
        ]

    label_filter = normalize_source_label(source_label) if source_label else None
    if label_filter:
        all_rows = [
            r
            for r in all_rows
            if (problem_source_label(r["problem_metadata"]) or "").lower() == label_filter.lower()
        ]

    if missing_solution_only:
        all_rows = [r for r in all_rows if (not r["has_answer"]) or (not r["has_explanation"])]

    if exam_eligible_only:
        all_rows = [
            r
            for r in all_rows
            if is_exam_paper_eligible_problem(
                SimpleNamespace(
                    is_archived=False,
                    is_diagnostic=False,
                    question_type=r["question_type"],
                    options=r["options"],
                    correct_answer=r["correct_answer"],
                )
            )
            and problem_bank_status(r["source"], r["problem_metadata"]) == "in_bank"
        ]

    # 访客忽略服务端状态筛选，避免与本地进度混淆
    guest = is_guest_user(user) or user is None
    needs_full_stats = (not guest) and ((status is not None and status != "all") or sort_by == "accuracy")
    pids = [r["id"] for r in all_rows]
    if needs_full_stats:
        stats_by_pid, suspended_pids, unmastered_wrong_pids = await _load_user_problem_stats(
            db, user=user, problem_ids=pids
        )
    else:
        stats_by_pid, suspended_pids, unmastered_wrong_pids = {}, set(), set()

    if not guest and status and status != "all":
        filtered_rows = []
        for r in all_rows:
            pid = r["id"]
            total, correct, graded = stats_by_pid.get(pid, (0, 0, 0))
            if match_set_attempt_status(
                status,
                total=total,
                correct=correct,
                graded=graded,
                unmastered_wrong=pid in unmastered_wrong_pids,
            ):
                filtered_rows.append(r)
        all_rows = filtered_rows

    # R5 模考保护：组卷池（exam_eligible_only）与显式包含时不隐藏，仅标注
    shield_ctx = await compute_exam_shield_context(
        db,
        user_id=user.id if user is not None else None,
        is_guest=guest,
        problem_ids=[r["id"] for r in all_rows],
        problem_set_ids=[ps.id],
        unlocked_paper_ids=unlocked_paper_ids or (),
        locked_paper_ids=locked_paper_ids or (),
        preloaded_attempted_pids=(
            {pid for pid, st in stats_by_pid.items() if st[0] > 0}
            if needs_full_stats
            else None
        ),
    )
    shielded_papers = shield_ctx.shielded_papers_summary(r["id"] for r in all_rows)
    hidden_count = 0
    if not (include_exam_protected or exam_eligible_only):
        kept_rows = [r for r in all_rows if not shield_ctx.is_shielded(r["id"])]
        hidden_count = len(all_rows) - len(kept_rows)
        all_rows = kept_rows

    priority_rank = {p: idx for idx, p in enumerate(SOURCE_PRIORITY_ORDER)}
    if sort_by == "question_type":
        all_rows.sort(key=lambda r: (normalize_question_type(r["question_type"]), r["order_index"] or 0))
    elif sort_by == "priority":
        all_rows.sort(
            key=lambda r: (
                priority_rank.get(problem_source_priority(r["source"], r["problem_metadata"]), 99),
                r["order_index"] or 0,
            )
        )
    elif sort_by == "difficulty":
        all_rows.sort(key=lambda r: (r["difficulty_layer"] or 2, r["order_index"] or 0))
    elif sort_by == "accuracy":

        def _acc_key(r: Any) -> tuple[bool, float, int]:
            _t, c, g = stats_by_pid.get(r["id"], (0, 0, 0))
            return (g == 0, (c / g) if g else 2.0, r["order_index"] or 0)

        all_rows.sort(key=_acc_key)
    elif sort_by == "created_at":
        all_rows.sort(key=lambda r: r["created_at"].isoformat() if r["created_at"] else "", reverse=True)

    total_count = len(all_rows)
    page_meta = all_rows[offset : offset + limit]
    if not page_meta:
        return {
            "problem_set_id": str(ps.id),
            "total": total_count,
            "limit": limit,
            "offset": offset,
            "exam_protected_hidden_count": hidden_count,
            "shielded_papers": shielded_papers,
            "items": [],
        }

    # 阶段 2：仅回表加载当页命中的 <=limit 道完整 PracticeProblem 与统计
    page_pids = [r["id"] for r in page_meta]
    page_prob_map: dict[uuid.UUID, PracticeProblem] = {}
    for pid_chunk in chunked_values(page_pids):
        p_rows = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.id.in_(pid_chunk)))
        ).scalars().all()
        for p in p_rows:
            page_prob_map[p.id] = p
    page_rows = [page_prob_map[pid] for pid in page_pids if pid in page_prob_map]

    if not guest and not needs_full_stats:
        stats_by_pid, suspended_pids, _ = await _load_user_problem_stats(
            db, user=user, problem_ids=page_pids
        )

    sec_rows = (
        await db.execute(
            select(ProblemSetSection.id, ProblemSetSection.title).where(
                ProblemSetSection.problem_set_id == ps.id
            )
        )
    ).all()
    section_titles = {sid: title for sid, title in sec_rows}
    can_edit = can_edit_problem_set(ps, user) if user is not None else False

    items = [
        serialize_set_problem_item(
            p,
            section_titles=section_titles,
            stats_by_pid=stats_by_pid,
            suspended_pids=suspended_pids,
            can_edit=can_edit,
            shield_payload=shield_ctx.problem_payload(p.id),
        )
        for p in page_rows
    ]
    return {
        "problem_set_id": str(ps.id),
        "total": total_count,
        "limit": limit,
        "offset": offset,
        "exam_protected_hidden_count": hidden_count,
        "shielded_papers": shielded_papers,
        "items": items,
    }


async def create_set_problem(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    question_type: str,
    question: str,
    options: dict[str, str] | None = None,
    correct_answer: str | None = None,
    explanation: str | None = None,
    difficulty_layer: int | None = None,
    knowledge_points: list[str] | None = None,
    section_id: uuid.UUID | None = None,
    source_priority: str | None = None,
    source_label: str | None = None,
) -> dict[str, Any]:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    if section_id is not None:
        sec = (
            await db.execute(
                select(ProblemSetSection.id).where(
                    ProblemSetSection.id == section_id,
                    ProblemSetSection.problem_set_id == ps.id,
                )
            )
        ).scalar_one_or_none()
        if sec is None:
            raise NotFoundError("ProblemSetSection", section_id)

    canon_qtype = normalize_question_type(question_type)
    norm_opts = normalize_question_options(options)
    norm_ans = correct_answer.strip() if isinstance(correct_answer, str) else None
    if canon_qtype == "mc" and norm_ans:
        norm_ans = normalize_mc_answer(norm_ans, norm_opts) or norm_ans
    elif canon_qtype == "tf" and norm_ans:
        norm_ans = normalize_tf_answer(norm_ans) or norm_ans

    max_order = (
        await db.execute(
            select(func.max(PracticeProblem.order_index)).where(
                PracticeProblem.problem_set_id == ps.id
            )
        )
    ).scalar_one_or_none()
    next_order = (int(max_order) + 1) if max_order is not None else 0

    prob = build_practice_problem(
        course_id=None,
        problem_set_id=ps.id,
        section_id=section_id,
        content_node_id=None,
        title=ps.title,
        question={
            "question_type": canon_qtype,
            "question": question.strip(),
            "options": norm_opts,
            "correct_answer": norm_ans,
            "explanation": explanation.strip() if isinstance(explanation, str) and explanation.strip() else None,
            "difficulty_layer": difficulty_layer or 2,
            "knowledge_points": [kp.strip() for kp in (knowledge_points or []) if str(kp).strip()],
        },
        order_index=next_order,
        knowledge_points=[kp.strip() for kp in (knowledge_points or []) if str(kp).strip()],
        source=SOURCE_IMPORTED,
        difficulty_layer_default=difficulty_layer or 2,
    )
    prob.source_owner = "user"
    _apply_source_fields(prob, source_priority=source_priority, source_label=source_label, provided={"source_priority", "source_label"})
    db.add(prob)
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()

    sec_titles: dict[uuid.UUID, str] = {}
    if section_id is not None:
        sec_title = (
            await db.execute(select(ProblemSetSection.title).where(ProblemSetSection.id == section_id))
        ).scalar_one_or_none()
        if sec_title:
            sec_titles[section_id] = sec_title
    return serialize_set_problem_item(
        prob,
        section_titles=sec_titles,
        stats_by_pid={},
        suspended_pids=set(),
        can_edit=True,
    )


def _apply_source_fields(
    prob: PracticeProblem,
    *,
    source_priority: str | None,
    source_label: str | None,
    provided: set[str],
    clear_source_label: bool = False,
) -> None:
    """写入单题出处优先级与出处标签（构造新 dict 触发脏检查）。"""
    meta = dict(prob.problem_metadata) if isinstance(prob.problem_metadata, dict) else {}
    changed = False
    if "source_priority" in provided and source_priority:
        if source_priority not in VALID_SOURCE_PRIORITIES:
            raise ValidationError(f"Unsupported source_priority: {source_priority}")
        meta["source_priority"] = source_priority
        changed = True
    if clear_source_label:
        meta.pop("source_label", None)
        changed = True
    elif "source_label" in provided:
        lbl = normalize_source_label(source_label)
        if lbl:
            meta["source_label"] = lbl
        else:
            meta.pop("source_label", None)
        changed = True
    if changed:
        prob.problem_metadata = meta or None


async def update_set_problem(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    problem_id: uuid.UUID,
    user: User,
    question_type: str | None = None,
    question: str | None = None,
    options: dict[str, str] | None = None,
    correct_answer: str | None = None,
    explanation: str | None = None,
    difficulty_layer: int | None = None,
    knowledge_points: list[str] | None = None,
    section_id: uuid.UUID | None = None,
    clear_section: bool = False,
    fields_set: set[str] | None = None,
    source_priority: str | None = None,
    source_label: str | None = None,
) -> dict[str, Any]:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    prob = (
        await db.execute(
            select(PracticeProblem).where(
                PracticeProblem.id == problem_id,
                PracticeProblem.problem_set_id == ps.id,
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if prob is None:
        raise NotFoundError("Problem", problem_id)

    provided = fields_set or set()
    if "question_type" in provided and question_type is not None:
        prob.question_type = normalize_question_type(question_type)
    if "question" in provided and question is not None:
        cleaned = question.strip()
        if not cleaned:
            raise ValidationError("Question text cannot be empty.")
        prob.question = cleaned
    if "options" in provided:
        prob.options = normalize_question_options(options)
    if "correct_answer" in provided:
        norm_ans = correct_answer.strip() if isinstance(correct_answer, str) else None
        if prob.question_type == "mc" and norm_ans:
            norm_ans = normalize_mc_answer(norm_ans, prob.options) or norm_ans
        elif prob.question_type == "tf" and norm_ans:
            norm_ans = normalize_tf_answer(norm_ans) or norm_ans
        prob.correct_answer = norm_ans
    if "explanation" in provided:
        prob.explanation = explanation.strip() if isinstance(explanation, str) and explanation.strip() else None
    if "difficulty_layer" in provided and difficulty_layer in (1, 2, 3):
        prob.difficulty_layer = difficulty_layer
    if "knowledge_points" in provided and knowledge_points is not None:
        prob.knowledge_points = [kp.strip() for kp in knowledge_points if str(kp).strip()]
    if clear_section:
        prob.section_id = None
    elif "section_id" in provided and section_id is not None:
        sec = (
            await db.execute(
                select(ProblemSetSection.id).where(
                    ProblemSetSection.id == section_id,
                    ProblemSetSection.problem_set_id == ps.id,
                )
            )
        ).scalar_one_or_none()
        if sec is None:
            raise NotFoundError("ProblemSetSection", section_id)
        prob.section_id = section_id

    _apply_source_fields(prob, source_priority=source_priority, source_label=source_label, provided=provided)
    prob.source_owner = "user" if prob.source_owner == "user" else "ai+user_edited"
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()

    sec_titles: dict[uuid.UUID, str] = {}
    if prob.section_id is not None:
        st = (
            await db.execute(select(ProblemSetSection.title).where(ProblemSetSection.id == prob.section_id))
        ).scalar_one_or_none()
        if st:
            sec_titles[prob.section_id] = st
    stats_by_pid, suspended_pids, _ = await _load_user_problem_stats(
        db, user=user, problem_ids=[prob.id]
    )
    return serialize_set_problem_item(
        prob,
        section_titles=sec_titles,
        stats_by_pid=stats_by_pid,
        suspended_pids=suspended_pids,
        can_edit=True,
    )


async def delete_set_problem(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    problem_id: uuid.UUID,
    user: User,
) -> None:
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    prob = (
        await db.execute(
            select(PracticeProblem).where(
                PracticeProblem.id == problem_id,
                PracticeProblem.problem_set_id == ps.id,
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if prob is None:
        raise NotFoundError("Problem", problem_id)
    prob.is_archived = True
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await cascade_after_problems_removed(db, [prob])


async def _load_editable_set_problems(
    db: AsyncSession,
    *,
    ps: ProblemSet,
    problem_ids: list[uuid.UUID],
) -> list[PracticeProblem]:
    ids = list(dict.fromkeys(problem_ids))
    if not ids:
        return []
    return list(
        (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.id.in_(ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).scalars().all()
    )


async def batch_update_set_problems(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    problem_ids: list[uuid.UUID],
    fields_set: set[str],
    section_id: uuid.UUID | None = None,
    clear_section: bool = False,
    difficulty_layer: int | None = None,
    source_priority: str | None = None,
    source_label: str | None = None,
    clear_source_label: bool = False,
    add_knowledge_points: list[str] | None = None,
) -> dict[str, Any]:
    """题目集内批量改章节/难度/出处/知识点（仅拥有者）。"""
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    target_section: uuid.UUID | None = None
    if not clear_section and "section_id" in fields_set and section_id is not None:
        sec = (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.id == section_id,
                    ProblemSetSection.problem_set_id == ps.id,
                )
            )
        ).scalar_one_or_none()
        if sec is None:
            raise NotFoundError("ProblemSetSection", section_id)
        if sec.section_type != "chapter":
            raise ValidationError("Problems can only be assigned to chapter sections.")
        target_section = sec.id
    probs = await _load_editable_set_problems(db, ps=ps, problem_ids=problem_ids)
    add_kps = [kp.strip() for kp in (add_knowledge_points or []) if str(kp).strip()]
    for p in probs:
        if clear_section:
            p.section_id = None
        elif target_section is not None:
            p.section_id = target_section
        if difficulty_layer in (1, 2, 3):
            p.difficulty_layer = difficulty_layer
        _apply_source_fields(
            p,
            source_priority=source_priority,
            source_label=source_label,
            provided=fields_set,
            clear_source_label=clear_source_label,
        )
        if add_kps:
            existing = [str(k) for k in (p.knowledge_points or []) if str(k).strip()] if isinstance(p.knowledge_points, list) else []
            merged = list(dict.fromkeys(existing + add_kps))
            p.knowledge_points = merged
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return {
        "updated": len(probs),
        "skipped": len(set(problem_ids)) - len(probs),
        "problem_ids": [str(p.id) for p in probs],
    }


async def batch_delete_set_problems(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    problem_ids: list[uuid.UUID],
) -> dict[str, Any]:
    """批量软归档集内题目，并级联清理套卷死引用与 Fork 壓碑。"""
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    probs = await _load_editable_set_problems(db, ps=ps, problem_ids=problem_ids)
    for p in probs:
        p.is_archived = True
    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await cascade_after_problems_removed(db, probs)
    return {
        "updated": len(probs),
        "skipped": len(set(problem_ids)) - len(probs),
        "problem_ids": [str(p.id) for p in probs],
    }


async def update_user_set_preference(
    db: AsyncSession,
    *,
    user: User,
    problem_set_id: uuid.UUID,
    include_in_today_queue: bool,
) -> dict[str, Any]:
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot change today-queue preferences.")
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)

    pref = (
        await db.execute(
            select(UserProblemSetPreference).where(
                UserProblemSetPreference.user_id == user.id,
                UserProblemSetPreference.problem_set_id == ps.id,
            )
        )
    ).scalar_one_or_none()
    if pref is None:
        pref = UserProblemSetPreference(
            user_id=user.id,
            problem_set_id=ps.id,
            include_in_today_queue=bool(include_in_today_queue),
        )
        db.add(pref)
    else:
        pref.include_in_today_queue = bool(include_in_today_queue)
        pref.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return {
        "problem_set_id": ps.id,
        "include_in_today_queue": bool(pref.include_in_today_queue),
    }


async def _get_paper_section_or_404(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
) -> ProblemSetSection:
    sec = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.id == section_id,
                ProblemSetSection.problem_set_id == problem_set_id,
                ProblemSetSection.section_type == "paper",
            )
        )
    ).scalar_one_or_none()
    if sec is None:
        raise NotFoundError("ProblemSetSection", section_id)
    return sec


async def get_problem_set_paper_detail(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User | None,
) -> dict[str, Any]:
    """获取真题集套卷大题结构与安全题面预览（保留空大题与 target_count，D23 零答案解析）。"""
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    sec = await _get_paper_section_or_404(db, problem_set_id=ps.id, section_id=section_id)
    cfg = sec.paper_config if isinstance(sec.paper_config, dict) else {}
    raw_sections = cfg.get("sections") if isinstance(cfg.get("sections"), list) else []

    sections_out: list[dict[str, Any]] = []
    total_q = 0
    total_pts = 0.0

    if raw_sections:
        all_pids: list[uuid.UUID] = []
        for s in raw_sections:
            if not isinstance(s, dict):
                continue
            for raw_pid in s.get("problem_ids") or []:
                try:
                    all_pids.append(uuid.UUID(str(raw_pid)))
                except ValueError:
                    continue
        prob_map: dict[uuid.UUID, PracticeProblem] = {}
        if all_pids:
            prob_rows = (
                await db.execute(
                    select(PracticeProblem).where(
                        PracticeProblem.problem_set_id == ps.id,
                        PracticeProblem.id.in_(list(dict.fromkeys(all_pids))),
                        PracticeProblem.is_archived.is_(False),
                    )
                )
            ).scalars().all()
            prob_map = {p.id: p for p in prob_rows}

        for idx, s in enumerate(raw_sections, start=1):
            if not isinstance(s, dict):
                continue
            pts = round(float(s.get("points_per_question", 1.0) or 1.0), 2)
            kept_pids: list[uuid.UUID] = []
            previews: list[dict[str, Any]] = []
            for raw_pid in s.get("problem_ids") or []:
                try:
                    pid = uuid.UUID(str(raw_pid))
                except ValueError:
                    continue
                p = prob_map.get(pid)
                if p is None:
                    continue
                kept_pids.append(pid)
                previews.append(
                    {
                        "problem_id": p.id,
                        "question_type": normalize_question_type(p.question_type),
                        "question": p.question,
                        "options": normalize_question_options(p.options),
                        "difficulty_layer": p.difficulty_layer,
                        "source_priority": problem_source_priority(p.source, p.problem_metadata),
                        "source_label": problem_source_label(p.problem_metadata),
                        "knowledge_points": extract_problem_concept_names(p.knowledge_points),
                        "points": pts,
                        "problem_set_id": p.problem_set_id,
                        "section_id": p.section_id,
                        "is_archived": bool(p.is_archived),
                    }
                )
            total_q += len(kept_pids)
            total_pts += len(kept_pids) * pts
            raw_target = s.get("target_count")
            sections_out.append(
                {
                    "id": str(s.get("id") or f"sec-{idx}"),
                    "title": str(s.get("title") or f"Section {idx}"),
                    "question_type": normalize_question_type(str(s.get("question_type") or "mc")),
                    "points_per_question": pts,
                    "target_count": int(raw_target) if isinstance(raw_target, int) else None,
                    "problem_ids": kept_pids,
                    "problems": previews,
                }
            )
    else:
        # 回退：未配置 paper_config.sections 时按直属 section_id 题目按题型分组预览
        direct_rows = (
            await db.execute(
                select(PracticeProblem)
                .where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.section_id == sec.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
                .order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        ).scalars().all()
        grouped: dict[str, list[PracticeProblem]] = defaultdict(list)
        for p in direct_rows:
            grouped[normalize_question_type(p.question_type)].append(p)
        for idx, (qtype, probs) in enumerate(grouped.items(), start=1):
            spec = get_question_type_spec(qtype)
            pts = round(float(spec.default_points), 2)
            previews = [
                {
                    "problem_id": p.id,
                    "question_type": normalize_question_type(p.question_type),
                    "question": p.question,
                    "options": normalize_question_options(p.options),
                    "difficulty_layer": p.difficulty_layer,
                    "source_priority": problem_source_priority(p.source, p.problem_metadata),
                    "source_label": problem_source_label(p.problem_metadata),
                    "knowledge_points": extract_problem_concept_names(p.knowledge_points),
                    "points": pts,
                    "problem_set_id": p.problem_set_id,
                    "section_id": p.section_id,
                    "is_archived": bool(p.is_archived),
                }
                for p in probs
            ]
            total_q += len(probs)
            total_pts += len(probs) * pts
            sections_out.append(
                {
                    "id": f"sec-{idx}",
                    "title": spec.default_section_title if spec.canonical != "unknown" else qtype,
                    "question_type": qtype,
                    "points_per_question": pts,
                    "target_count": len(probs),
                    "problem_ids": [p.id for p in probs],
                    "problems": previews,
                }
            )

    return {
        "section_id": sec.id,
        "problem_set_id": ps.id,
        "title": sec.title,
        "description": sec.description,
        "duration_minutes": cfg.get("duration_minutes"),
        "year": cfg.get("year"),
        "source_label": cfg.get("source_label"),
        "origin": cfg.get("origin"),
        "total_questions": total_q,
        "total_points": round(total_pts, 2),
        "sections": sections_out,
        "created_at": as_utc(sec.created_at),
        "updated_at": as_utc(sec.updated_at),
    }


async def export_problem_set_paper_markdown(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User | None,
    include_answers: bool = False,
) -> dict[str, Any]:
    """将真题集套卷导出为 Markdown（严格 D23 防泄题与访客保护）。"""
    from models.quiz_round import QuizRound
    from services.practice.exam_papers import render_exam_paper_markdown
    from services.practice.exam_service import EXAM_GRACE_SECONDS

    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    sec = await _get_paper_section_or_404(db, problem_set_id=ps.id, section_id=section_id)

    guest = is_guest_user(user) or user is None
    if include_answers and guest:
        raise PermissionDeniedError("Guest users can only export question-only paper Markdown.")

    if include_answers and user is not None:
        # 不区分课程/工坊作用域：任意场景下该套卷有进行中考试均禁止导出答案（R10 跨端防泄题）
        in_progress_rounds = (
            await db.execute(
                select(QuizRound).where(
                    QuizRound.user_id == user.id,
                    QuizRound.problem_set_id == ps.id,
                    QuizRound.section_id == sec.id,
                    QuizRound.kind == "exam",
                    QuizRound.status == "in_progress",
                )
            )
        ).scalars().all()
        now_utc = datetime.now(timezone.utc)
        for r in in_progress_rounds:
            if r.expires_at is None or (
                as_utc(r.expires_at) + timedelta(seconds=EXAM_GRACE_SECONDS) > now_utc
            ):
                raise ConflictError(
                    "Cannot export answer key while an exam based on this paper is in progress."
                )

    detail = await get_problem_set_paper_detail(
        db, problem_set_id=ps.id, section_id=sec.id, user=user
    )
    all_pids: list[uuid.UUID] = []
    render_sections: list[dict[str, Any]] = []
    for s in detail["sections"]:
        pids = list(s["problem_ids"])
        all_pids.extend(pids)
        render_sections.append(
            {
                "id": s["id"],
                "title": s["title"],
                "question_type": s["question_type"],
                "points_per_question": s["points_per_question"],
                "problem_ids": [str(pid) for pid in pids],
            }
        )

    prob_map: dict[uuid.UUID, PracticeProblem] = {}
    if all_pids:
        prob_rows = (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.id.in_(list(dict.fromkeys(all_pids))),
                    PracticeProblem.is_archived.is_(False),
                )
            )
        ).scalars().all()
        prob_map = {p.id: p for p in prob_rows}

    filename, markdown = render_exam_paper_markdown(
        title=sec.title,
        sections=render_sections,
        prob_map=prob_map,
        duration_minutes=detail.get("duration_minutes"),
        include_answers=include_answers,
    )
    return {
        "section_id": sec.id,
        "problem_set_id": ps.id,
        "filename": filename,
        "include_answers": include_answers,
        "markdown": markdown,
    }


async def import_problem_set_paper(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    title: str,
    raw_text: str,
    input_format: str = "auto",
    duration_minutes: int | None = 120,
    year: int | None = None,
    source_priority: str = "past_exam",
    source_label: str | None = None,
    section_points_by_type: dict[str, float] | None = None,
    use_llm_parser: bool = True,
    auto_complete_solutions: bool = True,
    filename: str | None = None,
    paper_kind: str | None = None,
    exam_shield: bool | None = None,
) -> dict[str, Any]:
    """向任意题目集整卷导入（R3 已解除组织模式硬锁；先无写锁 LLM 解析与题库入库，校验非空后再建套卷，service 层仅 flush）。"""
    from services.practice.exam_papers import (
        compute_paper_totals,
        group_imported_problems_into_sections,
    )
    from services.practice.importer import import_practice_problems

    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)
    cleaned_title = (title or "").strip()[:200]
    if not cleaned_title:
        raise ValidationError("Paper title cannot be empty.")
    if duration_minutes is not None and (duration_minutes < 5 or duration_minutes > 600):
        raise ValidationError("duration_minutes must be between 5 and 600.")
    if year is not None and (year < 1990 or year > 2100):
        raise ValidationError("year must be between 1990 and 2100.")
    effective_label = normalize_source_label(source_label) or normalize_source_label(cleaned_title)

    # 阶段 1：严格无写锁先完成切题、去重与补解（不提前 flush ProblemSetSection）
    res = await import_practice_problems(
        db,
        course_id=None,
        problem_set_id=ps.id,
        section_id=None,
        ignore_item_section_id=True,
        write_course_id=False,
        raw_text=raw_text,
        input_format=input_format,
        skip_duplicates=True,
        dry_run=False,
        check_coverage=False,
        use_llm_parser=use_llm_parser,
        auto_complete_solutions=auto_complete_solutions,
        source_priority=source_priority,
        source_label=effective_label,
        filename=filename,
    )

    if not res.ordered_problem_ids:
        await db.rollback()
        raise ValidationError("No valid questions were parsed from the uploaded exam paper.")

    prob_rows = (
        await db.execute(
            select(PracticeProblem).where(
                PracticeProblem.problem_set_id == ps.id,
                PracticeProblem.id.in_(res.ordered_problem_ids),
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).scalars().all()
    prob_by_id = {p.id: p for p in prob_rows}

    sections = group_imported_problems_into_sections(
        res.ordered_problem_ids,
        prob_by_id,
        section_points_by_type=section_points_by_type,
    )
    if not sections:
        await db.rollback()
        raise ValidationError("No exam-eligible questions were found in the imported paper.")

    # 阶段 2：校验非空后再创建套卷 Section，并仅对本批新建题回填 section_id
    max_ord = (
        await db.execute(
            select(func.max(ProblemSetSection.order_index)).where(
                ProblemSetSection.problem_set_id == ps.id
            )
        )
    ).scalar_one_or_none()
    next_ord = (int(max_ord) + 1) if max_ord is not None else 0

    raw_cfg = {
        "duration_minutes": duration_minutes,
        "year": year,
        "source_label": effective_label,
        "origin": "imported",
        **clean_paper_kind_and_shield({"paper_kind": paper_kind, "exam_shield": exam_shield}),
        "sections": [
            {
                "id": s["id"],
                "title": s["title"],
                "question_type": s["question_type"],
                "points_per_question": s["points_per_question"],
                "target_count": s["target_count"],
                "problem_ids": s["problem_ids"],
            }
            for s in sections
        ],
    }
    norm_cfg = await _validate_and_normalize_paper_config(
        db, problem_set_id=ps.id, raw_config=raw_cfg
    )
    paper_sec = ProblemSetSection(
        problem_set_id=ps.id,
        parent_id=None,
        section_type="paper",
        title=cleaned_title,
        order_index=next_ord,
        paper_config=norm_cfg,
    )
    db.add(paper_sec)
    await db.flush()

    for created_prob in res.created_problems:
        created_prob.section_id = paper_sec.id

    ps.updated_at = datetime.now(timezone.utc)
    await db.flush()

    total_q, total_pts, _ = compute_paper_totals(sections)
    section_payload = {
        "id": paper_sec.id,
        "problem_set_id": paper_sec.problem_set_id,
        "parent_id": paper_sec.parent_id,
        "section_type": paper_sec.section_type,
        "title": paper_sec.title,
        "description": paper_sec.description,
        "order_index": paper_sec.order_index,
        "problem_count": _count_paper_section_problems(paper_sec, len(res.created_problems)),
        "paper_config": paper_sec.paper_config,
        "created_at": as_utc(paper_sec.created_at),
        "updated_at": as_utc(paper_sec.updated_at),
    }
    failed_items = [
        {"index": f.index, "reason": f.reason, "snippet": f.snippet}
        for f in (res.failed_items or [])
    ]
    return {
        "section": section_payload,
        "parsed_count": res.parsed_count,
        "created_count": res.created_count,
        "skipped_duplicates": res.skipped_duplicates,
        "total_questions": total_q,
        "total_points": total_pts,
        "warnings": list(res.warnings or []),
        "failed_items": failed_items,
    }
