"""验证 v0.19.0（D7 高风险同步待审卡片与右侧抽屉）：载荷暂存、去重 supersede、三组详情、单事务 apply/dismiss 与边界防护。"""

import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.exceptions import AppError
from models.content import ContentSyncRun, CourseContentTree
from models.course import Course
from models.ingestion import IngestionJob
from models.knowledge_graph import ConceptAnchor, KnowledgeNode
from models.practice import PracticeProblem
from models.user import User
from routers.upload import router as upload_router
from services.auth.dependency import get_current_user
from services.knowledge.concept_extractor import canonicalize_concept_name


@pytest_asyncio.fixture
async def sync_review_env(tmp_path):
    db_path = tmp_path / "d7_sync_review.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    course_id = uuid.uuid4()
    other_course_id = uuid.uuid4()

    async with session_factory() as db:
        db.add_all([
            User(id=user_id, email="d7@test.local", name="D7 User"),
            User(id=other_user_id, email="d7_other@test.local", name="Other"),
            Course(id=course_id, user_id=user_id, name="C 语言"),
            Course(id=other_course_id, user_id=other_user_id, name="其他用户课程"),
        ])
        await db.commit()

    app = FastAPI()
    app.state.test_session_factory = session_factory
    app.include_router(upload_router, prefix="/api/content")

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "code": exc.code})

    async def _override_db():
        async with session_factory() as session:
            yield session

    async def _override_user():
        return User(id=user_id, email="d7@test.local", name="D7 User")

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    yield {
        "app": app,
        "session_factory": session_factory,
        "user_id": user_id,
        "course_id": course_id,
        "other_course_id": other_course_id,
    }
    await engine.dispose()


async def _seed_initial_note_with_refs(client: AsyncClient, env: dict) -> dict[str, uuid.UUID]:
    """先推送初始笔记并挂上真实题目、主绑定知识点与 ConceptAnchor。"""
    initial_md = (
        "# 指针基础\n\n指针保存内存地址，解引用通过 * 运算符读取目标值。" * 6
        + "\n\n# 结构体声明\n\n使用 struct 定义复合数据类型，成员通过点运算符访问。" * 6
    )
    r_init = await client.post(
        "/api/content/markdown",
        json={"course_id": str(env["course_id"]), "path": "C/C基础.md", "content": initial_md},
    )
    assert r_init.status_code == 200

    async with env["session_factory"]() as db:
        nodes = list(
            (
                await db.execute(
                    select(CourseContentTree).where(
                        CourseContentTree.course_id == env["course_id"],
                        CourseContentTree.source_file == "C/C基础.md",
                        CourseContentTree.retired_at.is_(None),
                    )
                )
            ).scalars().all()
        )
        by_title = {n.title: n for n in nodes}
        ptr_node = by_title["指针基础"]
        struct_node = by_title["结构体声明"]

        prob_id = uuid.uuid4()
        kn_anchor_id = uuid.uuid4()
        kn_direct_id = uuid.uuid4()

        db.add_all([
            PracticeProblem(
                id=prob_id,
                course_id=env["course_id"],
                content_node_id=struct_node.id,
                question="关于 struct 声明，下面哪项正确？",
                question_type="mc",
                options={"A": "需要分号结尾", "B": "不需要分号"},
                correct_answer="A",
            ),
            KnowledgeNode(
                id=kn_anchor_id,
                course_id=env["course_id"],
                content_node_id=struct_node.id,
                name="结构体声明语法",
                canonical_name=canonicalize_concept_name("结构体声明语法"),
            ),
            KnowledgeNode(
                id=kn_direct_id,
                course_id=env["course_id"],
                content_node_id=ptr_node.id,
                name="指针解引用",
                canonical_name=canonicalize_concept_name("指针解引用"),
            ),
        ])
        await db.flush()
        db.add(
            ConceptAnchor(
                knowledge_node_id=kn_anchor_id,
                content_node_id=struct_node.id,
                source_anchor="使用 struct 定义复合数据类型",
                is_primary=True,
            )
        )
        await db.commit()
        return {
            "ptr_node_id": ptr_node.id,
            "struct_node_id": struct_node.id,
            "prob_id": prob_id,
            "kn_anchor_id": kn_anchor_id,
            "kn_direct_id": kn_direct_id,
        }


