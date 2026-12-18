"""D7 高风险同步待审服务：列表摘要、三组结构化差异详情、应用准备与放弃（不私自 commit）。"""

from __future__ import annotations

from datetime import datetime, timezone
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from libs.exceptions import ConflictError, NotFoundError, ValidationError
from models.content import ContentSyncRun, CourseContentTree
from models.knowledge_graph import ConceptAnchor, KnowledgeNode
from models.practice import PracticeProblem
from services.ingestion.sync_gate import strip_internal_report_fields


def _parse_uuid(raw: Any) -> uuid.UUID | None:
    if raw is None:
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    try:
        return uuid.UUID(text)
    except (ValueError, TypeError):
        return None


def _extract_pending_payload(report_json: dict | None) -> dict | None:
    if not isinstance(report_json, dict):
        return None
    payload = report_json.get("_pending_payload")
    if isinstance(payload, dict) and isinstance(payload.get("normalized_content"), str):
        return payload
    return None


def _summarize_blockers(report: dict) -> tuple[int, int, int, int]:
    """防御性汇总 blocker 数量与按 old_node_id 去重后的受影响题目/知识点/闪卡数。"""
    raw_blockers = report.get("blockers")
    if not isinstance(raw_blockers, list):
        return 0, 0, 0, 0

    refs_by_node: dict[str, dict[str, int]] = {}
    blocker_count = 0
    for item in raw_blockers:
        if not isinstance(item, dict):
            continue
        blocker_count += 1
        oid = str(item.get("old_node_id") or "").strip()
        refs = item.get("references")
        if not oid or not isinstance(refs, dict):
            continue
        prev = refs_by_node.get(oid)
        cur = {
            "problems": int(refs.get("problems") or 0),
            "knowledge": int(refs.get("knowledge") or 0),
            "cards": int(refs.get("cards") or 0),
        }
        if prev is None:
            refs_by_node[oid] = cur
        else:
            prev["problems"] = max(prev["problems"], cur["problems"])
            prev["knowledge"] = max(prev["knowledge"], cur["knowledge"])
            prev["cards"] = max(prev["cards"], cur["cards"])

    affected_problems = sum(r["problems"] for r in refs_by_node.values())
    affected_concepts = sum(r["knowledge"] for r in refs_by_node.values())
    affected_cards = sum(r["cards"] for r in refs_by_node.values())
    return blocker_count, affected_problems, affected_concepts, affected_cards


def _serialize_summary(run: ContentSyncRun) -> dict[str, Any]:
    raw_report = run.report_json if isinstance(run.report_json, dict) else {}
    clean_report = strip_internal_report_fields(raw_report)
    blocker_count, affected_problems, affected_concepts, affected_cards = _summarize_blockers(clean_report)
    return {
        "id": str(run.id),
        "course_id": str(run.course_id),
        "source_file": run.source_file,
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "old_count": int(run.old_count or 0),
        "new_count": int(run.new_count or 0),
        "matched_count": int(run.matched_count or 0),
        "min_confidence": run.min_confidence,
        "blocker_count": blocker_count,
        "affected_problems": affected_problems,
        "affected_concepts": affected_concepts,
        "affected_cards": affected_cards,
        "has_pending_payload": _extract_pending_payload(raw_report) is not None,
    }


async def _get_course_sync_run_or_404(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    run_id: uuid.UUID,
) -> ContentSyncRun:
    run = (
        await db.execute(
            select(ContentSyncRun).where(
                ContentSyncRun.id == run_id,
                ContentSyncRun.course_id == course_id,
            )
        )
    ).scalar_one_or_none()
    if run is None:
        raise NotFoundError("SyncRun", run_id)
    return run


