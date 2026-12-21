"""v0.17.0 课程级试卷模板服务（持久化于 GeneratedAsset, asset_type='exam_template'）。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import NotFoundError, ValidationError
from models.generated_asset import GeneratedAsset
from schemas.exam_paper import ExamTemplateSectionSpec
from services.practice.question_types import normalize_question_type

ASSET_TYPE_EXAM_TEMPLATE = "exam_template"


def _normalize_sections(sections: list[ExamTemplateSectionSpec]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, sec in enumerate(sections, start=1):
        sec_id = (sec.id or "").strip() or f"sec-{idx}-{uuid.uuid4().hex[:6]}"
        out.append(
            {
                "id": sec_id,
                "title": sec.title.strip(),
                "question_type": normalize_question_type(sec.question_type),
                "count": int(sec.count),
                "points_per_question": round(float(sec.points_per_question), 2),
                "source_priorities": list(sec.source_priorities) if sec.source_priorities else None,
                "source_labels": [s.strip() for s in sec.source_labels if s.strip()] if sec.source_labels else None,
                "difficulty_layers": list(sec.difficulty_layers) if sec.difficulty_layers else None,
                "concept_mode": sec.concept_mode,
                "concept_ids": [str(cid) for cid in sec.concept_ids],
                "concept_quotas": [
                    {"concept_id": str(q.concept_id), "count": int(q.count)}
                    for q in sec.concept_quotas
                ],
            }
        )
    return out


def serialize_exam_template(asset: GeneratedAsset) -> dict[str, Any]:
    """将 GeneratedAsset(exam_template) 序列化为 ExamTemplateResponse 字典。"""
    content = asset.content if isinstance(asset.content, dict) else {}
    raw_sections = content.get("sections") if isinstance(content.get("sections"), list) else []
    normalized_sections: list[dict[str, Any]] = []
    for s in raw_sections:
        if isinstance(s, dict):
            item = dict(s)
            if item.get("question_type"):
                item["question_type"] = normalize_question_type(str(item["question_type"]))
            normalized_sections.append(item)
    total_q = sum(int(s.get("count", 0) or 0) for s in normalized_sections)
    total_pts = round(
        sum(
            int(s.get("count", 0) or 0) * float(s.get("points_per_question", 0.0) or 0.0)
            for s in normalized_sections
        ),
        2,
    )
    return {
        "id": asset.id,
        "course_id": asset.course_id,
        "title": asset.title,
        "description": content.get("description"),
        "duration_minutes": content.get("duration_minutes"),
        "total_questions": total_q,
        "total_points": total_pts,
        "sections": normalized_sections,
        "created_at": as_utc(asset.created_at),
        "updated_at": as_utc(asset.updated_at),
    }


async def get_exam_template_asset_or_404(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    template_id: uuid.UUID,
) -> GeneratedAsset:
    asset = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == template_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_TEMPLATE,
                GeneratedAsset.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if asset is None:
        raise NotFoundError("Exam template not found")
    return asset


async def list_exam_templates(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.course_id == course_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_TEMPLATE,
                GeneratedAsset.is_archived.is_(False),
            )
            .order_by(GeneratedAsset.updated_at.desc(), GeneratedAsset.created_at.desc())
        )
    ).scalars().all()
    return [serialize_exam_template(row) for row in rows]


async def create_exam_template(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    title: str,
    description: str | None,
    duration_minutes: int | None,
    sections: list[ExamTemplateSectionSpec],
) -> dict[str, Any]:
    cleaned_title = title.strip()
    if not cleaned_title:
        raise ValidationError("Template title cannot be empty.")
    norm_sections = _normalize_sections(sections)
    asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        asset_type=ASSET_TYPE_EXAM_TEMPLATE,
        title=cleaned_title,
        content={
            "description": (description or "").strip() or None,
            "duration_minutes": duration_minutes,
            "sections": norm_sections,
        },
        metadata_={
            "section_count": len(norm_sections),
        },
        batch_id=uuid.uuid4(),
        version=1,
        is_archived=False,
    )
    db.add(asset)
    await db.flush()
    await db.refresh(asset)
    return serialize_exam_template(asset)


async def update_exam_template(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    template_id: uuid.UUID,
    fields_set: set[str],
    title: str | None = None,
    description: str | None = None,
    duration_minutes: int | None = None,
    sections: list[ExamTemplateSectionSpec] | None = None,
) -> dict[str, Any]:
    asset = await get_exam_template_asset_or_404(db, user_id=user_id, template_id=template_id)
    new_content = dict(asset.content) if isinstance(asset.content, dict) else {}

    if "title" in fields_set:
        cleaned = (title or "").strip()
        if not cleaned:
            raise ValidationError("Template title cannot be empty.")
        asset.title = cleaned

    if "description" in fields_set:
        new_content["description"] = (description or "").strip() or None

    if "duration_minutes" in fields_set:
        new_content["duration_minutes"] = duration_minutes

    if "sections" in fields_set and sections is not None:
        norm_sections = _normalize_sections(sections)
        new_content["sections"] = norm_sections
        new_meta = dict(asset.metadata_) if isinstance(asset.metadata_, dict) else {}
        new_meta["section_count"] = len(norm_sections)
        asset.metadata_ = new_meta

    asset.content = new_content
    asset.version = (asset.version or 1) + 1
    await db.flush()
    await db.refresh(asset)
    return serialize_exam_template(asset)


async def delete_exam_template(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    template_id: uuid.UUID,
) -> dict[str, Any]:
    asset = await get_exam_template_asset_or_404(db, user_id=user_id, template_id=template_id)
    asset.is_archived = True
    await db.flush()
    return {"id": asset.id, "archived": True}
