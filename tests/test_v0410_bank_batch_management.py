"""v0.41.0 题库页完整批量管理与定向章节匹配后端测试。"""

from __future__ import annotations

from datetime import datetime, timezone
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.exceptions import ValidationError
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.user import User
from services.auth.dependency import get_current_user
from services.content.chapter_assignment import reconcile_course_chapters


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def seed_data(db_session: AsyncSession):
    owner = User(id=uuid.uuid4(), email="owner@example.com", name="Owner")
    other = User(id=uuid.uuid4(), email="other@example.com", name="Other")
    course = Course(id=uuid.uuid4(), user_id=owner.id, name="Computer Networks")
    other_course = Course(id=uuid.uuid4(), user_id=other.id, name="Other Course")

    ch1 = CourseContentTree(
        id=uuid.uuid4(),
        course_id=course.id,
        title="第1章 物理层",
        content="物理层调制解调与香农公式",
        level=1,
        order_index=0,
    )
    ch2 = CourseContentTree(
        id=uuid.uuid4(),
        course_id=course.id,
        title="第2章 网络层",
        content="IP 路由协议、子网掩码与 CIDR",
        level=1,
        order_index=1,
    )
    retired_ch = CourseContentTree(
        id=uuid.uuid4(),
        course_id=course.id,
        title="已删除旧章节",
        content="旧内容",
        level=1,
        order_index=2,
        retired_at=datetime.now(timezone.utc),
    )
    other_ch = CourseContentTree(
        id=uuid.uuid4(),
        course_id=other_course.id,
        title="别课章节",
        content="别课内容",
        level=1,
        order_index=0,
    )

    p1 = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=None,
        question="香农公式计算最大信道容量？",
        question_type="short_answer",
        correct_answer="C = B log2(1 + S/N)",
        explanation="香农定理",
        source="imported",
        source_owner="ai",
        problem_metadata={"source_priority": "exercise"},
        order_index=0,
    )
    p2 = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=ch1.id,
        question="IPv4 子网掩码划分子网数量？",
        question_type="short_answer",
        correct_answer="2^n",
        explanation="CIDR 划分",
        source="imported",
        problem_metadata={"source_priority": "exercise", "chapter_assignment_source": "manual"},
        order_index=1,
    )
    p_orphan = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=retired_ch.id,
        question="孤儿题目：关联已退役章节",
        question_type="tf",
        correct_answer="True",
        explanation="孤儿说明",
        source="imported",
        problem_metadata={"source_priority": "exercise"},
        order_index=2,
    )
    p_archived = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=None,
        question="已归档题目",
        question_type="tf",
        correct_answer="True",
        source="imported",
        is_archived=True,
        order_index=3,
    )
    p_diag = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=None,
        question="诊断题",
        question_type="tf",
        correct_answer="True",
        source="imported",
        is_diagnostic=True,
        order_index=4,
    )
    p_other = PracticeProblem(
        id=uuid.uuid4(),
        course_id=other_course.id,
        content_node_id=other_ch.id,
        question="其他课程题目",
        question_type="tf",
        correct_answer="True",
        source="imported",
        order_index=0,
    )

    flashcard_batch = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=owner.id,
        course_id=course.id,
        asset_type="flashcards",
        batch_id=uuid.uuid4(),
        title="未归属闪卡",
        content={
            "cards": [
                {
                    "front": "香农公式",
                    "back": "C = B log2(1+S/N)",
                    "content_node_id": None,
                }
            ]
        },
        metadata_={},
        is_archived=False,
    )

    db_session.add_all(
        [
            owner,
            other,
            course,
            other_course,
            ch1,
            ch2,
            retired_ch,
            other_ch,
            p1,
            p2,
            p_orphan,
            p_archived,
            p_diag,
            p_other,
            flashcard_batch,
        ]
    )
    await db_session.commit()
    return {
        "owner": owner,
        "other": other,
        "course": course,
        "other_course": other_course,
        "ch1": ch1,
        "ch2": ch2,
        "retired_ch": retired_ch,
        "other_ch": other_ch,
        "p1": p1,
        "p2": p2,
        "p_orphan": p_orphan,
        "p_archived": p_archived,
        "p_diag": p_diag,
        "p_other": p_other,
        "flashcard_batch": flashcard_batch,
    }


