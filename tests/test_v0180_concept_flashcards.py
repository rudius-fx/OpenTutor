"""验证 v0.18.0（D17 闪卡按知识点配）：覆盖率统计、幂等跳过、分块配卡、概念改名/合并/删除联动与边界校验。"""

from datetime import datetime, timezone
import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.exceptions import AppError, LLMUnavailableError
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.knowledge_graph import ConceptAnchor, KnowledgeNode
from models.user import User
from routers.concepts import router as concepts_router
from routers.flashcards import router as flashcards_router
from schemas.course import CourseMetadata
from services.auth.dependency import get_current_user
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.spaced_repetition.flashcards import resolve_course_flashcards_per_concept


@pytest_asyncio.fixture
async def concept_fc_env(tmp_path):
    db_path = tmp_path / "concept_flashcards.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    user_id = uuid.uuid4()
    course_id = uuid.uuid4()
    other_course_id = uuid.uuid4()
    empty_course_id = uuid.uuid4()

    root_node_id = uuid.uuid4()
    ch1_id = uuid.uuid4()
    ch2_id = uuid.uuid4()
    retired_node_id = uuid.uuid4()
    other_node_id = uuid.uuid4()

    kn_ptr_id = uuid.uuid4()
    kn_arr_id = uuid.uuid4()
    kn_struct_id = uuid.uuid4()
    kn_retired_only_id = uuid.uuid4()
    kn_other_course_id = uuid.uuid4()

    async with session_factory() as db:
        db.add_all([
            User(id=user_id, email="d17@test.local", name="D17 User"),
            Course(
                id=course_id,
                user_id=user_id,
                name="C 语言核心",
                metadata_={"flashcards_per_concept": 2},
            ),
            Course(id=other_course_id, user_id=user_id, name="其他课程"),
            Course(id=empty_course_id, user_id=user_id, name="空概念课程"),
            CourseContentTree(
                id=root_node_id,
                course_id=course_id,
                parent_id=None,
                title="C语言笔记.md",
                level=0,
                order_index=0,
                content="总览",
            ),
            CourseContentTree(
                id=ch1_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="指针与地址",
                level=1,
                order_index=0,
                content="指针保存变量地址，解引用使用 * 运算符。",
            ),
            CourseContentTree(
                id=ch2_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="结构体与内存",
                level=1,
                order_index=1,
                content="struct 定义复合数据类型，支持整体值拷贝。",
            ),
            CourseContentTree(
                id=retired_node_id,
                course_id=course_id,
                parent_id=root_node_id,
                title="已退役旧章节",
                level=1,
                order_index=2,
                content="旧内容",
                retired_at=datetime.now(timezone.utc),
            ),
            CourseContentTree(
                id=other_node_id,
                course_id=other_course_id,
                parent_id=None,
                title="其他章节",
                level=0,
                order_index=0,
                content="其他内容",
            ),
            KnowledgeNode(
                id=kn_ptr_id,
                course_id=course_id,
                content_node_id=ch1_id,
                name="指针解引用",
                canonical_name=canonicalize_concept_name("指针解引用"),
                description="通过 *p 访问指针所指对象",
            ),
            KnowledgeNode(
                id=kn_arr_id,
                course_id=course_id,
                content_node_id=ch1_id,
                name="数组退化为指针",
                canonical_name=canonicalize_concept_name("数组退化为指针"),
                description="数组名在多数表达式中退化为首元素地址",
            ),
            KnowledgeNode(
                id=kn_struct_id,
                course_id=course_id,
                content_node_id=ch2_id,
                name="结构体值拷贝",
                canonical_name=canonicalize_concept_name("结构体值拷贝"),
                description="同类型 struct 变量可直接赋值复制成员",
            ),
            KnowledgeNode(
                id=kn_retired_only_id,
                course_id=course_id,
                content_node_id=retired_node_id,
                name="孤立概念",
                canonical_name=canonicalize_concept_name("孤立概念"),
                description="锚点章节已退役但概念仍在",
            ),
            KnowledgeNode(
                id=kn_other_course_id,
                course_id=other_course_id,
                content_node_id=other_node_id,
                name="跨课概念",
                canonical_name=canonicalize_concept_name("跨课概念"),
            ),
            ConceptAnchor(
                knowledge_node_id=kn_ptr_id,
                content_node_id=ch1_id,
                source_anchor="解引用使用 * 运算符",
                is_primary=True,
            ),
            ConceptAnchor(
                knowledge_node_id=kn_struct_id,
                content_node_id=ch2_id,
                source_anchor="struct 支持整体值拷贝",
                is_primary=True,
            ),
            ConceptAnchor(
                knowledge_node_id=kn_retired_only_id,
                content_node_id=retired_node_id,
                source_anchor="旧内容",
                is_primary=True,
            ),
        ])
        await db.commit()

    app = FastAPI()
    app.include_router(flashcards_router, prefix="/api/flashcards")
    app.include_router(concepts_router, prefix="/api/courses")

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "code": exc.code})

    async def _override_db():
        async with session_factory() as session:
            yield session

    async def _override_user():
        return User(id=user_id, email="d17@test.local", name="D17 User")

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    yield {
        "app": app,
        "session_factory": session_factory,
        "user_id": user_id,
        "course_id": course_id,
        "other_course_id": other_course_id,
        "empty_course_id": empty_course_id,
        "root_node_id": root_node_id,
        "ch1_id": ch1_id,
        "ch2_id": ch2_id,
        "retired_node_id": retired_node_id,
        "other_node_id": other_node_id,
        "kn_ptr_id": kn_ptr_id,
        "kn_arr_id": kn_arr_id,
        "kn_struct_id": kn_struct_id,
        "kn_retired_only_id": kn_retired_only_id,
        "kn_other_course_id": kn_other_course_id,
    }
    await engine.dispose()


