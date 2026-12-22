"""闪卡统一领域存储与读写层。

收口所有基于 ``GeneratedAsset.content["cards"]`` 的闪卡常量、解析、作用域过滤、
到期时间解析与原地修改逻辑，避免在多个路由和导出器之间重复操作 JSON 结构。
"""

import json
import uuid
from collections.abc import Collection, Iterator, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from libs.datetime_utils import as_utc
from libs.exceptions import NotFoundError, ValidationError
from models.content import CourseContentTree
from models.generated_asset import GeneratedAsset
from services.knowledge.concept_extractor import canonicalize_concept_name

# 兼容历史上演示课程曾写入的单数 "flashcard" 与当前标准的复数 "flashcards"
FLASHCARD_ASSET_TYPES = ("flashcards", "flashcard")


def parse_flashcard_asset(asset: GeneratedAsset) -> tuple[dict, list] | None:
    """安全解析闪卡批次资产。

    若 ``content`` 不是有效 JSON dict 或 ``cards`` 不是 list，返回 ``None``，
    便于调用方精确区分损坏/空结构资产与合法资产。
    """
    content = asset.content
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (ValueError, TypeError):
            return None
    if not isinstance(content, dict):
        return None
    raw_cards = content.get("cards")
    if raw_cards is None:
        return content, []
    if not isinstance(raw_cards, list):
        return None
    return content, raw_cards


def extract_asset_content_and_cards(asset: GeneratedAsset) -> tuple[dict, list]:
    """安全解析 ``GeneratedAsset.content``，始终返回 ``(content_dict, cards_list)``。"""
    content = asset.content
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (ValueError, TypeError):
            return {}, []
    if not isinstance(content, dict):
        return {}, []
    raw_cards = content.get("cards")
    if not isinstance(raw_cards, list):
        return content, []
    return content, raw_cards


def asset_metadata_dict(asset: GeneratedAsset) -> dict:
    """安全读取资产的 ``metadata_`` 字典。"""
    meta = getattr(asset, "metadata_", None)
    return meta if isinstance(meta, dict) else {}


def normalize_node_id_set(
    allowed_node_ids: Collection[uuid.UUID | str] | None,
) -> set[str] | None:
    """统一将节点 ID 集合规范为 ``set[str]``，避免 ``str in set[UUID]`` 失配。"""
    if allowed_node_ids is None:
        return None
    return {str(node_id) for node_id in allowed_node_ids}


def resolve_card_node_id(card: dict, batch: GeneratedAsset) -> str | None:
    """解析单张闪卡的有效章节节点 ID。

    语义约定：
    - 若单卡字典显式包含 ``"content_node_id"`` 键（哪怕值为 ``None`` 或空串），
      一律以单卡为准，绝不回退到 ``batch.metadata_``；
    - 仅当历史老卡片缺失 ``"content_node_id"`` 键时，回退读取批次级 ``metadata_["content_node_id"]``。
    """
    if "content_node_id" in card:
        raw = card["content_node_id"]
        if raw is None:
            return None
        cleaned = str(raw).strip()
        return cleaned or None
    raw_batch = asset_metadata_dict(batch).get("content_node_id")
    if raw_batch is None:
        return None
    cleaned_batch = str(raw_batch).strip()
    return cleaned_batch or None


def card_matches_scope(
    card: dict,
    batch: GeneratedAsset,
    allowed_node_ids: Collection[uuid.UUID | str] | None,
) -> bool:
    """判断单张卡片是否命中指定章节/子树作用域。"""
    normalized = normalize_node_id_set(allowed_node_ids)
    if normalized is None:
        return True
    node_id = resolve_card_node_id(card, batch)
    return node_id is not None and node_id in normalized


def iter_active_cards(
    batch: GeneratedAsset,
    *,
    allowed_node_ids: Collection[uuid.UUID | str] | None = None,
    unassigned_only: bool = False,
) -> Iterator[tuple[int, dict]]:
    """按原始数组下标遍历批次中所有未归档的有效卡片。"""
    normalized = normalize_node_id_set(allowed_node_ids)
    _, raw_cards = extract_asset_content_and_cards(batch)
    for index, card in enumerate(raw_cards):
        if not isinstance(card, dict) or card.get("is_archived") is True:
            continue
        if unassigned_only:
            if resolve_card_node_id(card, batch) is not None:
                continue
        elif normalized is not None:
            node_id = resolve_card_node_id(card, batch)
            if node_id is None or node_id not in normalized:
                continue
        yield index, card


