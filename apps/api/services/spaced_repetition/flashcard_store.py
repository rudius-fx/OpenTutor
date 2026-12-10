"""闪卡统一领域存储与读写层。

收口所有基于 ``GeneratedAsset.content["cards"]`` 的闪卡常量、解析、作用域过滤、
到期时间解析与原地修改逻辑，避免在多个路由和导出器之间重复操作 JSON 结构。
"""

import json
import uuid
from collections.abc import Collection, Iterator, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from libs.datetime_utils import as_utc
from libs.exceptions import NotFoundError, ValidationError
from models.generated_asset import GeneratedAsset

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


def card_matches_scope(
    card: dict,
    batch: GeneratedAsset,
    allowed_node_ids: Collection[uuid.UUID | str] | None,
) -> bool:
    """判断单张卡片是否命中指定章节/子树作用域。"""
    normalized = normalize_node_id_set(allowed_node_ids)
    if normalized is None:
        return True
    node_id = card.get("content_node_id") or asset_metadata_dict(batch).get("content_node_id")
    return isinstance(node_id, str) and node_id in normalized


def iter_active_cards(
    batch: GeneratedAsset,
    *,
    allowed_node_ids: Collection[uuid.UUID | str] | None = None,
) -> Iterator[tuple[int, dict]]:
    """按原始数组下标遍历批次中所有未归档的有效卡片。"""
    normalized = normalize_node_id_set(allowed_node_ids)
    _, raw_cards = extract_asset_content_and_cards(batch)
    for index, card in enumerate(raw_cards):
        if not isinstance(card, dict) or card.get("is_archived") is True:
            continue
        if normalized is not None:
            node_id = card.get("content_node_id") or asset_metadata_dict(batch).get("content_node_id")
            if not (isinstance(node_id, str) and node_id in normalized):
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


async def get_owned_flashcard_batch_or_404(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    user_id: uuid.UUID,
) -> GeneratedAsset:
    """按归属用户读取未归档闪卡批次，不存在抛 404。"""
    result = await db.execute(
        select(GeneratedAsset).where(
            GeneratedAsset.batch_id == batch_id,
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


def _write_cards_copy(asset: GeneratedAsset, content: dict, cards_copy: list) -> None:
    """用不可变拷贝替换资产 cards 并显式标记 JSON 列已修改。"""
    asset.content = {**content, "cards": cards_copy}
    flag_modified(asset, "content")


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
) -> dict[str, Any]:
    """原地编辑单卡的正反面或难度（不提交事务）。"""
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
