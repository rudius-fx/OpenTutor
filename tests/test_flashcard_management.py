"""验证 v0.6.1 闪卡章节作用域、父节点递归聚合出卡、单卡编辑/软删除/批量归档及下游一致性。"""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.exceptions import AppError
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.user import User
from models.user_flashcard_srs import UserFlashcardSRS
from routers.flashcards import router as flashcards_router
from routers.today import router as today_router
from services.auth.dependency import get_current_user


@pytest_asyncio.fixture
async def flashcard_mgmt_env(tmp_path):
    db_path = tmp_path / "flashcard_mgmt.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    course_id = uuid.uuid4()
    other_course_id = uuid.uuid4()
    root_node_id = uuid.uuid4()
    child_a_id = uuid.uuid4()
    child_b_id = uuid.uuid4()
    empty_branch_id = uuid.uuid4()
    other_course_node_id = uuid.uuid4()
    batch_uuid = uuid.uuid4()

    async with session_factory() as db:
        db.add_all([
            User(id=owner_id, email="fc_owner@test.local", name="Owner"),
            User(id=other_user_id, email="fc_other@test.local", name="Other"),
            Course(id=course_id, user_id=owner_id, name="C 语言"),
            Course(id=other_course_id, user_id=owner_id, name="数据结构"),
            CourseContentTree(
                id=root_node_id,
                course_id=course_id,
                parent_id=None,
                title="C基础.md",
                level=0,
                order_index=0,
                content="短前言。",
            ),
            CourseContentTree(
                id=child_a_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="1. 指针",
                level=1,
                order_index=0,
                content="指针变量用于保存另一个对象的内存地址。" * 10,
            ),
            CourseContentTree(
                id=child_b_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="2. 数组",
                level=1,
                order_index=1,
                content="数组是一段连续内存，支持 O(1) 随机访问。" * 10,
            ),
            CourseContentTree(
                id=empty_branch_id,
                course_id=course_id,
                parent_id=None,
                title="空白分支",
                level=0,
                order_index=1,
                content="",
            ),
            CourseContentTree(
                id=other_course_node_id,
                course_id=other_course_id,
                parent_id=None,
                title="链表",
                level=0,
                order_index=0,
                content="单向链表节点包含数据域和指针域。" * 10,
            ),
            GeneratedAsset(
                id=uuid.uuid4(),
                user_id=owner_id,
                course_id=course_id,
                asset_type="flashcards",
                title="C 基础闪卡",
                batch_id=batch_uuid,
                version=1,
                is_archived=False,
                content={
                    "cards": [
                        {
                            "id": "card-0",
                            "course_id": str(course_id),
                            "content_node_id": str(child_a_id),
                            "front": "什么是指针？",
                            "back": "存放内存地址的变量",
                            "difficulty": "easy",
                        },
                        {
                            "id": "card-1",
                            "course_id": str(course_id),
                            "content_node_id": str(child_b_id),
                            "front": "数组内存有什么特点？",
                            "back": "连续分配",
                            "difficulty": "medium",
                        },
                        {
                            "id": "card-2",
                            "course_id": str(course_id),
                            "content_node_id": str(child_a_id),
                            "front": "什么是野指针？",
                            "back": "未初始化或指向已释放内存的指针",
                            "difficulty": "hard",
                        },
                    ]
                },
            ),
        ])
        await db.commit()

    current_user_holder = {"user": SimpleNamespace(id=owner_id)}

    async def override_db():
        async with session_factory() as session:
            yield session

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    app.include_router(flashcards_router, prefix="/api/flashcards")
    app.include_router(today_router, prefix="/api/today")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: current_user_holder["user"]

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "owner_id": owner_id,
            "other_user_id": other_user_id,
            "set_user": lambda uid: current_user_holder.__setitem__("user", SimpleNamespace(id=uid)),
            "course_id": course_id,
            "other_course_id": other_course_id,
            "root_node_id": root_node_id,
            "child_a_id": child_a_id,
            "child_b_id": child_b_id,
            "empty_branch_id": empty_branch_id,
            "other_course_node_id": other_course_node_id,
            "batch_uuid": batch_uuid,
        }

    await engine.dispose()