def test_course_metadata_flashcards_per_concept_validation():
    assert CourseMetadata(flashcards_per_concept=2).flashcards_per_concept == 2
    assert CourseMetadata(flashcards_per_concept=None).flashcards_per_concept is None

    for bad in (0, 6, True, False):
        with pytest.raises(PydanticValidationError):
            CourseMetadata(flashcards_per_concept=bad)

    fake_course_high = Course(user_id=uuid.uuid4(), name="T", metadata_={"flashcards_per_concept": 99})
    fake_course_bool = Course(user_id=uuid.uuid4(), name="T", metadata_={"flashcards_per_concept": True})
    fake_course_none = Course(user_id=uuid.uuid4(), name="T", metadata_={})
    assert resolve_course_flashcards_per_concept(fake_course_high) == 5
    assert resolve_course_flashcards_per_concept(fake_course_bool) == 2
    assert resolve_course_flashcards_per_concept(fake_course_none) == 2


@pytest.mark.asyncio
async def test_validation_guards_empty_and_cross_course_ids(concept_fc_env):
    env = concept_fc_env
    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        # 1. concept_ids=[] 必须 422 拒绝，不能静默退化为全课
        r_empty = await client.post(
            "/api/flashcards/sync-by-concepts",
            json={"course_id": str(env["course_id"]), "concept_ids": []},
        )
        assert r_empty.status_code == 422

        # 2. 跨课 concept_id 返回 404
        r_cross = await client.post(
            "/api/flashcards/sync-by-concepts",
            json={"course_id": str(env["course_id"]), "concept_ids": [str(env["kn_other_course_id"])]},
        )
        assert r_cross.status_code == 404

        # 3. 软退役 content_node_id 返回 404（coverage 与 sync 一致）
        r_ret_cov = await client.get(
            f"/api/flashcards/concept-coverage/{env['course_id']}",
            params={"content_node_id": str(env["retired_node_id"])},
        )
        assert r_ret_cov.status_code == 404

        r_ret_sync = await client.post(
            "/api/flashcards/sync-by-concepts",
            json={"course_id": str(env["course_id"]), "content_node_id": str(env["retired_node_id"])},
        )
        assert r_ret_sync.status_code == 404