def parse_card_due(card: dict[str, Any]) -> datetime | None:
    """解析卡片 FSRS ``due`` 字段为 UTC aware ``datetime``；不可解析时返回 ``None``。"""
    fsrs = card.get("fsrs")
    if not isinstance(fsrs, dict):
        return None
    raw_due = fsrs.get("due")
    if not isinstance(raw_due, str) or not raw_due:
        return None
    try:
        parsed = datetime.fromisoformat(raw_due.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return as_utc(parsed)


async def list_active_flashcard_batches(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
    batch_id: uuid.UUID | None = None,
) -> list[GeneratedAsset]:
    """查询当前用户未归档的闪卡批次列表。"""
    stmt = select(GeneratedAsset).where(
        GeneratedAsset.user_id == user_id,
        GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
        GeneratedAsset.is_archived.is_(False),
    )
    if course_id is not None:
        stmt = stmt.where(GeneratedAsset.course_id == course_id)
    if batch_id is not None:
        stmt = stmt.where(GeneratedAsset.batch_id == batch_id)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def list_course_active_flashcard_batches(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    user_id: uuid.UUID | None = None,
) -> list[GeneratedAsset]:
    """查询指定课程下所有未归档的闪卡批次（可选按用户过滤，供章节协调与内容同步复用）。"""
    stmt = select(GeneratedAsset).where(
        GeneratedAsset.course_id == course_id,
        GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
        GeneratedAsset.is_archived.is_(False),
    )
    if user_id is not None:
        stmt = stmt.where(GeneratedAsset.user_id == user_id)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_owned_flashcard_batch_or_404(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    user_id: uuid.UUID,
) -> GeneratedAsset:
    """按归属用户读取未归档闪卡批次，不存在抛 404。"""
    result = await db.execute(
        select(GeneratedAsset).where(
            or_(GeneratedAsset.batch_id == batch_id, GeneratedAsset.id == batch_id),
            GeneratedAsset.user_id == user_id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    asset = result.scalar_one_or_none()
    if asset is None:
        raise NotFoundError("Flashcard batch", batch_id)
    return asset


async def get_active_card_or_404(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    card_index: int,
    user_id: uuid.UUID,
) -> tuple[GeneratedAsset, dict, list, dict]:
    """校验并返回指定未归档单卡及其所属批次上下文。"""
    asset = await get_owned_flashcard_batch_or_404(db, batch_id=batch_id, user_id=user_id)
    content, raw_cards = extract_asset_content_and_cards(asset)
    if not (0 <= card_index < len(raw_cards)):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")
    card = raw_cards[card_index]
    if not isinstance(card, dict) or card.get("is_archived") is True:
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")
    return asset, content, raw_cards, card


async def get_readable_active_card_or_404(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    card_index: int,
    user,
) -> tuple[GeneratedAsset, dict, list, dict]:
    """按课程三档可见性解析可读未归档单卡（按 version DESC, updated_at DESC 取最新活跃批次）。"""
    from services.course_access import get_course_for_read_or_404

    result = await db.execute(
        select(GeneratedAsset)
        .where(
            or_(GeneratedAsset.batch_id == batch_id, GeneratedAsset.id == batch_id),
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
        .order_by(GeneratedAsset.version.desc(), GeneratedAsset.updated_at.desc())
        .limit(1)
    )
    asset = result.scalar_one_or_none()
    if asset is None or asset.course_id is None:
        raise NotFoundError("Flashcard batch", batch_id)
    course = await get_course_for_read_or_404(db, asset.course_id, user=user)
    if asset.user_id != course.user_id:
        raise NotFoundError("Flashcard batch", batch_id)

    content, raw_cards = extract_asset_content_and_cards(asset)
    if not (0 <= card_index < len(raw_cards)):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")
    card = raw_cards[card_index]
    if not isinstance(card, dict) or card.get("is_archived") is True:
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")
    return asset, content, raw_cards, card


def _write_cards_copy(asset: GeneratedAsset, content: dict, cards_copy: list) -> None:
    """用不可变拷贝替换资产 cards 并显式标记 JSON 列已修改。"""
    asset.content = {**content, "cards": cards_copy}
    flag_modified(asset, "content")


def write_flashcard_batch_updates(
    asset: GeneratedAsset,
    *,
    content: dict,
    cards_copy: list,
    clear_batch_node_id: bool = False,
    backfill_batch_node_id: bool = True,
) -> None:
    """统一回写闪卡批次内容，并在需要时安全下沉并清除批次级 ``content_node_id``。"""
    next_cards = list(cards_copy)
    if clear_batch_node_id:
        meta = asset_metadata_dict(asset)
        if "content_node_id" in meta:
            raw_batch_nid = meta.get("content_node_id")
            batch_nid = (
                str(raw_batch_nid).strip() or None
                if raw_batch_nid is not None
                else None
            )
            # 下沉前先为同批次未显式带键的卡片补齐单卡归属，避免未变动卡片丢失章节
            if backfill_batch_node_id and batch_nid is not None:
                for idx, item in enumerate(next_cards):
                    if isinstance(item, dict) and "content_node_id" not in item:
                        next_cards[idx] = {**item, "content_node_id": batch_nid}
            new_meta = {k: v for k, v in meta.items() if k != "content_node_id"}
            asset.metadata_ = new_meta
            flag_modified(asset, "metadata_")
    _write_cards_copy(asset, content, next_cards)


def persist_card_fsrs(
    asset: GeneratedAsset,
    content: dict,
    cards: list,
    card_index: int,
    updated_fsrs: dict[str, Any],
) -> None:
    """原地更新单卡 FSRS 调度状态（不提交事务，交由调用方统一 commit）。"""
    cards_copy = list(cards)
    cards_copy[card_index] = {
        **cards_copy[card_index],
        "fsrs": updated_fsrs,
    }
    _write_cards_copy(asset, content, cards_copy)


async def update_card_in_place(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    card_index: int,
    user_id: uuid.UUID,
    fields_set: set[str],
    front: str | None,
    back: str | None,
    difficulty: str | None,
    content_node_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """原地编辑单卡的正反面、难度或归属章节（不提交事务）。"""
    asset, content, raw_cards, existing = await get_active_card_or_404(
        db,
        batch_id=batch_id,
        card_index=card_index,
        user_id=user_id,
    )
    updated = {**existing}

    if "front" in fields_set:
        cleaned_front = (front or "").strip()
        if not cleaned_front:
            raise ValidationError("Flashcard front cannot be empty.")
        updated["front"] = cleaned_front

    if "back" in fields_set:
        cleaned_back = (back or "").strip()
        if not cleaned_back:
            raise ValidationError("Flashcard back cannot be empty.")
        updated["back"] = cleaned_back

    if "difficulty" in fields_set:
        if difficulty is None:
            raise ValidationError("Flashcard difficulty cannot be null.")
        updated["difficulty"] = difficulty

    if "content_node_id" in fields_set:
        if content_node_id is not None:
            node_res = await db.execute(
                select(CourseContentTree.id).where(
                    CourseContentTree.id == content_node_id,
                    CourseContentTree.course_id == asset.course_id,
                    CourseContentTree.retired_at.is_(None),
                )
            )
            if node_res.scalar_one_or_none() is None:
                raise ValidationError("Target content node does not belong to this course.")
            updated["content_node_id"] = str(content_node_id)
            updated["chapter_assignment_source"] = "manual"
        else:
            updated["content_node_id"] = None
            updated["chapter_assignment_source"] = "auto"

    cards_copy = list(raw_cards)
    cards_copy[card_index] = updated
    _write_cards_copy(asset, content, cards_copy)

    return {
        **updated,
        "batch_id": str(asset.batch_id),
        "card_index": card_index,
    }


async def archive_card(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    card_index: int,
    user_id: uuid.UUID,
) -> tuple[dict[str, Any], bool]:
    """幂等软归档单张闪卡，返回 ``(响应字典, 是否实际发生状态变更)``。"""
    asset = await get_owned_flashcard_batch_or_404(db, batch_id=batch_id, user_id=user_id)
    content, raw_cards = extract_asset_content_and_cards(asset)
    if not (0 <= card_index < len(raw_cards)):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")

    existing = raw_cards[card_index]
    if not isinstance(existing, dict):
        raise NotFoundError("Flashcard", f"{batch_id}:{card_index}")

    changed = False
    if existing.get("is_archived") is not True:
        cards_copy = list(raw_cards)
        cards_copy[card_index] = {**existing, "is_archived": True}
        _write_cards_copy(asset, content, cards_copy)
        changed = True

    return {"archived": True, "batch_id": str(asset.batch_id), "card_index": card_index}, changed


async def batch_archive_cards(
    db: AsyncSession,
    *,
    items: Sequence[tuple[uuid.UUID, int]],
    user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """批量原地软归档多张闪卡而不改变数组下标（不提交事务）。"""
    batch_ids = list({batch_id for batch_id, _ in items})
    result = await db.execute(
        select(GeneratedAsset).where(
            GeneratedAsset.batch_id.in_(batch_ids),
            GeneratedAsset.user_id == user_id,
            GeneratedAsset.asset_type.in_(FLASHCARD_ASSET_TYPES),
            GeneratedAsset.is_archived.is_(False),
        )
    )
    assets_by_batch = {asset.batch_id: asset for asset in result.scalars().all()}

    indices_by_batch: dict[uuid.UUID, list[int]] = {}
    for batch_id, card_index in items:
        indices_by_batch.setdefault(batch_id, []).append(card_index)

    archived_items: list[dict[str, Any]] = []
    for batch_id, indices in indices_by_batch.items():
        asset = assets_by_batch.get(batch_id)
        if asset is None:
            continue
        content, raw_cards = extract_asset_content_and_cards(asset)
        cards_copy = list(raw_cards)
        changed = False
        seen_idx: set[int] = set()
        for idx in indices:
            if idx in seen_idx or not (0 <= idx < len(cards_copy)):
                continue
            seen_idx.add(idx)
            card = cards_copy[idx]
            if not isinstance(card, dict) or card.get("is_archived") is True:
                continue
            cards_copy[idx] = {**card, "is_archived": True}
            archived_items.append({"batch_id": str(batch_id), "card_index": idx})
            changed = True
        if changed:
            _write_cards_copy(asset, content, cards_copy)

    return archived_items


def _parse_optional_uuid(raw: Any) -> uuid.UUID | None:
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


def _iter_card_tag_strings(card: dict[str, Any]) -> Iterator[str]:
    """遍历单张闪卡的 knowledge_points 与 concepts 标签（兼容 list 与 str 历史形态）。"""
    for field in ("knowledge_points", "concepts"):
        raw = card.get(field)
        if isinstance(raw, str):
            cleaned = raw.strip()
            if cleaned:
                yield cleaned
        elif isinstance(raw, list):
            for item in raw:
                if isinstance(item, str):
                    cleaned = item.strip()
                    if cleaned:
                        yield cleaned


def resolve_card_concept_ids(
    card: dict[str, Any],
    *,
    valid_concept_ids: Collection[uuid.UUID],
    canon_to_concept_ids: dict[str, list[uuid.UUID]],
) -> set[uuid.UUID]:
    """解析单张闪卡归属的概念 ID 集合（优先 concept_id，再回退 knowledge_points/concepts 名称）。"""
    matched: set[uuid.UUID] = set()
    parsed_cid = _parse_optional_uuid(card.get("concept_id"))
    if parsed_cid is not None and parsed_cid in valid_concept_ids:
        matched.add(parsed_cid)

    for tag in _iter_card_tag_strings(card):
        canon = canonicalize_concept_name(tag)
        if not canon:
            continue
        for kn_id in canon_to_concept_ids.get(canon, ()):
            if kn_id in valid_concept_ids:
                matched.add(kn_id)
    return matched


async def count_active_cards_by_concept(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    concepts: Sequence[Any],
) -> tuple[dict[uuid.UUID, int], int]:
    """统计当前用户本课程每个活跃概念关联的有效闪卡数及未匹配概念的闪卡数。"""
    valid_ids = {c.id for c in concepts}
    counts: dict[uuid.UUID, int] = {cid: 0 for cid in valid_ids}
    if not valid_ids:
        batches = await list_active_flashcard_batches(db, user_id=user_id, course_id=course_id)
        total_cards = sum(1 for batch in batches for _idx, _card in iter_active_cards(batch))
        return counts, total_cards

    canon_to_ids: dict[str, list[uuid.UUID]] = {}
    for c in concepts:
        canon = getattr(c, "canonical_name", None) or canonicalize_concept_name(getattr(c, "name", ""))
        if canon:
            canon_to_ids.setdefault(canon, []).append(c.id)

    batches = await list_active_flashcard_batches(db, user_id=user_id, course_id=course_id)
    cards_without_concept = 0
    for batch in batches:
        for _idx, card in iter_active_cards(batch):
            matched = resolve_card_concept_ids(
                card,
                valid_concept_ids=valid_ids,
                canon_to_concept_ids=canon_to_ids,
            )
            if not matched:
                cards_without_concept += 1
            else:
                for kn_id in matched:
                    counts[kn_id] = counts.get(kn_id, 0) + 1
    return counts, cards_without_concept


def _rewrite_card_tag_field(
    raw_value: Any,
    *,
    old_canonicals: set[str],
    new_name: str,
) -> tuple[Any, bool]:
    """按 canonical 名重写闪卡中的 knowledge_points / concepts 字段（支持 list 与 str）。"""
    new_canon = canonicalize_concept_name(new_name)
    if isinstance(raw_value, str):
        item_canon = canonicalize_concept_name(raw_value)
        if item_canon in old_canonicals and raw_value != new_name:
            return new_name, True
        return raw_value, False

    if not isinstance(raw_value, list) or not raw_value:
        return raw_value, False

    out: list[Any] = []
    seen_canonicals: set[str] = set()
    changed = False
    for item in raw_value:
        if not isinstance(item, str):
            out.append(item)
            continue
        item_canon = canonicalize_concept_name(item)
        if item_canon in old_canonicals:
            changed = True
            if new_canon and new_canon not in seen_canonicals:
                out.append(new_name)
                seen_canonicals.add(new_canon)
        else:
            if item_canon:
                if item_canon in seen_canonicals:
                    changed = True
                    continue
                seen_canonicals.add(item_canon)
            out.append(item)
    return out, changed


async def sync_flashcard_concept_tags(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    old_canonicals: set[str],
    old_concept_ids: set[uuid.UUID],
    target_concept_id: uuid.UUID,
    new_name: str,
) -> int:
    """概念改名或合并时同步重写本课程活跃闪卡的概念标签与主 concept_id（不提交事务）。

    严格约束：仅当单卡现有 ``concept_id`` 命中 ``old_concept_ids`` 时才改写 ``concept_id``，
    避免改名或多知识点闪卡场景误篡改卡片主概念归属。
    """
    batches = await list_course_active_flashcard_batches(db, course_id=course_id)
    updated_cards = 0
    target_id_str = str(target_concept_id)

    for asset in batches:
        content, raw_cards = extract_asset_content_and_cards(asset)
        if not raw_cards:
            continue
        cards_copy = list(raw_cards)
        batch_changed = False

        for idx, card in enumerate(cards_copy):
            if not isinstance(card, dict) or card.get("is_archived") is True:
                continue
            card_next = dict(card)
            card_changed = False

            if old_concept_ids:
                existing_cid = _parse_optional_uuid(card_next.get("concept_id"))
                if existing_cid is not None and existing_cid in old_concept_ids:
                    if card_next.get("concept_id") != target_id_str:
                        card_next["concept_id"] = target_id_str
                        card_changed = True

            if old_canonicals:
                for field in ("knowledge_points", "concepts"):
                    if field not in card_next:
                        continue
                    rewritten, field_changed = _rewrite_card_tag_field(
                        card_next.get(field),
                        old_canonicals=old_canonicals,
                        new_name=new_name,
                    )
                    if field_changed:
                        card_next[field] = rewritten
                        card_changed = True

            if card_changed:
                cards_copy[idx] = card_next
                batch_changed = True
                updated_cards += 1

        if batch_changed:
            _write_cards_copy(asset, content, cards_copy)

    return updated_cards
