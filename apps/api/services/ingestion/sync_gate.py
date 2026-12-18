"""Failure gate for Markdown content-tree syncs (M1a).

Why this exists
---------------
The upstream ingest path deletes every old node of a source and rebuilds the
tree. Problems, flashcards, knowledge nodes and learning progress are reattached
by "same unique title" afterwards. When a heading is renamed, moved or removed,
that reattachment silently loses the binding — and nobody notices until a review
queue is empty.

This module decides, **before anything is written**, whether the incoming tree
is safe to apply:

- an old node that no longer matches anything *and still has references* ->
  block the whole sync (the caller turns this into HTTP 409 unless forced)
- a match below ``AUTO_APPLY_CONFIDENCE`` on a node that still has references ->
  block as well

It is deliberately read-only: loading nodes, counting references, returning a
verdict. The caller (``dispatch.replace_markdown_content_nodes``) owns every
write, so a blocked sync leaves the database untouched.

See docs/design/CONCEPT-SCHEDULING-DESIGN.md §8.2.
"""

from __future__ import annotations

from datetime import datetime, timezone
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.ingestion.identity_match import (
    AUTO_APPLY_CONFIDENCE,
    MatchNode,
    MatchOutcome,
    content_fingerprint,
    match_nodes,
    normalise_title,
    normalised_content_length,
)

# Reference kinds that make a node "in use". Order is the order they are
# reported in, so a JSON report reads the same way every time.
REFERENCE_KINDS = ("problems", "knowledge", "progress", "cards")
CROSS_SOURCE_MIN_BODY_CHARS = 40


@dataclass(frozen=True)
class NodeReferences:
    """How many things still point at one content node."""

    problems: int = 0
    knowledge: int = 0
    progress: int = 0
    cards: int = 0

    @property
    def total(self) -> int:
        return self.problems + self.knowledge + self.progress + self.cards

    def as_dict(self) -> dict[str, int]:
        return {kind: getattr(self, kind) for kind in REFERENCE_KINDS}


@dataclass
class GateVerdict:
    """Outcome of evaluating one sync. ``blocked`` means "do not apply"."""

    outcome: MatchOutcome
    references: dict[str, NodeReferences] = field(default_factory=dict)
    blockers: list[dict] = field(default_factory=list)
    old_titles: dict[str, str] = field(default_factory=dict)
    source_file: str = ""
    cross_source_moves: list[dict] = field(default_factory=list)
    old_rows_by_id: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    @property
    def min_confidence(self) -> float | None:
        return min(self.outcome.confidence.values()) if self.outcome.confidence else None

    def retire_candidates(self) -> list[str]:
        """Old nodes that will disappear and carry no references."""
        return [
            key
            for key in self.outcome.unmatched_old
            if not (self.references.get(key) and self.references[key].total)
        ]

    def report(self) -> dict:
        return {
            "source_file": self.source_file,
            "old_count": len(self.old_titles),
            "new_count": self.outcome.matched_count + len(self.outcome.unmatched_new),
            "matched_count": self.outcome.matched_count,
            "unmatched_old": self.outcome.unmatched_old,
            "unmatched_new": self.outcome.unmatched_new,
            "min_confidence": self.min_confidence,
            "needs_review": self.outcome.needs_review(AUTO_APPLY_CONFIDENCE),
            "blocked": self.blocked,
            "blockers": self.blockers,
            "cross_source_moves": self.cross_source_moves,
            "mapping": [
                {
                    "old": old_key,
                    "new": new_key,
                    "confidence": round(self.outcome.confidence.get(old_key, 0.0), 4),
                    "strategy": self.outcome.strategy.get(old_key),
                    "title": self.old_titles.get(old_key),
                }
                for old_key, new_key in self.outcome.mapping.items()
            ],
            "retire_candidates": self.retire_candidates(),
        }


def match_node_from_row(row) -> MatchNode:
    """Build a matcher input from a ``CourseContentTree`` row (or ORM object)."""
    parent_id = getattr(row, "parent_id", None)
    return MatchNode(
        key=str(row.id),
        title=row.title or "",
        content=row.content,
        level=row.level or 0,
        order=row.order_index or 0,
        parent_key=str(parent_id) if parent_id else None,
    )