@pytest.mark.asyncio
async def test_coverage_legacy_cards_skip_and_archived_reopen(concept_fc_env):
    env = concept_fc_env
    # 插入一批包含老式 concepts 字段（单数 asset_type="flashcard"）及已归档卡的资产
    async with env["session_factory"]() as db:
        db.add(
            GeneratedAsset(
                user_id=env["user_id"],
                course_id=env["course_id"],
                asset_type="flashcard",
                title="历史闪卡",
                batch_id=uuid.uuid4(),
                version=1,
                content={
                    "cards": [
                        {
                            "id": str(uuid.uuid4()),
                            "front": "老卡：*p 的作用？",
                            "back": "访问指针指向的对象。",
                            "concepts": ["指针解引用"],
                        },
                        {
                            "id": str(uuid.uuid4()),
                            "front": "已归档卡",
                            "back": "不应计入覆盖",
                            "knowledge_points": ["数组退化为指针"],
                            "is_archived": True,
                        },
                    ]
                },
                metadata_={"count": 2},
            )
        )
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        # 章节 ch1 有 2 个概念（指针解引用已有老卡、数组退化为指针仅有归档卡=缺卡）
        cov = await client.get(
            f"/api/flashcards/concept-coverage/{env['course_id']}",
            params={"content_node_id": str(env["ch1_id"])},
        )
        assert cov.status_code == 200
        data = cov.json()
        assert data["course_total_concepts"] == 4
        assert data["total_concepts"] == 2
        assert data["covered_concepts"] == 1
        assert data["missing_concepts"] == 1
        assert [item["name"] for item in data["missing_items"]] == ["数组退化为指针"]

        # 若仅针对已有老卡的概念触发 sync，即便 LLM 不可用也零调用返回 up_to_date
        with patch(
            "routers.flashcards.ensure_llm_ready",
            new=AsyncMock(side_effect=LLMUnavailableError("no llm")),
        ):
            r_skip = await client.post(
                "/api/flashcards/sync-by-concepts",
                json={"course_id": str(env["course_id"]), "concept_ids": [str(env["kn_ptr_id"])]},
            )
            assert r_skip.status_code == 200
            body = r_skip.json()
            assert body["status"] == "up_to_date"
            assert body["created_count"] == 0
            assert body["skipped_concepts"] == ["指针解引用"]

        # 无概念课程同样零 LLM 调用返回 no_concepts
        with patch(
            "routers.flashcards.ensure_llm_ready",
            new=AsyncMock(side_effect=LLMUnavailableError("no llm")),
        ):
            r_none = await client.post(
                "/api/flashcards/sync-by-concepts",
                json={"course_id": str(env["empty_course_id"])},
            )
            assert r_none.status_code == 200
            assert r_none.json()["status"] == "no_concepts"

        # 对缺卡概念触发 sync 但 LLM 不可用时，精准透传 503（绝不被分块容错吞掉）
        with patch(
            "routers.flashcards.ensure_llm_ready",
            new=AsyncMock(side_effect=LLMUnavailableError("LLM not configured")),
        ):
            r_503 = await client.post(
                "/api/flashcards/sync-by-concepts",
                json={"course_id": str(env["course_id"]), "concept_ids": [str(env["kn_arr_id"])]},
            )
            assert r_503.status_code == 503


@pytest.mark.asyncio
async def test_sync_generates_drops_stray_cards_and_handles_retired_anchor(concept_fc_env):
    env = concept_fc_env

    # 模拟 LLM 返回：C1（数组退化为指针）2 张 + 1 张超配、C2（孤立概念，主锚点已软退役）1 张 + 1 张无法匹配的串台卡
    llm_payload = json.dumps(
        [
            {
                "concept_ref": "C1",
                "front": "数组名在函数传参时会发生什么？",
                "back": "退化为指向首元素的指针。",
                "difficulty": "medium",
                "knowledge_points": ["指针"],
            },
            {
                "concept_ref": "C1",
                "front": "哪些运算符下数组名不退化？",
                "back": "`sizeof(arr)` 与 `&arr`。",
                "difficulty": "hard",
                "knowledge_points": ["数组退化为指针"],
            },
            {
                "concept_ref": "C1",
                "front": "超出配额的第 3 张卡",
                "back": "应被截断。",
                "difficulty": "easy",
                "knowledge_points": ["数组退化为指针"],
            },
            {
                "concept_ref": "C2",
                "front": "孤立概念测试卡",
                "back": "即使锚点章节已退役也能生成，且 content_node_id 为 None。",
                "difficulty": "medium",
                "knowledge_points": ["孤立概念"],
            },
            {
                "concept_ref": "C99",
                "front": "串台卡",
                "back": "无法匹配本批目标概念，必须丢弃。",
                "difficulty": "easy",
                "knowledge_points": ["完全无关概念"],
            },
        ],
        ensure_ascii=False,
    )

    mock_client = MagicMock()
    mock_client.chat = AsyncMock(return_value=(llm_payload, {}))

    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        with (
            patch("routers.flashcards.ensure_llm_ready", new=AsyncMock(return_value=None)),
            patch("services.spaced_repetition.flashcards.get_llm_client", return_value=mock_client),
        ):
            r = await client.post(
                "/api/flashcards/sync-by-concepts",
                json={
                    "course_id": str(env["course_id"]),
                    "concept_ids": [str(env["kn_arr_id"]), str(env["kn_retired_only_id"])],
                    "cards_per_concept": 2,
                },
            )
            assert r.status_code == 200
            body = r.json()
            assert body["status"] == "generated"
            assert body["created_count"] == 3  # C1 2 张 + C2 1 张，串台卡与超配卡均丢弃
            assert body["batch_id"] is not None
            assert set(body["generated_concepts"]) == {"数组退化为指针", "孤立概念"}

            cards_by_cid = {}
            for card in body["cards"]:
                cards_by_cid.setdefault(card["concept_id"], []).append(card)
            assert len(cards_by_cid[str(env["kn_arr_id"])]) == 2
            assert all(c["knowledge_points"][0] == "数组退化为指针" for c in cards_by_cid[str(env["kn_arr_id"])])
            assert all(c["content_node_id"] == str(env["ch1_id"]) for c in cards_by_cid[str(env["kn_arr_id"])])

            retired_cards = cards_by_cid[str(env["kn_retired_only_id"])]
            assert len(retired_cards) == 1
            assert retired_cards[0]["content_node_id"] is None

        # 再次对同一批概念执行 sync：必须全部跳过，零新增
        r_again = await client.post(
            "/api/flashcards/sync-by-concepts",
            json={
                "course_id": str(env["course_id"]),
                "concept_ids": [str(env["kn_arr_id"]), str(env["kn_retired_only_id"])],
            },
        )
        assert r_again.status_code == 200
        assert r_again.json()["status"] == "up_to_date"
        assert r_again.json()["created_count"] == 0