@pytest.mark.asyncio
async def test_generate_flashcards_aggregates_parent_subtree_and_handles_empty(flashcard_mgmt_env):
    client = flashcard_mgmt_env["client"]
    cid = flashcard_mgmt_env["course_id"]

    mock_client = MagicMock()
    mock_client.chat = AsyncMock(
        return_value=(
            json.dumps(
                [{"front": "指针和数组有什么关系？", "back": "数组名在多数表达式中退化为首元素指针", "difficulty": "medium"}],
                ensure_ascii=False,
            ),
            {},
        )
    )

    with (
        patch("routers.flashcards.ensure_llm_ready", new=AsyncMock()),
        patch("services.spaced_repetition.flashcards.get_llm_client", return_value=mock_client),
    ):
        # 短前言父节点聚合子章节内容生成，按知识点归属到具体叶子子章节而非强绑父节点
        res = await client.post(
            "/api/flashcards/generate",
            json={"course_id": str(cid), "content_node_id": str(flashcard_mgmt_env["root_node_id"]), "count": 2},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["count"] == 1
        assert body["cards"][0]["content_node_id"] in {
            str(flashcard_mgmt_env["child_a_id"]),
            str(flashcard_mgmt_env["child_b_id"]),
        }
        sent_prompt = mock_client.chat.await_args.args[1]
        assert "1. 指针" in sent_prompt and "2. 数组" in sent_prompt

        # 全空子树返回 422
        res_empty = await client.post(
            "/api/flashcards/generate",
            json={"course_id": str(cid), "content_node_id": str(flashcard_mgmt_env["empty_branch_id"])},
        )
        assert res_empty.status_code == 422

        # 不存在节点返回 404
        res_404 = await client.post(
            "/api/flashcards/generate",
            json={"course_id": str(cid), "content_node_id": str(uuid.uuid4())},
        )
        assert res_404.status_code == 404

    # 保存批次时跨课 content_node_id 应返回 422
    res_bad_save = await client.post(
        "/api/flashcards/generated/save",
        json={
            "course_id": str(cid),
            "content_node_id": str(flashcard_mgmt_env["other_course_node_id"]),
            "cards": [{"front": "Q", "back": "A"}],
        },
    )
    assert res_bad_save.status_code == 422


@pytest.mark.asyncio
async def test_due_and_lector_order_filter_by_chapter_preserving_card_index(flashcard_mgmt_env):
    client = flashcard_mgmt_env["client"]
    cid = flashcard_mgmt_env["course_id"]

    # 父节点含子章节 -> 全部 3 张
    res_tree = await client.get(
        f"/api/flashcards/due/{cid}",
        params={"content_node_id": str(flashcard_mgmt_env["root_node_id"]), "include_descendants": "true"},
    )
    assert res_tree.status_code == 200
    assert [c["card_index"] for c in res_tree.json()["cards"]] == [0, 1, 2]

    # 子章节 A -> 仅下标 0 和 2（原始 card_index 严格不变！）
    res_a = await client.get(
        f"/api/flashcards/due/{cid}",
        params={"content_node_id": str(flashcard_mgmt_env["child_a_id"])},
    )
    assert res_a.status_code == 200
    assert [c["card_index"] for c in res_a.json()["cards"]] == [0, 2]

    # lector-order 同样按子章节 B 过滤且保留原下标 1
    res_lector_b = await client.get(
        f"/api/flashcards/lector-order/{cid}",
        params={"content_node_id": str(flashcard_mgmt_env["child_b_id"])},
    )
    assert res_lector_b.status_code == 200
    assert [c["card_index"] for c in res_lector_b.json()["cards"]] == [1]

    # 不存在节点 -> 404
    assert (
        await client.get(f"/api/flashcards/due/{cid}", params={"content_node_id": str(uuid.uuid4())})
    ).status_code == 404


@pytest.mark.asyncio
async def test_patch_delete_batch_archive_and_preserve_indices_across_today_and_review(flashcard_mgmt_env):
    client = flashcard_mgmt_env["client"]
    cid = flashcard_mgmt_env["course_id"]
    batch = flashcard_mgmt_env["batch_uuid"]
    session_factory = flashcard_mgmt_env["session_factory"]

    # PATCH 正常更新 front / back / difficulty
    patch_ok = await client.patch(
        f"/api/flashcards/cards/{batch}/0",
        json={"front": "指针的核心定义是什么？", "difficulty": "medium"},
    )
    assert patch_ok.status_code == 200
    assert patch_ok.json()["front"] == "指针的核心定义是什么？"
    assert patch_ok.json()["difficulty"] == "medium"
    assert patch_ok.json()["card_index"] == 0

    # PATCH 非法校验：空 front / 显式 null difficulty / 负下标均 422
    assert (await client.patch(f"/api/flashcards/cards/{batch}/0", json={"front": "   "})).status_code == 422
    assert (await client.patch(f"/api/flashcards/cards/{batch}/0", json={"difficulty": None})).status_code == 422
    assert (await client.patch(f"/api/flashcards/cards/{batch}/-1", json={"front": "x"})).status_code == 422
    assert (await client.delete(f"/api/flashcards/cards/{batch}/-1")).status_code == 422

    # 软删除中间卡片（index=1），且幂等
    del_mid = await client.delete(f"/api/flashcards/cards/{batch}/1")
    assert del_mid.status_code == 200
    assert del_mid.json()["archived"] is True
    assert (await client.delete(f"/api/flashcards/cards/{batch}/1")).status_code == 200

    # 归档后：对 index=1 编辑或评分均 404
    assert (await client.patch(f"/api/flashcards/cards/{batch}/1", json={"front": "改废卡"})).status_code == 404
    assert (
        await client.post(
            "/api/flashcards/review",
            json={"card": {"front": "x", "back": "y"}, "rating": 3, "batch_id": str(batch), "card_index": 1},
        )
    ).status_code == 404

    # 归档后：/due/ 与 /api/today 均不含 index=1，且剩余卡片 index=2 仍保持原始下标 2！
    due_cards = (await client.get(f"/api/flashcards/due/{cid}")).json()["cards"]
    assert [c["card_index"] for c in due_cards] == [0, 2]

    today_data = (await client.get("/api/today")).json()
    today_indices = [item["card_index"] for item in today_data["due"] if item["kind"] == "card"]
    assert today_indices == [0, 2]

    # 用原下标 2 评分精准写入用户级 UserFlashcardSRS，且不污染共享 GeneratedAsset JSON！
    review_ok = await client.post(
        "/api/flashcards/review",
        json={"card": due_cards[1], "rating": 3, "batch_id": str(batch), "card_index": 2},
    )
    assert review_ok.status_code == 200
    async with session_factory() as db:
        saved = (await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == batch))).scalar_one()
        assert saved.content["cards"][1]["is_archived"] is True
        assert "fsrs" not in saved.content["cards"][2]
        user_srs = (
            await db.execute(
                select(UserFlashcardSRS).where(
                    UserFlashcardSRS.user_id == flashcard_mgmt_env["owner_id"],
                    UserFlashcardSRS.batch_id == batch,
                    UserFlashcardSRS.card_index == 2,
                )
            )
        ).scalar_one()
        assert user_srs.fsrs_reps == 1

    # 跨用户不可编辑/删除
    flashcard_mgmt_env["set_user"](flashcard_mgmt_env["other_user_id"])
    assert (await client.patch(f"/api/flashcards/cards/{batch}/0", json={"front": "hack"})).status_code == 404
    assert (await client.delete(f"/api/flashcards/cards/{batch}/0")).status_code == 404
    flashcard_mgmt_env["set_user"](flashcard_mgmt_env["owner_id"])

    # 批量归档剩余 2 张卡
    batch_res = await client.post(
        "/api/flashcards/cards/batch-archive",
        json={"items": [{"batch_id": str(batch), "card_index": 0}, {"batch_id": str(batch), "card_index": 2}]},
    )
    assert batch_res.status_code == 200
    assert batch_res.json()["archived_count"] == 2
    assert (await client.get(f"/api/flashcards/due/{cid}")).json()["cards"] == []
