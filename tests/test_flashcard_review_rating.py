"""POST /flashcards/review must only accept the four FSRS grades (1-4).

The endpoint feeds the rating straight into the FSRS scheduler and persists the
resulting card state, so an out-of-range grade used to either corrupt the
stored card (0, 5-21) or raise IndexError (22+, an HTTP 500).
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from database import get_db
from routers.flashcards import router
from services.auth.dependency import get_current_user


@pytest_asyncio.fixture
async def review_client():
    db = AsyncMock()

    async def override_db():
        yield db

    app = FastAPI()
    app.include_router(router, prefix="/flashcards")
    app.dependency_overrides[get_db] = override_db
    user = SimpleNamespace(id=uuid.uuid4())
    app.dependency_overrides[get_current_user] = lambda: user

    # Unhandled exceptions become observable HTTP 500s instead of test errors.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, db


def _payload(rating):
    return {"card": {"front": "What is 2 + 2?", "back": "4"}, "rating": rating}


@pytest.mark.asyncio
@pytest.mark.parametrize("rating", [0, 5, -1, 22, 99])
async def test_review_rejects_rating_outside_1_to_4(review_client, rating):
    client, db = review_client

    response = await client.post("/flashcards/review", json=_payload(rating))

    assert response.status_code == 422
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("rating", [1, 2, 3, 4])
async def test_review_accepts_each_valid_rating(review_client, rating):
    client, db = review_client

    response = await client.post("/flashcards/review", json=_payload(rating))

    assert response.status_code == 200
    fsrs = response.json()["card"]["fsrs"]
    assert fsrs["reps"] == 1
    assert fsrs["due"] is not None
    assert fsrs["state"] == ("review" if rating >= 3 else "learning")
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_due_flashcards_returns_batch_id_and_card_index_and_persists_review(tmp_path):
    """验证 /due/{course_id} 返回真实 batch.batch_id 与 card_index，且 /review 能将 FSRS 写回数据库。"""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from database import Base
    from models.course import Course
    from models.generated_asset import GeneratedAsset
    from models.user import User

    db_path = tmp_path / "flashcards_due_review.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    user_id = uuid.uuid4()
    course_id = uuid.uuid4()
    asset_pk = uuid.uuid4()
    batch_uuid = uuid.uuid4()
    assert asset_pk != batch_uuid

    async with session_factory() as db:
        db.add(User(id=user_id, email="fc@test.local", name="FC User"))
        db.add(Course(id=course_id, user_id=user_id, name="C 语言"))
        db.add(
            GeneratedAsset(
                id=asset_pk,
                user_id=user_id,
                course_id=course_id,
                asset_type="flashcards",
                title="指针闪卡",
                batch_id=batch_uuid,
                version=1,
                is_archived=False,
                content={
                    "cards": [
                        {"front": "什么是指针？", "back": "存储内存地址的变量", "difficulty": "easy"},
                        {"front": "什么是空指针？", "back": "不指向任何有效地址的指针", "difficulty": "medium"},
                    ]
                },
            )
        )
        await db.commit()

    async def override_db():
        async with session_factory() as session:
            yield session

    app = FastAPI()
    app.include_router(router, prefix="/flashcards")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id)

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        due_res = await client.get(f"/flashcards/due/{course_id}")
        assert due_res.status_code == 200
        due_cards = due_res.json()["cards"]
        assert len(due_cards) == 2
        assert due_cards[0]["batch_id"] == str(batch_uuid)
        assert due_cards[0]["batch_id"] != str(asset_pk)
        assert due_cards[0]["card_index"] == 0
        assert due_cards[1]["card_index"] == 1

        review_res = await client.post(
            "/flashcards/review",
            json={
                "card": due_cards[1],
                "rating": 3,
                "course_id": str(course_id),
                "batch_id": due_cards[1]["batch_id"],
                "card_index": due_cards[1]["card_index"],
            },
        )
        assert review_res.status_code == 200

    from models.user_flashcard_srs import UserFlashcardSRS

    async with session_factory() as db:
        srs_rows = (
            await db.execute(
                select(UserFlashcardSRS).where(
                    UserFlashcardSRS.user_id == user_id,
                    UserFlashcardSRS.batch_id == batch_uuid,
                )
            )
        ).scalars().all()
        srs_by_idx = {row.card_index: row for row in srs_rows}
        assert 0 not in srs_by_idx
        assert srs_by_idx[1].fsrs_reps == 1
        assert srs_by_idx[1].due_at is not None

    await engine.dispose()
