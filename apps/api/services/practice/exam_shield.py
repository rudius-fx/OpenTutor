"""R5 全链路「模考保护 🔒」引擎（v0.47.0）。

取代旧 D14 按单题 ``source_priority`` 的盲拦截，改为**套卷级**防剧透：

- 每套固定套卷（``ProblemSetSection.section_type == "paper"``）或课程动态试卷
  （``GeneratedAsset.asset_type == "exam_paper"``）拥有默认 ``exam_shield``；
- 登录用户可在 ``user_paper_preferences`` 中存储个人覆盖（lock / unlock）；
- 用户有效交卷（``status == "completed"`` 且至少 1 题非空作答）后自动对该用户解锁；
- 已作答过的题目对该用户**永不倒锁**；
- 一题被多卷引用时取 OR 保守合并；
- 访客不查库，通过 ``unlocked_paper_ids`` / ``locked_paper_ids`` 透传本地偏好。

本模块只读，不提交事务。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Collection, Iterable, Literal, Sequence

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc

SHIELD_TARGET_SECTION = "section"
SHIELD_TARGET_COURSE_PAPER = "course_paper"
VALID_SHIELD_TARGETS = (SHIELD_TARGET_SECTION, SHIELD_TARGET_COURSE_PAPER)
VALID_SHIELD_OVERRIDES = ("lock", "unlock")
VALID_PAPER_KINDS = ("past_exam", "mock", "practice")
MAX_CLIENT_PAPER_IDS = 200

ShieldOverride = Literal["lock", "unlock"]


# ── 纯函数：默认配置推断 ──


def normalize_paper_kind(raw: Any) -> str | None:
    if isinstance(raw, str) and raw.strip().lower() in VALID_PAPER_KINDS:
        return raw.strip().lower()
    return None


def default_shield_for_kind(kind: str) -> bool:
    return kind in ("past_exam", "mock")


def resolve_section_paper_defaults(paper_config: dict[str, Any] | None) -> tuple[str, bool]:
    """固定套卷默认：显式值优先；历史套卷（v0.47 前仅存在于真题集）默认 past_exam + 开启保护。"""
    cfg = paper_config if isinstance(paper_config, dict) else {}
    kind = normalize_paper_kind(cfg.get("paper_kind")) or "past_exam"
    raw_shield = cfg.get("exam_shield")
    shield = bool(raw_shield) if isinstance(raw_shield, bool) else default_shield_for_kind(kind)
    return kind, shield


def resolve_course_paper_defaults(metadata: dict[str, Any] | None) -> tuple[str, bool]:
    """课程动态试卷默认：显式值优先；否则按历史 ``source_priority`` 推断（真题/押题→past_exam，模拟→mock，其余→practice）。"""
    meta = metadata if isinstance(metadata, dict) else {}
    kind = normalize_paper_kind(meta.get("paper_kind"))
    if kind is None:
        prio = str(meta.get("source_priority") or "").strip().lower()
        if prio in ("past_exam", "predicted"):
            kind = "past_exam"
        elif prio == "mock":
            kind = "mock"
        else:
            kind = "practice"
    raw_shield = meta.get("exam_shield")
    shield = bool(raw_shield) if isinstance(raw_shield, bool) else default_shield_for_kind(kind)
    return kind, shield


def clean_paper_kind_and_shield(raw: dict[str, Any] | None) -> dict[str, Any]:
    """从请求/配置字典中提取并校验 paper_kind 与 exam_shield（仅返回显式提供的合法键）。"""
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    kind = normalize_paper_kind(raw.get("paper_kind"))
    if kind is not None:
        out["paper_kind"] = kind
    if isinstance(raw.get("exam_shield"), bool):
        out["exam_shield"] = raw["exam_shield"]
    return out


def resolve_effective_paper_shield(
    *,
    default_shield: bool,
    user_override: str | None,
    override_updated_at: datetime | None,
    latest_completed_at: datetime | None,
) -> tuple[bool, str]:
    """返回 ``(effective_shield, reason)``。

    规则：个人覆盖若晚于（或等于）最近一次有效交卷时间则优先；否则交卷自动解锁；否则取套卷默认。
    """
    if user_override in VALID_SHIELD_OVERRIDES:
        if latest_completed_at is None or (
            override_updated_at is not None
            and as_utc(override_updated_at) >= as_utc(latest_completed_at)
        ):
            return (
                user_override == "lock",
                "override_lock" if user_override == "lock" else "override_unlock",
            )
    if latest_completed_at is not None:
        return False, "completed_unlock"
    return default_shield, ("paper_default_lock" if default_shield else "paper_default_open")


def parse_client_paper_ids(raw: Iterable[Any] | None) -> set[uuid.UUID]:
    """解析访客透传的套卷 ID（容错丢弃非法值，最多 200 个）。"""
    out: set[uuid.UUID] = set()
    if not raw:
        return out
    for item in raw:
        if len(out) >= MAX_CLIENT_PAPER_IDS:
            break
        try:
            out.add(item if isinstance(item, uuid.UUID) else uuid.UUID(str(item)))
        except (TypeError, ValueError):
            continue
    return out


# ── 数据结构 ──


@dataclass
class PaperShieldInfo:
    target_type: str
    target_id: uuid.UUID
    title: str
    problem_set_id: uuid.UUID | None
    course_id: uuid.UUID | None
    paper_kind: str
    default_shield: bool
    effective_shield: bool
    reason: str
    user_override: str | None = None
    completed_at: datetime | None = None
    problem_ids: set[uuid.UUID] = field(default_factory=set)

    def to_state(self) -> dict[str, Any]:
        return {
            "target_type": self.target_type,
            "target_id": self.target_id,
            "paper_kind": self.paper_kind,
            "default_shield": self.default_shield,
            "effective_shield": self.effective_shield,
            "reason": self.reason,
            "user_override": self.user_override,
            "completed_at": as_utc(self.completed_at) if self.completed_at else None,
        }


@dataclass
class ExamShieldContext:
    papers: dict[uuid.UUID, PaperShieldInfo] = field(default_factory=dict)
    papers_by_problem: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=dict)
    shielded_problem_ids: set[uuid.UUID] = field(default_factory=set)

    def is_shielded(self, problem_id: uuid.UUID) -> bool:
        return problem_id in self.shielded_problem_ids

    def active_protecting_papers(self, problem_id: uuid.UUID) -> list[PaperShieldInfo]:
        if problem_id not in self.shielded_problem_ids:
            return []
        return [
            self.papers[pid]
            for pid in self.papers_by_problem.get(problem_id, [])
            if pid in self.papers and self.papers[pid].effective_shield
        ]

    def problem_payload(self, problem_id: uuid.UUID) -> dict[str, Any]:
        protecting = self.active_protecting_papers(problem_id)
        return {
            "is_exam_protected": bool(protecting),
            "protected_paper_ids": [str(p.target_id) for p in protecting],
            "protected_paper_titles": [p.title for p in protecting],
        }

    def shielded_papers_summary(self, problem_ids: Iterable[uuid.UUID]) -> list[dict[str, Any]]:
        counts: dict[uuid.UUID, int] = defaultdict(int)
        for pid in problem_ids:
            for paper in self.active_protecting_papers(pid):
                counts[paper.target_id] += 1
        out: list[dict[str, Any]] = []
        for paper_id, cnt in counts.items():
            info = self.papers[paper_id]
            out.append(
                {
                    "paper_id": str(paper_id),
                    "target_type": info.target_type,
                    "title": info.title,
                    "problem_set_id": str(info.problem_set_id) if info.problem_set_id else None,
                    "hidden_count": cnt,
                    "paper_kind": info.paper_kind,
                    "reason": info.reason,
                }
            )
        out.sort(key=lambda x: (-x["hidden_count"], x["title"]))
        return out


def _to_uuid(raw: Any) -> uuid.UUID | None:
    if isinstance(raw, uuid.UUID):
        return raw
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None


def extract_config_problem_ids(config: dict[str, Any] | None) -> set[uuid.UUID]:
    out: set[uuid.UUID] = set()
    if not isinstance(config, dict):
        return out
    secs = config.get("sections")
    if not isinstance(secs, list):
        return out
    for sec in secs:
        if not isinstance(sec, dict):
            continue
        for raw_pid in sec.get("problem_ids") or []:
            pid = _to_uuid(raw_pid)
            if pid is not None:
                out.add(pid)
    return out


# ── 批量解析 ──


async def _load_paper_infos(
    db: AsyncSession,
    *,
    problem_set_ids: set[uuid.UUID],
    course_ids: set[uuid.UUID],
) -> dict[uuid.UUID, PaperShieldInfo]:
    from models.generated_asset import GeneratedAsset
    from models.practice import PracticeProblem
    from models.problem_set import ProblemSetSection

    papers: dict[uuid.UUID, PaperShieldInfo] = {}
    if problem_set_ids:
        secs = (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.problem_set_id.in_(list(problem_set_ids)),
                    ProblemSetSection.section_type == "paper",
                )
            )
        ).scalars().all()
        if secs:
            sec_ids = [s.id for s in secs]
            direct_rows = (
                await db.execute(
                    select(PracticeProblem.section_id, PracticeProblem.id).where(
                        PracticeProblem.section_id.in_(sec_ids),
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            ).all()
            direct_by_sec: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
            for sid, pid in direct_rows:
                direct_by_sec[sid].add(pid)
            for sec in secs:
                kind, shield = resolve_section_paper_defaults(sec.paper_config)
                pids = extract_config_problem_ids(sec.paper_config) | direct_by_sec.get(sec.id, set())
                papers[sec.id] = PaperShieldInfo(
                    target_type=SHIELD_TARGET_SECTION,
                    target_id=sec.id,
                    title=sec.title,
                    problem_set_id=sec.problem_set_id,
                    course_id=None,
                    paper_kind=kind,
                    default_shield=shield,
                    effective_shield=shield,
                    reason="paper_default_lock" if shield else "paper_default_open",
                    problem_ids=pids,
                )
    if course_ids:
        assets = (
            await db.execute(
                select(GeneratedAsset).where(
                    GeneratedAsset.asset_type == "exam_paper",
                    GeneratedAsset.is_archived.is_(False),
                    GeneratedAsset.course_id.in_(list(course_ids)),
                )
            )
        ).scalars().all()
        for asset in assets:
            kind, shield = resolve_course_paper_defaults(asset.metadata_)
            content = asset.content if isinstance(asset.content, dict) else {}
            papers[asset.id] = PaperShieldInfo(
                target_type=SHIELD_TARGET_COURSE_PAPER,
                target_id=asset.id,
                title=asset.title or "",
                problem_set_id=None,
                course_id=asset.course_id,
                paper_kind=kind,
                default_shield=shield,
                effective_shield=shield,
                reason="paper_default_lock" if shield else "paper_default_open",
                problem_ids=extract_config_problem_ids(content),
            )
    return papers


async def _load_completed_at(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    section_ids: list[uuid.UUID],
    course_paper_ids: set[uuid.UUID],
    course_ids: set[uuid.UUID],
) -> dict[uuid.UUID, datetime]:
    """加载用户对相关套卷的最近有效交卷时间（completed 且至少 1 题非空作答）。"""
    from models.generated_asset import GeneratedAsset
    from models.quiz_round import QuizRound, QuizRoundItem

    answered_expr = func.sum(
        case(
            (
                (QuizRoundItem.user_answer.isnot(None))
                & (func.trim(QuizRoundItem.user_answer) != ""),
                1,
            ),
            else_=0,
        )
    )
    done_at = func.coalesce(QuizRound.completed_at, QuizRound.created_at)
    out: dict[uuid.UUID, datetime] = {}

    if section_ids:
        rows = (
            await db.execute(
                select(QuizRound.section_id, func.max(done_at))
                .join(QuizRoundItem, QuizRoundItem.round_id == QuizRound.id)
                .where(
                    QuizRound.user_id == user_id,
                    QuizRound.kind == "exam",
                    QuizRound.status == "completed",
                    QuizRound.section_id.in_(section_ids),
                )
                .group_by(QuizRound.id, QuizRound.section_id)
                .having(answered_expr > 0)
            )
        ).all()
        for sid, ts in rows:
            if sid is None or ts is None:
                continue
            prev = out.get(sid)
            if prev is None or as_utc(ts) > as_utc(prev):
                out[sid] = ts

    if course_paper_ids and course_ids:
        round_rows = (
            await db.execute(
                select(QuizRound.id, func.max(done_at))
                .join(QuizRoundItem, QuizRoundItem.round_id == QuizRound.id)
                .where(
                    QuizRound.user_id == user_id,
                    QuizRound.kind == "exam",
                    QuizRound.status == "completed",
                    QuizRound.course_id.in_(list(course_ids)),
                    QuizRound.section_id.is_(None),
                )
                .group_by(QuizRound.id)
                .having(answered_expr > 0)
            )
        ).all()
        ts_by_round = {rid: ts for rid, ts in round_rows if ts is not None}
        if ts_by_round:
            metas = (
                await db.execute(
                    select(GeneratedAsset.batch_id, GeneratedAsset.content).where(
                        GeneratedAsset.user_id == user_id,
                        GeneratedAsset.asset_type == "exam_round_meta",
                        GeneratedAsset.batch_id.in_(list(ts_by_round.keys())),
                    )
                )
            ).all()
            for batch_id, content in metas:
                if not isinstance(content, dict):
                    continue
                paper_id = _to_uuid(content.get("paper_id"))
                if paper_id is None or paper_id not in course_paper_ids:
                    continue
                ts = ts_by_round.get(batch_id)
                if ts is None:
                    continue
                prev = out.get(paper_id)
                if prev is None or as_utc(ts) > as_utc(prev):
                    out[paper_id] = ts
    return out


async def compute_exam_shield_context(
    db: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    is_guest: bool = False,
    problem_ids: Sequence[uuid.UUID] | Collection[uuid.UUID],
    problem_set_ids: Iterable[uuid.UUID | None] = (),
    course_ids: Iterable[uuid.UUID | None] = (),
    unlocked_paper_ids: Collection[uuid.UUID] = (),
    locked_paper_ids: Collection[uuid.UUID] = (),
    preloaded_attempted_pids: Collection[uuid.UUID] | None = None,
) -> ExamShieldContext:
    """零 N+1 批量计算一组题目对当前用户的模考保护状态。"""
    from models.practice import PracticeResult
    from models.problem_set import CourseProblemSet, UserPaperPreference

    ctx = ExamShieldContext()
    target_pids = {pid for pid in problem_ids if pid is not None}
    if not target_pids:
        return ctx

    ps_ids = {pid for pid in problem_set_ids if pid is not None}
    c_ids = {cid for cid in course_ids if cid is not None}
    if c_ids:
        mounted = (
            await db.execute(
                select(CourseProblemSet.problem_set_id).where(
                    CourseProblemSet.course_id.in_(list(c_ids))
                )
            )
        ).scalars().all()
        ps_ids.update(mounted)

    all_papers = await _load_paper_infos(db, problem_set_ids=ps_ids, course_ids=c_ids)
    papers = {pid: info for pid, info in all_papers.items() if info.problem_ids & target_pids}
    if not papers:
        return ctx

    guest = is_guest or user_id is None
    if guest:
        unlocked = set(unlocked_paper_ids or ())
        locked = set(locked_paper_ids or ())
        for paper_id, info in papers.items():
            if paper_id in locked:
                info.effective_shield, info.reason, info.user_override = True, "override_lock", "lock"
            elif paper_id in unlocked:
                info.effective_shield, info.reason, info.user_override = False, "override_unlock", "unlock"
        attempted: set[uuid.UUID] = set(preloaded_attempted_pids or ())
    else:
        assert user_id is not None
        prefs = (
            await db.execute(
                select(UserPaperPreference).where(
                    UserPaperPreference.user_id == user_id,
                    UserPaperPreference.target_id.in_(list(papers.keys())),
                )
            )
        ).scalars().all()
        pref_by_target = {
            p.target_id: p
            for p in prefs
            if p.target_type in VALID_SHIELD_TARGETS
            and papers.get(p.target_id) is not None
            and papers[p.target_id].target_type == p.target_type
        }
        section_ids = [pid for pid, i in papers.items() if i.target_type == SHIELD_TARGET_SECTION]
        course_paper_ids = {pid for pid, i in papers.items() if i.target_type == SHIELD_TARGET_COURSE_PAPER}
        completed = await _load_completed_at(
            db,
            user_id=user_id,
            section_ids=section_ids,
            course_paper_ids=course_paper_ids,
            course_ids={i.course_id for i in papers.values() if i.course_id is not None},
        )
        for paper_id, info in papers.items():
            pref = pref_by_target.get(paper_id)
            info.user_override = pref.shield_override if pref is not None else None
            info.completed_at = completed.get(paper_id)
            info.effective_shield, info.reason = resolve_effective_paper_shield(
                default_shield=info.default_shield,
                user_override=info.user_override,
                override_updated_at=(pref.updated_at or pref.created_at) if pref is not None else None,
                latest_completed_at=info.completed_at,
            )
        if preloaded_attempted_pids is not None:
            attempted = set(preloaded_attempted_pids)
        else:
            attempted = set(
                (
                    await db.execute(
                        select(PracticeResult.problem_id)
                        .where(
                            PracticeResult.user_id == user_id,
                            PracticeResult.problem_id.in_(list(target_pids)),
                        )
                        .distinct()
                    )
                ).scalars().all()
            )

    ctx.papers = papers
    for paper_id, info in papers.items():
        for pid in info.problem_ids & target_pids:
            ctx.papers_by_problem.setdefault(pid, []).append(paper_id)
            if info.effective_shield and pid not in attempted:
                ctx.shielded_problem_ids.add(pid)
    return ctx


async def compute_paper_shield_states(
    db: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    is_guest: bool = False,
    problem_set_ids: Iterable[uuid.UUID] = (),
    course_ids: Iterable[uuid.UUID] = (),
) -> dict[uuid.UUID, dict[str, Any]]:
    """计算一组题目集/课程下全部套卷对当前用户的保护状态（供套卷卡片展示，不依赖题目交集）。"""
    ps_ids = {pid for pid in problem_set_ids if pid is not None}
    c_ids = {cid for cid in course_ids if cid is not None}
    papers = await _load_paper_infos(db, problem_set_ids=ps_ids, course_ids=c_ids)
    if not papers:
        return {}
    if not (is_guest or user_id is None):
        from models.problem_set import UserPaperPreference

        assert user_id is not None
        prefs = (
            await db.execute(
                select(UserPaperPreference).where(
                    UserPaperPreference.user_id == user_id,
                    UserPaperPreference.target_id.in_(list(papers.keys())),
                )
            )
        ).scalars().all()
        pref_by_target = {p.target_id: p for p in prefs if p.target_id in papers}
        completed = await _load_completed_at(
            db,
            user_id=user_id,
            section_ids=[pid for pid, i in papers.items() if i.target_type == SHIELD_TARGET_SECTION],
            course_paper_ids={pid for pid, i in papers.items() if i.target_type == SHIELD_TARGET_COURSE_PAPER},
            course_ids=c_ids,
        )
        for paper_id, info in papers.items():
            pref = pref_by_target.get(paper_id)
            info.user_override = pref.shield_override if pref is not None else None
            info.completed_at = completed.get(paper_id)
            info.effective_shield, info.reason = resolve_effective_paper_shield(
                default_shield=info.default_shield,
                user_override=info.user_override,
                override_updated_at=(pref.updated_at or pref.created_at) if pref is not None else None,
                latest_completed_at=info.completed_at,
            )
    return {pid: info.to_state() for pid, info in papers.items()}


async def set_paper_shield_preference(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    shield_override: str | None,
) -> None:
    """写入或清除个人覆盖（仅 flush，由调用方提交）。"""
    from datetime import timezone

    from models.problem_set import UserPaperPreference

    row = (
        await db.execute(
            select(UserPaperPreference).where(
                UserPaperPreference.user_id == user_id,
                UserPaperPreference.target_type == target_type,
                UserPaperPreference.target_id == target_id,
            )
        )
    ).scalar_one_or_none()
    if shield_override is None:
        if row is not None:
            await db.delete(row)
            await db.flush()
        return
    now = datetime.now(timezone.utc)
    if row is None:
        db.add(
            UserPaperPreference(
                user_id=user_id,
                target_type=target_type,
                target_id=target_id,
                shield_override=shield_override,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        row.shield_override = shield_override
        row.updated_at = now
    await db.flush()


async def delete_paper_preferences(
    db: AsyncSession,
    *,
    target_type: str,
    target_ids: Collection[uuid.UUID],
) -> None:
    """删除套卷/试卷时清理全部用户的孤儿偏好。"""
    from sqlalchemy import delete

    from models.problem_set import UserPaperPreference

    ids = [tid for tid in target_ids if tid is not None]
    if not ids:
        return
    await db.execute(
        delete(UserPaperPreference).where(
            UserPaperPreference.target_type == target_type,
            UserPaperPreference.target_id.in_(ids),
        )
    )