def match_nodes_from_rows(rows) -> list[MatchNode]:
    return [match_node_from_row(row) for row in rows]


async def load_old_rows(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
) -> list:
    """Load active (non-retired) nodes currently stored for one source path."""
    from models.content import CourseContentTree

    result = await db.execute(
        select(CourseContentTree).where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.source_file == source_file,
            CourseContentTree.retired_at.is_(None),
        )
    )
    return list(result.scalars().all())


async def load_other_source_rows(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    exclude_source_file: str,
) -> list:
    """Load active (non-retired) nodes from other source files in the same course."""
    from models.content import CourseContentTree

    result = await db.execute(
        select(CourseContentTree).where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
            or_(
                CourseContentTree.source_file.is_(None),
                CourseContentTree.source_file != exclude_source_file,
            ),
        )
    )
    return list(result.scalars().all())


async def inventory_references(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    node_ids: list[str],
) -> dict[str, NodeReferences]:
    """Count everything that still points at the given content nodes.

    Read-only. Four kinds, matching §8.2: active problems, knowledge nodes,
    learning progress that actually carries evidence, and flashcards whose JSON
    still resolves to the node.
    """
    counts: dict[str, dict[str, int]] = {
        key: {kind: 0 for kind in REFERENCE_KINDS} for key in node_ids
    }
    if not node_ids:
        return {}

    from models.knowledge_graph import ConceptAnchor, KnowledgeNode
    from models.practice import PracticeProblem
    from models.progress import LearningProgress

    ids = [uuid.UUID(key) for key in node_ids]

    problem_rows = (
        await db.execute(
            select(PracticeProblem.content_node_id, func.count())
            .where(
                PracticeProblem.content_node_id.in_(ids),
                PracticeProblem.is_archived.is_(False),
            )
            .group_by(PracticeProblem.content_node_id)
        )
    ).all()
    for node_id, count in problem_rows:
        bucket = counts.get(str(node_id))
        if bucket is not None:
            bucket["problems"] += int(count)

    # 联合统计 KnowledgeNode 主绑定与 ConceptAnchor 多锚点绑定（按 (content_node_id, knowledge_node_id) 去重）
    seen_knowledge_pairs: set[tuple[str, str]] = set()
    knowledge_rows = (
        await db.execute(
            select(KnowledgeNode.content_node_id, KnowledgeNode.id).where(
                KnowledgeNode.content_node_id.in_(ids)
            )
        )
    ).all()
    for node_id, kn_id in knowledge_rows:
        if node_id is not None:
            seen_knowledge_pairs.add((str(node_id), str(kn_id)))

    anchor_rows = (
        await db.execute(
            select(ConceptAnchor.content_node_id, ConceptAnchor.knowledge_node_id).where(
                ConceptAnchor.content_node_id.in_(ids)
            )
        )
    ).all()
    for node_id, kn_id in anchor_rows:
        if node_id is not None:
            seen_knowledge_pairs.add((str(node_id), str(kn_id)))

    for node_id_str, _kn_id_str in seen_knowledge_pairs:
        bucket = counts.get(node_id_str)
        if bucket is not None:
            bucket["knowledge"] += 1

    # A progress row with no evidence is bookkeeping, not a binding worth
    # blocking a sync for: only rows that actually recorded study/quiz/FSRS work
    # count as references.
    progress_rows = (
        await db.execute(
            select(LearningProgress.content_node_id, func.count())
            .where(
                LearningProgress.content_node_id.in_(ids),
                or_(
                    LearningProgress.fsrs_reps > 0,
                    LearningProgress.quiz_attempts > 0,
                    LearningProgress.review_count > 0,
                ),
            )
            .group_by(LearningProgress.content_node_id)
        )
    ).all()
    for node_id, count in progress_rows:
        bucket = counts.get(str(node_id))
        if bucket is not None:
            bucket["progress"] += int(count)

    await _add_card_references(db, course_id=course_id, counts=counts)

    return {
        key: NodeReferences(**bucket)
        for key, bucket in counts.items()
        if any(bucket.values())
    }