@pytest.mark.asyncio
async def test_concept_rename_merge_delete_syncs_flashcard_tags_and_metrics(concept_fc_env):
    env = concept_fc_env
    batch_id = uuid.uuid4()
    async with env["session_factory"]() as db:
        db.add(
            GeneratedAsset(
                user_id=env["user_id"],
                course_id=env["course_id"],
                asset_type="flashcards",
                title="综合闪卡",
                batch_id=batch_id,
                version=1,
                content={
                    "cards": [
                        {
                            "id": str(uuid.uuid4()),
                            "concept_id": str(env["kn_ptr_id"]),
                            "front": "多概念卡",
                            "back": "同时涉及指针解引用与数组退化",
                            "knowledge_points": ["指针解引用", "数组退化为指针"],
                            "concepts": ["数组退化为指针"],
                        },
                        {
                            "id": str(uuid.uuid4()),
                            "concept_id": str(env["kn_arr_id"]),
                            "front": "数组卡",
                            "back": "单概念卡",
                            "knowledge_points": ["数组退化为指针"],
                        },
                    ]
                },
                metadata_={"count": 2},
            )
        )
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        # 1. 列表接口返回 flashcard_count 与 concepts_without_flashcard
        listed = await client.get(f"/api/courses/{env['course_id']}/concepts")
        assert listed.status_code == 200
        listed_data = listed.json()
        assert listed_data["metrics"]["concepts_without_flashcard"] == 2  # struct & 孤立概念
        by_id = {c["id"]: c for c in listed_data["concepts"]}
        assert by_id[str(env["kn_ptr_id"])]["flashcard_count"] == 1
        assert by_id[str(env["kn_arr_id"])]["flashcard_count"] == 2

        # 2. 改名 kn_arr：同步更新 knowledge_points 和 concepts，且绝不篡改多概念卡的主 concept_id
        r_ren = await client.patch(
            f"/api/courses/{env['course_id']}/concepts/{env['kn_arr_id']}",
            json={"name": "数组名退化规则"},
        )
        assert r_ren.status_code == 200
        assert r_ren.json()["flashcards_updated"] == 2

        async with env["session_factory"]() as db:
            asset = (
                await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == batch_id))
            ).scalar_one()
            cards = asset.content["cards"]
            assert cards[0]["concept_id"] == str(env["kn_ptr_id"])  # 主 concept_id 未被篡改
            assert "数组名退化规则" in cards[0]["knowledge_points"]
            assert cards[0]["concepts"] == ["数组名退化规则"]
            assert cards[1]["concept_id"] == str(env["kn_arr_id"])
            assert cards[1]["knowledge_points"] == ["数组名退化规则"]

        # 3. 合并 kn_arr -> kn_ptr：数组卡的 concept_id 改绑至 kn_ptr，标签去重
        r_merge = await client.post(
            f"/api/courses/{env['course_id']}/concepts/merge",
            json={
                "source_concept_ids": [str(env["kn_arr_id"])],
                "target_concept_id": str(env["kn_ptr_id"]),
            },
        )
        assert r_merge.status_code == 200
        assert r_merge.json()["flashcards_updated"] == 2

        async with env["session_factory"]() as db:
            asset = (
                await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == batch_id))
            ).scalar_one()
            cards = asset.content["cards"]
            assert cards[0]["concept_id"] == str(env["kn_ptr_id"])
            assert cards[0]["knowledge_points"] == ["指针解引用"]
            assert cards[1]["concept_id"] == str(env["kn_ptr_id"])
            assert cards[1]["knowledge_points"] == ["指针解引用"]

        # 4. 删除 kn_ptr 后，覆盖率接口仍正常返回不报错
        r_del = await client.delete(f"/api/courses/{env['course_id']}/concepts/{env['kn_ptr_id']}")
        assert r_del.status_code == 200
        cov_after = await client.get(f"/api/flashcards/concept-coverage/{env['course_id']}")
        assert cov_after.status_code == 200
        assert cov_after.json()["total_concepts"] == 2