async def list_pending_sync_runs(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
) -> dict[str, Any]:
    """列出指定课程当前所有待审（status='blocked'）同步记录。"""
    rows = list(
        (
            await db.execute(
                select(ContentSyncRun)
                .where(
                    ContentSyncRun.course_id == course_id,
                    ContentSyncRun.status == "blocked",
                )
                .order_by(ContentSyncRun.started_at.desc())
            )
        ).scalars().all()
    )
    items = [_serialize_summary(r) for r in rows]
    return {
        "course_id": str(course_id),
        "items": items,
        "total": len(items),
    }


async def get_sync_run_detail(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    run_id: uuid.UUID,
) -> dict[str, Any]:
    """返回单条待审同步的 D7 三组结构化影响详情（章节改动 / 题目影响 / 知识点）。"""
    run = await _get_course_sync_run_or_404(db, course_id=course_id, run_id=run_id)
    summary = _serialize_summary(run)
    raw_report = run.report_json if isinstance(run.report_json, dict) else {}
    clean_report = strip_internal_report_fields(raw_report)

    raw_blockers = clean_report.get("blockers")
    blockers = [b for b in raw_blockers if isinstance(b, dict)] if isinstance(raw_blockers, list) else []

    # 1. 章节改动组（支持 unmatched-with-references / low-confidence-with-references / cross-source-split-children）
    sections: list[dict[str, Any]] = []
    affected_node_uuids: list[uuid.UUID] = []
    seen_node_uuids: set[uuid.UUID] = set()
    node_title_by_id: dict[uuid.UUID, str] = {}
    node_reason_by_id: dict[uuid.UUID, str] = {}

    for b in blockers:
        oid_str = str(b.get("old_node_id") or "").strip()
        title = str(b.get("title") or "").strip() or oid_str
        reason = str(b.get("reason") or "unknown")
        refs = b.get("references") if isinstance(b.get("references"), dict) else {}
        confidence = b.get("confidence")
        conf_val = float(confidence) if isinstance(confidence, (int, float)) else None
        raw_children = b.get("remaining_children")
        remaining_children = (
            [str(ch) for ch in raw_children if str(ch or "").strip()]
            if isinstance(raw_children, list)
            else []
        )
        sections.append(
            {
                "old_node_id": oid_str,
                "title": title,
                "reason": reason,
                "confidence": conf_val,
                "problems": int(refs.get("problems") or 0),
                "knowledge": int(refs.get("knowledge") or 0),
                "progress": int(refs.get("progress") or 0),
                "cards": int(refs.get("cards") or 0),
                "old_source_file": (
                    str(b.get("old_source_file")) if b.get("old_source_file") else None
                ),
                "remaining_children": remaining_children,
            }
        )
        parsed = _parse_uuid(oid_str)
        if parsed is not None:
            node_title_by_id.setdefault(parsed, title)
            node_reason_by_id.setdefault(parsed, reason)
            if parsed not in seen_node_uuids:
                seen_node_uuids.add(parsed)
                affected_node_uuids.append(parsed)

    # 2. 题目影响组（显式限定 course_id 且未归档）
    problems: list[dict[str, Any]] = []
    if affected_node_uuids:
        prob_rows = (
            await db.execute(
                select(PracticeProblem)
                .where(
                    PracticeProblem.course_id == course_id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.content_node_id.in_(affected_node_uuids),
                )
                .order_by(PracticeProblem.created_at.asc())
            )
        ).scalars().all()
        for prob in prob_rows:
            reason = node_reason_by_id.get(prob.content_node_id, "")
            action = "relink" if reason == "low-confidence-with-references" else "unassign_reconcile"
            problems.append(
                {
                    "id": str(prob.id),
                    "question": (prob.question or "").strip()[:140],
                    "question_type": prob.question_type or "mc",
                    "chapter_title": node_title_by_id.get(prob.content_node_id),
                    "action": action,
                }
            )

    # 3. 知识点影响组（联合查询主绑定 KnowledgeNode.content_node_id 与 ConceptAnchor 并按 knowledge_node_id 去重）
    concepts: list[dict[str, Any]] = []
    if affected_node_uuids:
        seen_concept_ids: set[uuid.UUID] = set()

        anchor_rows = (
            await db.execute(
                select(KnowledgeNode, ConceptAnchor, CourseContentTree.title)
                .join(ConceptAnchor, ConceptAnchor.knowledge_node_id == KnowledgeNode.id)
                .outerjoin(CourseContentTree, ConceptAnchor.content_node_id == CourseContentTree.id)
                .where(
                    KnowledgeNode.course_id == course_id,
                    ConceptAnchor.content_node_id.in_(affected_node_uuids),
                )
                .order_by(KnowledgeNode.name.asc())
            )
        ).all()
        for kn, anc, ch_title in anchor_rows:
            if kn.id in seen_concept_ids:
                continue
            seen_concept_ids.add(kn.id)
            concepts.append(
                {
                    "id": str(kn.id),
                    "name": kn.name,
                    "chapter_title": ch_title or node_title_by_id.get(anc.content_node_id),
                    "source_anchor": anc.source_anchor[:160] if anc.source_anchor else None,
                }
            )

        direct_kn_rows = (
            await db.execute(
                select(KnowledgeNode)
                .where(
                    KnowledgeNode.course_id == course_id,
                    KnowledgeNode.content_node_id.in_(affected_node_uuids),
                )
                .order_by(KnowledgeNode.name.asc())
            )
        ).scalars().all()
        for kn in direct_kn_rows:
            if kn.id in seen_concept_ids:
                continue
            seen_concept_ids.add(kn.id)
            concepts.append(
                {
                    "id": str(kn.id),
                    "name": kn.name,
                    "chapter_title": node_title_by_id.get(kn.content_node_id),
                    "source_anchor": None,
                }
            )

    return {
        **summary,
        "sections": sections,
        "problems": problems,
        "concepts": concepts,
    }