async def _add_card_references(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    counts: dict[str, dict[str, int]],
) -> None:
    """Count cards whose JSON resolves to one of the nodes. Read-only."""
    from services.spaced_repetition.flashcard_store import (
        iter_active_cards,
        list_course_active_flashcard_batches,
        resolve_card_node_id,
    )

    batches = await list_course_active_flashcard_batches(db, course_id=course_id)
    for batch in batches:
        for _index, card in iter_active_cards(batch):
            resolved = resolve_card_node_id(card, batch)
            if not resolved:
                continue
            bucket = counts.get(resolved)
            if bucket is not None:
                bucket["cards"] += 1


def evaluate(
    outcome: MatchOutcome,
    *,
    references: dict[str, NodeReferences] | None = None,
    old_titles: dict[str, str] | None = None,
    source_file: str = "",
    threshold: float = AUTO_APPLY_CONFIDENCE,
) -> GateVerdict:
    """Turn a match outcome into a verdict. Pure function, no I/O."""
    references = references or {}
    old_titles = old_titles or {}
    verdict = GateVerdict(
        outcome=outcome,
        references=references,
        old_titles=old_titles,
        source_file=source_file,
    )

    for old_key in outcome.unmatched_old:
        refs = references.get(old_key)
        if not refs or not refs.total:
            continue
        verdict.blockers.append(
            {
                "reason": "unmatched-with-references",
                "old_node_id": old_key,
                "title": old_titles.get(old_key),
                "references": refs.as_dict(),
            }
        )

    for old_key, confidence in outcome.confidence.items():
        if confidence >= threshold:
            continue
        refs = references.get(old_key)
        if not refs or not refs.total:
            continue
        verdict.blockers.append(
            {
                "reason": "low-confidence-with-references",
                "old_node_id": old_key,
                "title": old_titles.get(old_key),
                "confidence": round(confidence, 4),
                "strategy": outcome.strategy.get(old_key),
                "references": refs.as_dict(),
            }
        )

    return verdict