@pytest.mark.asyncio
async def test_blocked_sync_stages_payload_supersedes_and_applies_atomically(sync_review_env):
    env = sync_review_env
    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        await _seed_initial_note_with_refs(client, env)

        # 1. AI 重构标题后推送 -> 触发 409 sync_blocked，且响应不得泄露 _pending_payload
        restructured_v1 = "# 内存与地址模型\n\n全新整理的地址模型说明与示例。" * 6
        r_block1 = await client.post(
            "/api/content/markdown",
            json={"course_id": str(env["course_id"]), "path": "C/C基础.md", "content": restructured_v1},
        )
        assert r_block1.status_code == 409
        b1 = r_block1.json()
        assert b1["code"] == "sync_blocked"
        assert "_pending_payload" not in b1["report"]
        run1_id = b1["sync_run_id"]

        # 2. dry_run=True 绝不能误清既有 blocked 待审
        r_dry = await client.post(
            "/api/content/markdown",
            json={
                "course_id": str(env["course_id"]),
                "path": "C/C基础.md",
                "content": restructured_v1,
                "dry_run": True,
            },
        )
        assert r_dry.status_code == 200
        list_after_dry = await client.get(f"/api/content/sync-runs/{env['course_id']}")
        assert list_after_dry.status_code == 200
        assert [i["id"] for i in list_after_dry.json()["items"]] == [run1_id]

        # 3. 再次推送新版重构 -> 自动把 run1 置为 superseded，列表只保留最新 1 条
        restructured_v2 = (
            "# 内存与地址体系\n\n重新组织后的指针和地址章节。" * 6
            + "\n\n# 复合类型汇总\n\n统一讲解结构体与联合。" * 6
        )
        r_block2 = await client.post(
            "/api/content/markdown",
            json={"course_id": str(env["course_id"]), "path": "C/C基础.md", "content": restructured_v2},
        )
        assert r_block2.status_code == 409
        run2_id = r_block2.json()["sync_run_id"]
        assert run2_id != run1_id

        r_list = await client.get(f"/api/content/sync-runs/{env['course_id']}")
        assert r_list.status_code == 200
        list_body = r_list.json()
        assert list_body["total"] == 1
        item = list_body["items"][0]
        assert item["id"] == run2_id
        assert item["has_pending_payload"] is True
        assert item["blocker_count"] >= 2
        assert item["affected_problems"] == 1
        assert item["affected_concepts"] == 2

        # 4. 详情接口返回三组结构化明细（章节改动 / 题目影响 / 知识点含主绑定+锚点去重）
        r_detail = await client.get(f"/api/content/sync-runs/{env['course_id']}/{run2_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert len(detail["sections"]) >= 2
        assert len(detail["problems"]) == 1
        assert "struct" in detail["problems"][0]["question"]
        concept_names = {c["name"] for c in detail["concepts"]}
        assert concept_names == {"结构体声明语法", "指针解引用"}

        # 5. 一键确认应用 -> 单事务写入新节点 + IngestionJob + 原待审变 approved
        r_apply = await client.post(f"/api/content/sync-runs/{env['course_id']}/{run2_id}/apply")
        assert r_apply.status_code == 200
        applied = r_apply.json()
        assert applied["status"] == "approved"
        assert applied["nodes_created"] >= 2
        assert applied["applied_run_id"] is not None

        # 重复 apply 必须 409 拒绝
        r_apply_dup = await client.post(f"/api/content/sync-runs/{env['course_id']}/{run2_id}/apply")
        assert r_apply_dup.status_code == 409

        # 待审列表已清空，且数据库中已存在新章节与新 IngestionJob
        r_list_after = await client.get(f"/api/content/sync-runs/{env['course_id']}")
        assert r_list_after.json()["total"] == 0

        async with env["session_factory"]() as db:
            run2 = (
                await db.execute(select(ContentSyncRun).where(ContentSyncRun.id == uuid.UUID(run2_id)))
            ).scalar_one()
            assert run2.status == "approved"
            assert "_pending_payload" not in (run2.report_json or {})

            active_titles = set(
                (
                    await db.execute(
                        select(CourseContentTree.title).where(
                            CourseContentTree.course_id == env["course_id"],
                            CourseContentTree.retired_at.is_(None),
                        )
                    )
                ).scalars().all()
            )
            assert "内存与地址体系" in active_titles
            assert "复合类型汇总" in active_titles

            jobs = list(
                (
                    await db.execute(
                        select(IngestionJob).where(IngestionJob.course_id == env["course_id"])
                    )
                ).scalars().all()
            )
            assert len(jobs) >= 2


@pytest.mark.asyncio
async def test_dismiss_legacy_without_payload_cross_source_blocker_and_permissions(sync_review_env):
    env = sync_review_env
    legacy_run_id = uuid.uuid4()
    split_run_id = uuid.uuid4()

    async with env["session_factory"]() as db:
        # 1. 历史老 blocked 记录（无 _pending_payload）
        db.add(
            ContentSyncRun(
                id=legacy_run_id,
                course_id=env["course_id"],
                source_file="C/legacy.md",
                status="blocked",
                force=False,
                needs_review=True,
                old_count=2,
                new_count=1,
                matched_count=0,
                report_json={
                    "blockers": [
                        {
                            "reason": "unmatched-with-references",
                            "old_node_id": str(uuid.uuid4()),
                            "title": "旧章节",
                            "references": {"problems": 1, "knowledge": 1, "progress": 0, "cards": 0},
                        }
                    ]
                },
            )
        )
        # 2. 包含无 references 键的 cross-source-split-children blocker（验证不报 KeyError 500）
        db.add(
            ContentSyncRun(
                id=split_run_id,
                course_id=env["course_id"],
                source_file="C/split.md",
                status="blocked",
                force=False,
                needs_review=True,
                old_count=3,
                new_count=2,
                matched_count=1,
                report_json={
                    "blockers": [
                        {
                            "reason": "cross-source-split-children",
                            "old_node_id": str(uuid.uuid4()),
                            "old_source_file": "C/origin.md",
                            "title": "被拆分的父章节",
                            "remaining_children": ["子节A", "子节B"],
                        }
                    ]
                },
            )
        )
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        # 列表与详情均正常处理 cross-source-split-children，不 500
        r_list = await client.get(f"/api/content/sync-runs/{env['course_id']}")
        assert r_list.status_code == 200
        by_id = {i["id"]: i for i in r_list.json()["items"]}
        assert by_id[str(legacy_run_id)]["has_pending_payload"] is False
        assert by_id[str(split_run_id)]["blocker_count"] == 1

        r_split_detail = await client.get(f"/api/content/sync-runs/{env['course_id']}/{split_run_id}")
        assert r_split_detail.status_code == 200
        sec = r_split_detail.json()["sections"][0]
        assert sec["reason"] == "cross-source-split-children"
        assert sec["remaining_children"] == ["子节A", "子节B"]

        # 无载荷历史记录 apply 返回 422 清晰提示，dismiss 可正常清理
        r_legacy_apply = await client.post(
            f"/api/content/sync-runs/{env['course_id']}/{legacy_run_id}/apply"
        )
        assert r_legacy_apply.status_code == 422

        r_dismiss = await client.post(
            f"/api/content/sync-runs/{env['course_id']}/{legacy_run_id}/dismiss"
        )
        assert r_dismiss.status_code == 200
        assert r_dismiss.json()["status"] == "dismissed"

        # 已 dismiss 的记录再次 apply 返回 409
        r_after_dismiss = await client.post(
            f"/api/content/sync-runs/{env['course_id']}/{legacy_run_id}/apply"
        )
        assert r_after_dismiss.status_code == 409

        # 跨用户课程访问返回 404
        r_other = await client.get(f"/api/content/sync-runs/{env['other_course_id']}")
        assert r_other.status_code == 404


@pytest.mark.asyncio
async def test_unchanged_push_supersedes_stale_blocked_run(sync_review_env):
    env = sync_review_env
    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
        initial_md = (
            "# 指针基础\n\n指针保存内存地址，解引用通过 * 运算符读取目标值。" * 6
            + "\n\n# 结构体声明\n\n使用 struct 定义复合数据类型，成员通过点运算符访问。" * 6
        )
        await _seed_initial_note_with_refs(client, env)

        # 先推高风险变更产生 blocked
        r_block = await client.post(
            "/api/content/markdown",
            json={
                "course_id": str(env["course_id"]),
                "path": "C/C基础.md",
                "content": "# 完全改名\n\n完全重写的新内容。" * 6,
            },
        )
        assert r_block.status_code == 409

        # 再改回原文推送 -> 命中 unchanged 短路，同时清理残留 blocked
        r_same = await client.post(
            "/api/content/markdown",
            json={"course_id": str(env["course_id"]), "path": "C/C基础.md", "content": initial_md},
        )
        assert r_same.status_code == 200
        assert r_same.json()["status"] == "unchanged"

        r_list = await client.get(f"/api/content/sync-runs/{env['course_id']}")
        assert r_list.json()["total"] == 0