async def prepare_apply_sync_run(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    run_id: uuid.UUID,
) -> tuple[ContentSyncRun, dict[str, Any]]:
    """校验待审记录状态与暂存载荷，返回 (run, payload)。"""
    run = await _get_course_sync_run_or_404(db, course_id=course_id, run_id=run_id)
    if run.status != "blocked":
        raise ConflictError(f"Sync run '{run_id}' is already '{run.status}' and cannot be applied.")
    payload = _extract_pending_payload(run.report_json)
    if payload is None:
        raise ValidationError(
            "This blocked sync record predates payload staging. Please re-push the note from Obsidian once, then approve it here."
        )
    return run, payload


def mark_sync_run_approved(
    run: ContentSyncRun,
    *,
    applied_run_id: str | None,
) -> None:
    """将待审记录标记为 approved 并清除内部载荷（不提交事务）。"""
    now = datetime.now(timezone.utc)
    run.status = "approved"
    run.needs_review = False
    run.finished_at = now
    cleaned = strip_internal_report_fields(run.report_json)
    cleaned["applied_run_id"] = applied_run_id
    cleaned["resolved_at"] = now.isoformat()
    run.report_json = cleaned
    flag_modified(run, "report_json")


async def dismiss_sync_run(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    run_id: uuid.UUID,
) -> dict[str, Any]:
    """放弃一条待审同步并清理内部载荷（不提交事务）。"""
    run = await _get_course_sync_run_or_404(db, course_id=course_id, run_id=run_id)
    if run.status != "blocked":
        raise ConflictError(f"Sync run '{run_id}' is already '{run.status}' and cannot be dismissed.")

    now = datetime.now(timezone.utc)
    run.status = "dismissed"
    run.needs_review = False
    run.finished_at = now
    cleaned = strip_internal_report_fields(run.report_json)
    cleaned["resolved_at"] = now.isoformat()
    run.report_json = cleaned
    flag_modified(run, "report_json")
    await db.flush()
    return {
        "status": "dismissed",
        "run_id": str(run.id),
        "course_id": str(course_id),
        "source_file": run.source_file,
    }
