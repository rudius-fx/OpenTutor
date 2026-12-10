"""闪卡统一存储层、练习题仓储与子树内容筛选单元测试。"""

from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

import pytest

from schemas.flashcards import FlashcardMutationResponse
from services.spaced_repetition.flashcard_store import (
    card_matches_scope,
    iter_active_cards,
    normalize_node_id_set,
    parse_card_due,
    parse_flashcard_asset,
)


def test_normalize_node_id_set_bridges_uuid_and_str():
    nid = uuid.uuid4()
    normalized = normalize_node_id_set({nid})
    assert normalized == {str(nid)}
    assert normalize_node_id_set(None) is None


def test_iter_active_cards_accepts_uuid_scope_and_preserves_index():
    node_a = uuid.uuid4()
    node_b = uuid.uuid4()
    batch = SimpleNamespace(
        metadata_={"content_node_id": str(node_a)},
        content={
            "cards": [
                {"front": "Q0", "back": "A0", "is_archived": True},
                {"front": "Q1", "back": "A1"},
                {"front": "Q2", "back": "A2", "content_node_id": str(node_b)},
                "corrupted-entry",
            ]
        },
    )

    # 传入 UUID 集合也能正确匹配字符串 content_node_id，且严格保留原下标 1
    matched = list(iter_active_cards(batch, allowed_node_ids={node_a}))
    assert len(matched) == 1
    assert matched[0][0] == 1
    assert matched[0][1]["front"] == "Q1"

    assert card_matches_scope({"front": "x"}, batch, {node_a}) is True
    assert card_matches_scope({"front": "x"}, batch, {node_b}) is False


def test_parse_flashcard_asset_distinguishes_invalid_and_valid():
    assert parse_flashcard_asset(SimpleNamespace(content="not-json")) is None
    assert parse_flashcard_asset(SimpleNamespace(content=["not-a-dict"])) is None
    assert parse_flashcard_asset(SimpleNamespace(content={"cards": "not-a-list"})) is None

    parsed = parse_flashcard_asset(SimpleNamespace(content={"cards": []}))
    assert parsed == ({"cards": []}, [])


def test_parse_card_due_handles_z_naive_and_invalid():
    dt_z = parse_card_due({"fsrs": {"due": "2026-12-01T10:00:00Z"}})
    assert dt_z == datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    dt_naive = parse_card_due({"fsrs": {"due": "2026-12-01T10:00:00"}})
    assert dt_naive == datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    assert parse_card_due({"fsrs": {"due": "not-a-date"}}) is None
    assert parse_card_due({"fsrs": None}) is None
    assert parse_card_due({}) is None


def test_flashcard_mutation_response_preserves_extra_fields():
    model = FlashcardMutationResponse.model_validate(
        {
            "id": "card-1",
            "front": "正面",
            "back": "背面",
            "difficulty": "medium",
            "fsrs": {"state": "review", "stability": 3.2},
            "course_id": str(uuid.uuid4()),
            "content_node_id": str(uuid.uuid4()),
            "knowledge_points": ["线性代数", "特征值"],
            "concepts": ["eigenvalue"],
            "batch_id": str(uuid.uuid4()),
            "card_index": 2,
        }
    )
    dumped = model.model_dump()
    assert dumped["fsrs"]["stability"] == 3.2
    assert dumped["knowledge_points"] == ["线性代数", "特征值"]
    assert dumped["concepts"] == ["eigenvalue"]
    assert dumped["card_index"] == 2