def _apply_cross_source_matching(
    *,
    outcome: MatchOutcome,
    new_nodes: list,
    other_rows: list,
    target_source_file: str,
) -> tuple[list[dict], list, list[dict]]:
    """阶段 B：基于强内容指纹执行安全跨源匹配，防同名节误抢与父子跨源分裂。

    返回 ``(cross_source_moves, extra_old_rows, split_blockers)``：
    - 绝不复用纯标题匹配，仅当规范化内容指纹精确一致且满足最小正文长度（或短正文且标题唯一一致）时匹配；
    - 整文件改名（旧源根节点迁走或 >=50% 节点迁走）时，把该旧源其余活跃节点并入 ``unmatched_old``；
    - 局部小节跨源迁移但旧源下仍有留守活跃子节点时，生成 ``cross-source-split-children`` 阻断器。
    """
    if not outcome.unmatched_new or not other_rows:
        return [], [], []

    new_by_key = {str(node.id): node for node in new_nodes}
    by_fp: dict[str, list] = {}
    for row in other_rows:
        fp = getattr(row, "content_sha", None) or content_fingerprint(getattr(row, "content", None))
        if fp:
            by_fp.setdefault(fp, []).append(row)

    claimed_old: set[str] = set(outcome.mapping.keys())
    cross_source_moves: list[dict] = []
    matched_other_rows: dict[str, Any] = {}
    remaining_unmatched_new: list[str] = []

    for new_key in outcome.unmatched_new:
        new_node = new_by_key.get(new_key)
        if new_node is None:
            remaining_unmatched_new.append(new_key)
            continue
        fp = content_fingerprint(getattr(new_node, "content", None))
        if not fp:
            remaining_unmatched_new.append(new_key)
            continue

        candidates = [row for row in by_fp.get(fp, []) if str(row.id) not in claimed_old]
        if not candidates:
            remaining_unmatched_new.append(new_key)
            continue

        norm_new_title = normalise_title(getattr(new_node, "title", ""))
        body_len = normalised_content_length(getattr(new_node, "content", None))
        same_title_candidates = [
            row for row in candidates if normalise_title(getattr(row, "title", "")) == norm_new_title
        ]

        chosen = None
        same_title = False
        if body_len < CROSS_SOURCE_MIN_BODY_CHARS:
            # 短正文必须同时满足标题一致且唯一候选，防止空洞小节跨文件误抢
            if len(same_title_candidates) == 1 and len(candidates) == 1:
                chosen = same_title_candidates[0]
                same_title = True
        else:
            if len(candidates) == 1:
                chosen = candidates[0]
                same_title = bool(same_title_candidates)
            elif len(same_title_candidates) == 1:
                chosen = same_title_candidates[0]
                same_title = True

        if chosen is None:
            remaining_unmatched_new.append(new_key)
            continue

        old_key = str(chosen.id)
        claimed_old.add(old_key)
        matched_other_rows[old_key] = chosen
        outcome.mapping[old_key] = new_key
        outcome.confidence[old_key] = 0.95 if same_title else 0.92
        outcome.strategy[old_key] = "cross-source-content"
        cross_source_moves.append(
            {
                "old_node_id": old_key,
                "new_node_key": new_key,
                "old_source_file": getattr(chosen, "source_file", None) or "",
                "new_source_file": target_source_file,
                "title": getattr(chosen, "title", "") or "",
            }
        )

    outcome.unmatched_new = remaining_unmatched_new
    if not cross_source_moves:
        return [], [], []

    # 按旧源聚合，处理整文件改名与局部迁移父子分裂
    rows_by_source: dict[str, list] = {}
    for row in other_rows:
        src = getattr(row, "source_file", None) or ""
        rows_by_source.setdefault(src, []).append(row)

    moved_by_source: dict[str, set[str]] = {}
    for move in cross_source_moves:
        moved_by_source.setdefault(move["old_source_file"], set()).add(move["old_node_id"])

    extra_old_rows: list = list(matched_other_rows.values())
    extra_seen: set[str] = set(matched_other_rows.keys())
    split_blockers: list[dict] = []

    for old_src, moved_ids in moved_by_source.items():
        src_rows = rows_by_source.get(old_src, [])
        if not src_rows:
            continue
        remaining_rows = [row for row in src_rows if str(row.id) not in moved_ids]
        if not remaining_rows:
            continue

        root_moved = any(
            getattr(row, "parent_id", None) is None and str(row.id) in moved_ids for row in src_rows
        )
        whole_file_rename = root_moved or (len(moved_ids) * 2 >= len(src_rows))
        if whole_file_rename:
            for rem in remaining_rows:
                rem_key = str(rem.id)
                if rem_key not in extra_seen:
                    extra_seen.add(rem_key)
                    extra_old_rows.append(rem)
                if rem_key not in outcome.unmatched_old:
                    outcome.unmatched_old.append(rem_key)
            continue

        # 局部跨源迁移：检查是否把父节点迁走而把活跃子节点留在旧源
        children_by_parent: dict[str, list] = {}
        for rem in remaining_rows:
            pid = getattr(rem, "parent_id", None)
            if pid is not None:
                children_by_parent.setdefault(str(pid), []).append(rem)
        for moved_id in sorted(moved_ids):
            orphan_children = children_by_parent.get(moved_id, [])
            if orphan_children:
                moved_row = matched_other_rows.get(moved_id)
                split_blockers.append(
                    {
                        "reason": "cross-source-split-children",
                        "old_node_id": moved_id,
                        "old_source_file": old_src,
                        "title": getattr(moved_row, "title", None) if moved_row is not None else None,
                        "remaining_children": [str(child.id) for child in orphan_children],
                    }
                )

    return cross_source_moves, extra_old_rows, split_blockers