def _make_client(db_session: AsyncSession, user: User):
    async def _override_db():
        yield db_session

    async def _override_user():
        return user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_batch_update_chapter_priority_label_and_clear(db_session: AsyncSession, seed_data):
    owner = seed_data["owner"]
    course = seed_data["course"]
    ch1 = seed_data["ch1"]
    p1 = seed_data["p1"]
    p2 = seed_data["p2"]
    p_archived = seed_data["p_archived"]
    p_diag = seed_data["p_diag"]
    p_other = seed_data["p_other"]

    try:
        async with _make_client(db_session, owner) as client:
            # 1. 组合更新：移章节 + 改优先级 + 打标签 + 重复 ID + 跳过跨课/归档/诊断题
            resp = await client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={
                    "problem_ids": [
                        str(p1.id),
                        str(p1.id),  # 重复 UUID 不应计入 skipped_count
                        str(p2.id),
                        str(p_archived.id),
                        str(p_diag.id),
                        str(p_other.id),
                    ],
                    "content_node_id": str(ch1.id),
                    "source_priority": "past_exam",
                    "source_label": "  2026期末真题  ",
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["updated_count"] == 2
            assert data["updated_ids"] == [str(p1.id), str(p2.id)]
            assert data["skipped_count"] == 3

            await db_session.refresh(p1)
            await db_session.refresh(p2)
            await db_session.refresh(course)
            assert p1.content_node_id == ch1.id
            assert p1.problem_metadata["chapter_assignment_source"] == "manual"
            assert p1.problem_metadata["source_priority"] == "past_exam"
            assert p1.problem_metadata["source_label"] == "2026期末真题"
            assert p1.source_owner == "ai+user_edited"
            assert "2026期末真题" in (course.metadata_ or {}).get("source_labels", [])

            # 2. 显式清空章节与出处标签，不传 source_priority 时保持原值
            resp_clear = await client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={
                    "problem_ids": [str(p1.id)],
                    "content_node_id": None,
                    "source_label": None,
                },
            )
            assert resp_clear.status_code == 200
            assert resp_clear.json()["updated_count"] == 1
            await db_session.refresh(p1)
            assert p1.content_node_id is None
            assert p1.problem_metadata["chapter_assignment_source"] == "auto"
            assert "source_label" not in p1.problem_metadata
            assert p1.problem_metadata["source_priority"] == "past_exam"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_batch_update_validation_and_access_control(db_session: AsyncSession, seed_data):
    owner = seed_data["owner"]
    other = seed_data["other"]
    course = seed_data["course"]
    retired_ch = seed_data["retired_ch"]
    other_ch = seed_data["other_ch"]
    p1 = seed_data["p1"]

    try:
        async with _make_client(db_session, owner) as client:
            # 未传任何可更新字段 → 422
            r1 = await client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={"problem_ids": [str(p1.id)]},
            )
            assert r1.status_code == 422

            # 显式置 source_priority=None → 422
            r2 = await client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={"problem_ids": [str(p1.id)], "source_priority": None},
            )
            assert r2.status_code == 422

            # 跨课章节 → 422
            r3 = await client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={"problem_ids": [str(p1.id)], "content_node_id": str(other_ch.id)},
            )
            assert r3.status_code == 422

            # 已退役章节 → 422
            r4 = await client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={"problem_ids": [str(p1.id)], "content_node_id": str(retired_ch.id)},
            )
            assert r4.status_code == 422

        # 非课程所有者（含访客）→ 404
        async with _make_client(db_session, other) as other_client:
            r5 = await other_client.post(
                f"/api/question-bank/{course.id}/batch-update",
                json={"problem_ids": [str(p1.id)], "source_priority": "mock"},
            )
            assert r5.status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_question_bank_unassigned_chapter_only_and_retired_title(
    db_session: AsyncSession, seed_data
):
    owner = seed_data["owner"]
    course = seed_data["course"]
    ch1 = seed_data["ch1"]
    p1 = seed_data["p1"]
    p2 = seed_data["p2"]
    p_orphan = seed_data["p_orphan"]

    # 同时建立一门 0 活跃章节课程，验证空子查询场景
    empty_course = Course(id=uuid.uuid4(), user_id=owner.id, name="No Chapters Yet")
    p_empty = PracticeProblem(
        id=uuid.uuid4(),
        course_id=empty_course.id,
        content_node_id=None,
        question="无章节课程题目",
        question_type="tf",
        correct_answer="True",
        source="imported",
        order_index=0,
    )
    db_session.add_all([empty_course, p_empty])
    await db_session.commit()

    try:
        async with _make_client(db_session, owner) as client:
            # 未归属章节筛选：应返回 p1（NULL）与 p_orphan（已退役节点），排除 p2（有效 ch1）
            resp = await client.get(
                f"/api/question-bank/{course.id}",
                params={"unassigned_chapter_only": "true"},
            )
            assert resp.status_code == 200
            items = resp.json()["items"]
            returned_ids = {item["id"] for item in items}
            assert returned_ids == {str(p1.id), str(p_orphan.id)}
            assert str(p2.id) not in returned_ids
            # 孤儿题的 chapter_title 必须为 None，不泄露已退役章节名
            orphan_item = next(item for item in items if item["id"] == str(p_orphan.id))
            assert orphan_item["chapter_title"] is None

            # 与 content_node_id 互斥 → 422
            resp_conflict = await client.get(
                f"/api/question-bank/{course.id}",
                params={"unassigned_chapter_only": "true", "content_node_id": str(ch1.id)},
            )
            assert resp_conflict.status_code == 422

            # 0 活跃章节课程 → 返回全部题目
            resp_empty = await client.get(
                f"/api/question-bank/{empty_course.id}",
                params={"unassigned_chapter_only": "true"},
            )
            assert resp_empty.status_code == 200
            assert [item["id"] for item in resp_empty.json()["items"]] == [str(p_empty.id)]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reconcile_chapters_targeted_problem_ids_and_guards(
    db_session: AsyncSession, seed_data, monkeypatch
):
    owner = seed_data["owner"]
    course = seed_data["course"]
    ch1 = seed_data["ch1"]
    ch2 = seed_data["ch2"]
    p1 = seed_data["p1"]
    p2 = seed_data["p2"]
    p_orphan = seed_data["p_orphan"]
    flashcard_batch = seed_data["flashcard_batch"]

    # 1. 服务层防线：无 problem_ids 时不允许 override_manual=True
    with pytest.raises(ValidationError):
        await reconcile_course_chapters(
            db_session,
            course.id,
            user_id=owner.id,
            mode="reclassify_auto",
            use_llm=False,
            override_manual=True,
        )

    async def _fake_match(items, nodes, *, use_llm=True):
        out = {}
        for item in items:
            if item.item_id == f"p:{p2.id}":
                out[item.item_id] = ch2.id
        return out

    monkeypatch.setattr(
        "services.content.chapter_assignment.match_items_to_chapters",
        _fake_match,
    )

    try:
        async with _make_client(db_session, owner) as client:
            # 2. API Schema 防线：override_manual=True 且无 problem_ids → 422
            bad = await client.post(
                f"/api/quiz/{course.id}/reconcile-chapters",
                json={"mode": "reclassify_auto", "override_manual": True},
            )
            assert bad.status_code == 422

            # 3. 定向仅选 p2（原本 manual 在 ch1）与 p_orphan（孤儿节点）
            #    期望：p2 改归 ch2；p_orphan 未命中被清为 None；未选中的 p1 与闪卡完全不动
            ok = await client.post(
                f"/api/quiz/{course.id}/reconcile-chapters",
                json={
                    "mode": "reclassify_auto",
                    "use_llm": False,
                    "problem_ids": [str(p2.id), str(p_orphan.id)],
                    "override_manual": True,
                },
            )
            assert ok.status_code == 200
            report = ok.json()
            assert report["problems_assigned"] == 1
            assert report["problems_still_unassigned"] == 1
            assert report["problems_unchanged"] == 0
            assert report["flashcards_assigned"] == 0
            assert report["flashcards_unchanged"] == 0

            await db_session.refresh(p1)
            await db_session.refresh(p2)
            await db_session.refresh(p_orphan)
            await db_session.refresh(flashcard_batch)
            assert p2.content_node_id == ch2.id
            assert p2.problem_metadata["chapter_assignment_source"] == "auto"
            assert p_orphan.content_node_id is None
            assert p1.content_node_id is None  # 未选中，不动
            assert flashcard_batch.content["cards"][0]["content_node_id"] is None  # 跳过闪卡

            # 4. 定向未命中保护：对已有有效章节的 p2（现为 ch2）再次定向匹配但返回空 dict，应保留 ch2 不被清空
            async def _fake_empty_match(items, nodes, *, use_llm=True):
                return {}

            monkeypatch.setattr(
                "services.content.chapter_assignment.match_items_to_chapters",
                _fake_empty_match,
            )
            keep = await client.post(
                f"/api/quiz/{course.id}/reconcile-chapters",
                json={
                    "mode": "reclassify_auto",
                    "use_llm": False,
                    "problem_ids": [str(p2.id)],
                    "override_manual": True,
                },
            )
            assert keep.status_code == 200
            keep_report = keep.json()
            assert keep_report["problems_assigned"] == 0
            assert keep_report["problems_unchanged"] == 1
            assert keep_report["problems_still_unassigned"] == 0
            await db_session.refresh(p2)
            assert p2.content_node_id == ch2.id
    finally:
        app.dependency_overrides.clear()