async def evaluate_markdown_sync(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
    new_nodes: list,
    threshold: float = AUTO_APPLY_CONFIDENCE,
) -> GateVerdict:
    """Full read-only evaluation of one incoming Markdown tree."""
    old_rows = await load_old_rows(db, course_id=course_id, source_file=source_file)
    old_match_nodes = match_nodes_from_rows(old_rows)
    new_match_nodes = match_nodes_from_rows(new_nodes)
    outcome = match_nodes(old_match_nodes, new_match_nodes)

    cross_source_moves: list[dict] = []
    split_blockers: list[dict] = []
    all_old_rows = list(old_rows)
    if outcome.unmatched_new:
        other_rows = await load_other_source_rows(
            db,
            course_id=course_id,
            exclude_source_file=source_file,
        )
        cross_source_moves, extra_old_rows, split_blockers = _apply_cross_source_matching(
            outcome=outcome,
            new_nodes=new_nodes,
            other_rows=other_rows,
            target_source_file=source_file,
        )
        all_old_rows.extend(extra_old_rows)

    old_rows_by_id = {str(row.id): row for row in all_old_rows}
    old_titles = {key: row.title for key, row in old_rows_by_id.items()}
    references = await inventory_references(
        db,
        course_id=course_id,
        node_ids=list(old_titles),
    )
    verdict = evaluate(
        outcome,
        references=references,
        old_titles=old_titles,
        source_file=source_file,
        threshold=threshold,
    )
    verdict.cross_source_moves = cross_source_moves
    verdict.old_rows_by_id = old_rows_by_id
    if split_blockers:
        verdict.blockers.extend(split_blockers)
    return verdict


INTERNAL_REPORT_KEYS = frozenset({"_pending_payload"})


def strip_internal_report_fields(report: dict | None) -> dict:
    """剔除 report_json 中的内部暂存字段（如 _pending_payload），供对外接口返回。"""
    if not isinstance(report, dict):
        return {}
    return {k: v for k, v in report.items() if k not in INTERNAL_REPORT_KEYS}


async def supersede_pending_blocked_runs(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
    exclude_run_id: uuid.UUID | None = None,
) -> int:
    """通过 ORM 将同 (course_id, source_file) 下既有 blocked 待审置为 superseded 并清理暂存载荷。"""
    from sqlalchemy.orm.attributes import flag_modified
    from models.content import ContentSyncRun

    stmt = select(ContentSyncRun).where(
        ContentSyncRun.course_id == course_id,
        ContentSyncRun.source_file == source_file,
        ContentSyncRun.status == "blocked",
    )
    if exclude_run_id is not None:
        stmt = stmt.where(ContentSyncRun.id != exclude_run_id)
    rows = list((await db.execute(stmt)).scalars().all())
    if not rows:
        return 0

    now_iso = datetime.now(timezone.utc).isoformat()
    for old_run in rows:
        old_run.status = "superseded"
        old_run.needs_review = False
        old_run.finished_at = datetime.now(timezone.utc)
        cleaned_report = strip_internal_report_fields(old_run.report_json)
        cleaned_report["resolved_at"] = now_iso
        old_run.report_json = cleaned_report
        flag_modified(old_run, "report_json")
    await db.flush()
    return len(rows)


async def record_sync_run(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
    status: str,
    force: bool,
    verdict: GateVerdict,
    pending_payload: dict | None = None,
    supersede_previous_blocked: bool = False,
    exclude_run_id: uuid.UUID | None = None,
) -> Any:
    """持久化一次同步审计记录（dry_run / blocked / applied）。"""
    from models.content import ContentSyncRun

    if supersede_previous_blocked:
        await supersede_pending_blocked_runs(
            db,
            course_id=course_id,
            source_file=source_file,
            exclude_run_id=exclude_run_id,
        )

    report = verdict.report()
    if pending_payload is not None:
        report = {**report, "_pending_payload": pending_payload}

    run = ContentSyncRun(
        id=uuid.uuid4(),
        course_id=course_id,
        source_file=source_file,
        status=status,
        force=force,
        needs_review=bool(report["needs_review"]),
        old_count=int(report["old_count"]),
        new_count=int(report["new_count"]),
        matched_count=int(report["matched_count"]),
        min_confidence=report["min_confidence"],
        report_json=report,
        finished_at=datetime.now(timezone.utc),
    )
    db.add(run)
    await db.flush()
    return run
