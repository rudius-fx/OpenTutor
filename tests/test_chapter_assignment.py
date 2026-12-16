"""v0.8.4 动态章节归属与章节变动增量协调专项测试。

覆盖核心契约：
1. 闪卡按知识点动态分章 + ``resolve_card_node_id`` 显式 None 不回退批次元数据 + 单卡编辑章节 + 422 冲突校验；
2. 测试题导入默认 ``assignment_mode="auto"`` 不强绑触发页、复用覆盖核对选最深叶子节点、``check_coverage=False`` 仍可自动分章；
3. 章节变动双铁律（同时覆盖 ``replace_markdown_content_nodes`` 与 ``dispatch_content``）：
   - 铁律 1：未受影响章节、唯一标题无损回挂、人工指定 ``manual`` 章节严格不动（0 候选 0 LLM 早退）；
   - 铁律 2：原先 ``None`` 或原章节被删/改名失效的孤儿题目与闪卡自动寻家并彻底清理悬空死 UUID。
"""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.ingestion import IngestionJob
from models.practice import PracticeProblem
from models.user import User
from services.auth.dependency import get_current_user
from services.content.chapter_assignment import (
    AssignableItem,
    pick_most_specific_node,
    reconcile_course_chapters,
)
from services.ingestion.dispatch import dispatch_content, replace_markdown_content_nodes
from services.spaced_repetition.flashcard_store import resolve_card_node_id, write_flashcard_batch_updates


@pytest_asyncio.fixture
async def chapter_assign_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    owner_id = uuid.uuid4()
    course_id = uuid.uuid4()
    other_course_id = uuid.uuid4()

    parent_c_id = uuid.uuid4()
    leaf_str_id = uuid.uuid4()
    leaf_ptr_id = uuid.uuid4()
    syllabus_id = uuid.uuid4()
    other_course_node_id = uuid.uuid4()

    async with session_factory() as db:
        db.add(User(id=owner_id, email="assign@example.com", name="AssignUser"))
        db.add_all(
            [
                Course(id=course_id, user_id=owner_id, name="C Language"),
                Course(id=other_course_id, user_id=owner_id, name="Other Course"),
            ]
        )
        db.add_all(
            [
                CourseContentTree(
                    id=parent_c_id,
                    course_id=course_id,
                    parent_id=None,
                    title="第1章 C语言核心",
                    content="本章讲解数组、字符串与指针。",
                    level=0,
                    order_index=0,
                    source_file="c_notes.md",
                    content_category="notes",
                ),
                CourseContentTree(
                    id=leaf_str_id,
                    course_id=course_id,
                    parent_id=parent_c_id,
                    title="字符串",
                    content="当一个字符数组的最后一项为 0 或 '\\0' 时，意味着这个字符数组为字符串。string.h 提供 strlen/strcpy。",
                    level=1,
                    order_index=1,
                    source_file="c_notes.md",
                    content_category="notes",
                ),
                CourseContentTree(
                    id=leaf_ptr_id,
                    course_id=course_id,
                    parent_id=parent_c_id,
                    title="指针",
                    content="指针保存变量的内存地址，通过解引用运算符 * 读取目标值。",
                    level=1,
                    order_index=2,
                    source_file="c_notes.md",
                    content_category="notes",
                ),
                CourseContentTree(
                    id=syllabus_id,
                    course_id=course_id,
                    parent_id=None,
                    title="课程考纲与考试安排",
                    content="期末考试涵盖文件操作 fopen 与结构体 struct。",
                    level=0,
                    order_index=3,
                    source_file="syllabus.md",
                    content_category="syllabus",
                ),
                CourseContentTree(
                    id=other_course_node_id,
                    course_id=other_course_id,
                    parent_id=None,
                    title="外课章节",
                    content="其他课程内容",
                    level=0,
                    order_index=0,
                    source_file="other.md",
                    content_category="notes",
                ),
            ]
        )
        await db.commit()

    async def override_get_db():
        async with session_factory() as db:
            yield db

    async def override_current_user():
        return SimpleNamespace(id=owner_id, email="assign@example.com")

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user
    app.state.test_session_factory = session_factory

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "owner_id": owner_id,
            "course_id": course_id,
            "other_course_id": other_course_id,
            "parent_c_id": parent_c_id,
            "leaf_str_id": leaf_str_id,
            "leaf_ptr_id": leaf_ptr_id,
            "syllabus_id": syllabus_id,
            "other_course_node_id": other_course_node_id,
        }

    app.dependency_overrides.clear()
    if hasattr(app.state, "test_session_factory"):
        delattr(app.state, "test_session_factory")
    await engine.dispose()


def test_resolve_card_node_id_explicit_null_never_falls_back_to_batch_metadata():
    batch_node = str(uuid.uuid4())
    card_node = str(uuid.uuid4())
    batch = SimpleNamespace(metadata_={"content_node_id": batch_node})

    assert resolve_card_node_id({"front": "legacy"}, batch) == batch_node
    assert resolve_card_node_id({"front": "explicit none", "content_node_id": None}, batch) is None
    assert resolve_card_node_id({"front": "explicit empty", "content_node_id": "  "}, batch) is None
    assert resolve_card_node_id({"front": "explicit id", "content_node_id": card_node}, batch) == card_node


def test_pick_most_specific_node_prefers_deepest_leaf():
    parent_id = uuid.uuid4()
    leaf_id = uuid.uuid4()
    nodes = [
        SimpleNamespace(id=parent_id, parent_id=None, level=0),
        SimpleNamespace(id=leaf_id, parent_id=parent_id, level=1),
    ]
    assert pick_most_specific_node([str(parent_id), str(leaf_id)], nodes) == leaf_id
    assert pick_most_specific_node([str(parent_id)], nodes) == parent_id
    assert pick_most_specific_node([], nodes) is None


@pytest.mark.asyncio
async def test_flashcard_auto_assignment_unassigned_filter_and_node_edit(chapter_assign_env):
    client = chapter_assign_env["client"]
    cid = chapter_assign_env["course_id"]
    parent_id = chapter_assign_env["parent_c_id"]
    leaf_str_id = chapter_assign_env["leaf_str_id"]
    leaf_ptr_id = chapter_assign_env["leaf_ptr_id"]
    other_node_id = chapter_assign_env["other_course_node_id"]

    # 1. 父子树生成闪卡：按 source_node_ref 分别挂到不同叶子章节
    mock_client = MagicMock()
    mock_client.provider_name = "mock"
    mock_client.chat = AsyncMock(
        return_value=(
            json.dumps(
                [
                    {
                        "front": "C语言字符串结束标志是什么？",
                        "back": "'\\0'",
                        "difficulty": "easy",
                        "knowledge_points": ["字符串"],
                        "source_node_ref": "N2",
                    },
                    {
                        "front": "指针变量保存的是什么？",
                        "back": "变量的内存地址",
                        "difficulty": "medium",
                        "knowledge_points": ["指针"],
                        "source_node_ref": "N3",
                    },
                ],
                ensure_ascii=False,
            ),
            {},
        )
    )
    with (
        patch("routers.flashcards.ensure_llm_ready", new=AsyncMock()),
        patch("services.spaced_repetition.flashcards.get_llm_client", return_value=mock_client),
    ):
        gen_res = await client.post(
            "/api/flashcards/generate",
            json={"course_id": str(cid), "content_node_id": str(parent_id), "count": 2},
        )
    assert gen_res.status_code == 200
    gen_cards = gen_res.json()["cards"]
    assert gen_cards[0]["content_node_id"] == str(leaf_str_id)
    assert gen_cards[1]["content_node_id"] == str(leaf_ptr_id)

    # 2. 保存批次（默认 auto 模式）：保留显式 None，不写 batch.metadata_["content_node_id"]
    save_cards = [
        gen_cards[0],
        gen_cards[1],
        {"front": "动态内存分配 malloc 后需要调用什么？", "back": "free", "difficulty": "medium", "content_node_id": None},
    ]
    save_res = await client.post(
        "/api/flashcards/generated/save",
        json={
            "course_id": str(cid),
            "content_node_id": str(parent_id),
            "cards": save_cards,
        },
    )
    assert save_res.status_code == 200
    batch_id = save_res.json()["batch_id"]

    async with chapter_assign_env["session_factory"]() as db:
        asset = (
            await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == uuid.UUID(batch_id)))
        ).scalar_one()
        assert "content_node_id" not in (asset.metadata_ or {})

    # 3. unassigned_only=true 只返回第 3 张未归属卡；组合 content_node_id 抛 422
    due_unassigned = await client.get(f"/api/flashcards/due/{cid}", params={"unassigned_only": "true"})
    assert due_unassigned.status_code == 200
    assert [c["card_index"] for c in due_unassigned.json()["cards"]] == [2]

    lector_unassigned = await client.get(f"/api/flashcards/lector-order/{cid}", params={"unassigned_only": "true"})
    assert lector_unassigned.status_code == 200
    assert [c["card_index"] for c in lector_unassigned.json()["cards"]] == [2]

    conflict_due = await client.get(
        f"/api/flashcards/due/{cid}",
        params={"content_node_id": str(leaf_str_id), "unassigned_only": "true"},
    )
    assert conflict_due.status_code == 422

    conflict_lector = await client.get(
        f"/api/flashcards/lector-order/{cid}",
        params={"content_node_id": str(leaf_str_id), "unassigned_only": "true"},
    )
    assert conflict_lector.status_code == 422

    # 4. PATCH 单卡编辑章节：合法节点标 manual，跨课节点 422，显式 None 清空标 auto
    patch_bad = await client.patch(
        f"/api/flashcards/cards/{batch_id}/2",
        json={"content_node_id": str(other_node_id)},
    )
    assert patch_bad.status_code == 422

    patch_ok = await client.patch(
        f"/api/flashcards/cards/{batch_id}/2",
        json={"content_node_id": str(leaf_ptr_id)},
    )
    assert patch_ok.status_code == 200
    assert patch_ok.json()["content_node_id"] == str(leaf_ptr_id)
    assert patch_ok.json()["chapter_assignment_source"] == "manual"

    patch_clear = await client.patch(
        f"/api/flashcards/cards/{batch_id}/2",
        json={"content_node_id": None},
    )
    assert patch_clear.status_code == 200
    assert patch_clear.json()["content_node_id"] is None
    assert patch_clear.json()["chapter_assignment_source"] == "auto"


@pytest.mark.asyncio
async def test_quiz_import_auto_assignment_and_unassigned_filter(chapter_assign_env):
    client = chapter_assign_env["client"]
    cid = chapter_assign_env["course_id"]
    parent_id = chapter_assign_env["parent_c_id"]
    leaf_str_id = chapter_assign_env["leaf_str_id"]
    leaf_ptr_id = chapter_assign_env["leaf_ptr_id"]

    # 离线兜底模式（Mock client）：从“指针”章节页触发导入 2 题（1 题考字符串，1 题考未讲过的 fopen）
    mock_client = MagicMock()
    mock_client.provider_name = "mock"

    with (
        patch("services.practice.note_coverage.get_llm_client", return_value=mock_client),
        patch("services.content.chapter_assignment.get_llm_client", return_value=mock_client),
    ):
        res = await client.post(
            "/api/quiz/import",
            json={
                "course_id": str(cid),
                "content_node_id": str(leaf_ptr_id),
                "assignment_mode": "auto",
                "check_coverage": True,
                "items": [
                    {
                        "question": "C语言中字符串末尾自动添加的结束标志字符是什么？",
                        "question_type": "fill_blank",
                        "correct_answer": "'\\0'",
                        "knowledge_points": ["字符串结束符"],
                    },
                    {
                        "question": "打开二进制文件应使用哪个标准库函数？",
                        "question_type": "fill_blank",
                        "correct_answer": "fopen",
                        "knowledge_points": ["文件操作"],
                    },
                ],
            },
        )
    assert res.status_code == 200
    body = res.json()
    assert body["created_count"] == 2
    by_q = {p["question"]: p for p in body["problems"]}
    # 字符串题动态归位到最深叶子节点《字符串》（而不是触发页《指针》！）
    assert by_q["C语言中字符串末尾自动添加的结束标志字符是什么？"]["content_node_id"] == str(leaf_str_id)
    # 笔记未讲到的文件操作题（尽管考纲提过 fopen，但排除 INFO_CATEGORIES）保持 None
    assert by_q["打开二进制文件应使用哪个标准库函数？"]["content_node_id"] is None

    # check_coverage=False + assignment_mode="auto" 同样加载知识节点完成动态归属
    with patch("services.content.chapter_assignment.get_llm_client", return_value=mock_client):
        res_nocov = await client.post(
            "/api/quiz/import",
            json={
                "course_id": str(cid),
                "content_node_id": str(parent_id),
                "assignment_mode": "auto",
                "check_coverage": False,
                "items": [
                    {
                        "question": "指针变量通过什么运算符解引用读取目标值？",
                        "question_type": "fill_blank",
                        "correct_answer": "*",
                        "knowledge_points": ["指针"],
                    }
                ],
            },
        )
    assert res_nocov.status_code == 200
    assert res_nocov.json()["problems"][0]["content_node_id"] == str(leaf_ptr_id)

    # unassigned_only 筛选只返回文件操作题；组合 content_node_id 抛 422
    unassigned_res = await client.get(f"/api/quiz/{cid}", params={"unassigned_only": "true"})
    assert unassigned_res.status_code == 200
    assert len(unassigned_res.json()) == 1
    assert "二进制文件" in unassigned_res.json()[0]["question"]

    conflict_res = await client.get(
        f"/api/quiz/{cid}",
        params={"content_node_id": str(leaf_str_id), "unassigned_only": "true"},
    )
    assert conflict_res.status_code == 422


@pytest.mark.asyncio
async def test_chapter_change_two_iron_laws_markdown_and_dispatch(chapter_assign_env):
    client = chapter_assign_env["client"]
    cid = chapter_assign_env["course_id"]
    owner_id = chapter_assign_env["owner_id"]
    leaf_str_id = chapter_assign_env["leaf_str_id"]
    leaf_ptr_id = chapter_assign_env["leaf_ptr_id"]

    mock_client = MagicMock()
    mock_client.provider_name = "mock"

    p_str_id = uuid.uuid4()
    p_ptr_manual_id = uuid.uuid4()
    p_unassigned_id = uuid.uuid4()
    p_still_unmatched_id = uuid.uuid4()
    batch_id = uuid.uuid4()

    async with chapter_assign_env["session_factory"]() as db:
        db.add_all(
            [
                PracticeProblem(
                    id=p_str_id,
                    course_id=cid,
                    content_node_id=leaf_str_id,
                    question_type="fill_blank",
                    question="字符串结束符是什么？",
                    correct_answer="'\\0'",
                    knowledge_points=["字符串"],
                    source="imported",
                    locked=True,
                    problem_metadata={"chapter_assignment_source": "auto"},
                    order_index=1,
                ),
                PracticeProblem(
                    id=p_ptr_manual_id,
                    course_id=cid,
                    content_node_id=leaf_ptr_id,
                    question_type="fill_blank",
                    question="人工绑定到指针章节的综合题",
                    correct_answer="*",
                    knowledge_points=["指针"],
                    source="imported",
                    locked=True,
                    problem_metadata={"chapter_assignment_source": "manual"},
                    order_index=2,
                ),
                PracticeProblem(
                    id=p_unassigned_id,
                    course_id=cid,
                    content_node_id=None,
                    question_type="fill_blank",
                    question="结构体 struct 成员访问运算符是什么？",
                    correct_answer=".",
                    knowledge_points=["结构体"],
                    source="imported",
                    locked=True,
                    problem_metadata={"chapter_assignment_source": "auto"},
                    order_index=3,
                ),
                PracticeProblem(
                    id=p_still_unmatched_id,
                    course_id=cid,
                    content_node_id=None,
                    question_type="fill_blank",
                    question="量子纠缠的贝尔不等式是什么？",
                    correct_answer="CHSH",
                    knowledge_points=["量子力学"],
                    source="imported",
                    locked=True,
                    problem_metadata={"chapter_assignment_source": "auto"},
                    order_index=4,
                ),
                GeneratedAsset(
                    id=uuid.uuid4(),
                    batch_id=batch_id,
                    user_id=owner_id,
                    course_id=cid,
                    asset_type="flashcards",
                    title="C Cards",
                    content={
                        "cards": [
                            {
                                "id": str(uuid.uuid4()),
                                "front": "字符串末尾标志",
                                "back": "'\\0'",
                                "knowledge_points": ["字符串"],
                                "content_node_id": str(leaf_str_id),
                                "chapter_assignment_source": "auto",
                            },
                            {
                                "id": str(uuid.uuid4()),
                                "front": "结构体 struct 如何定义？",
                                "back": "struct Name { ... };",
                                "knowledge_points": ["结构体"],
                                "content_node_id": None,
                                "chapter_assignment_source": "auto",
                            },
                            {
                                "id": str(uuid.uuid4()),
                                "front": "将被改名章节的指针旧卡",
                                "back": "解引用 *",
                                "knowledge_points": ["指针"],
                                # 刻意缺失单卡键，继承旧 batch.metadata_["content_node_id"]
                            },
                        ]
                    },
                    metadata_={"count": 3, "content_node_id": str(leaf_ptr_id)},
                    is_archived=False,
                ),
            ]
        )
        await db.commit()

        # 路径 A：replace_markdown_content_nodes 覆写 c_notes.md（M1a 身份稳定 Upsert + 门禁）：
        # - 《字符串》同名保留 → 原地更新保留原 ID，题目与闪卡绑定不动
        # - 《指针》改名为《指针与地址》且正文重写 → 不带 force 触发门禁阻断；带 force=True 后旧节点软退役
        # - 新增《结构体》章节 → 后续 reconcile 自动识别指向软退役节点的孤儿与原未归属题/卡并归位
        from services.ingestion.dispatch import SyncGateBlockedError

        updated_md = (
            "# 第1章 C语言核心\n\n"
            "## 字符串\n字符数组末尾为 '\\0' 构成字符串。\n\n"
            "## 指针与地址\n指针保存变量的内存地址，通过解引用 * 访问。\n\n"
            "## 结构体\n使用 struct 关键字定义结构体，用 . 访问成员。\n"
        )
        with pytest.raises(SyncGateBlockedError):
            await replace_markdown_content_nodes(
                db,
                course_id=cid,
                source_file="c_notes.md",
                normalized_content=updated_md,
                archive_old_problems=False,
            )

        rep = await replace_markdown_content_nodes(
            db,
            course_id=cid,
            source_file="c_notes.md",
            normalized_content=updated_md,
            archive_old_problems=False,
            force=True,
        )
        await db.commit()

        assert rep["nodes_updated"] >= 2
        assert rep["nodes_retired"] == 1

        new_nodes = (
            await db.execute(
                select(CourseContentTree).where(
                    CourseContentTree.course_id == cid,
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).scalars().all()
        by_title = {n.title: n.id for n in new_nodes}
        new_str_id = by_title["字符串"]
        new_ptr_id = by_title["指针与地址"]
        new_struct_id = by_title["结构体"]

        # 同名《字符串》原地保留原 ID；旧《指针》已软退役，后续 reconcile 会自动将其题目/闪卡归位到新章节
        assert new_str_id == leaf_str_id
        retired_ptr = await db.get(CourseContentTree, leaf_ptr_id)
        assert retired_ptr is not None and retired_ptr.retired_at is not None
        p_str = await db.get(PracticeProblem, p_str_id)
        assert p_str.content_node_id == new_str_id

    # 调用 API 手动触发 reconcile-chapters（铁律 1+2 验证）
    with patch("services.content.chapter_assignment.get_llm_client", return_value=mock_client):
        rec_res = await client.post(
            f"/api/quiz/{cid}/reconcile-chapters",
            json={"mode": "unassigned_only", "use_llm": True},
        )
    assert rec_res.status_code == 200
    rec_body = rec_res.json()
    assert rec_body["problems_unchanged"] == 1  # p_str 未受影响严格不动
    assert rec_body["problems_assigned"] == 2  # p_ptr + p_unassigned(结构体) 自动归位
    assert rec_body["problems_still_unassigned"] == 1  # 量子力学题保持 None
    assert rec_body["flashcards_unchanged"] == 1  # 字符串卡严格不动
    assert rec_body["flashcards_assigned"] == 2  # 结构体卡 + 指针卡自动归位

    async with chapter_assign_env["session_factory"]() as db:
        assert (await db.get(PracticeProblem, p_str_id)).content_node_id == new_str_id
        assert (await db.get(PracticeProblem, p_ptr_manual_id)).content_node_id == new_ptr_id
        assert (await db.get(PracticeProblem, p_unassigned_id)).content_node_id == new_struct_id
        assert (await db.get(PracticeProblem, p_still_unmatched_id)).content_node_id is None

        asset = (await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == batch_id))).scalar_one()
        assert asset.content["cards"][0]["content_node_id"] == str(new_str_id)
        assert asset.content["cards"][1]["content_node_id"] == str(new_struct_id)
        assert asset.content["cards"][2]["content_node_id"] == str(new_ptr_id)

        # 0 候选早退验证：把剩余唯一未归属题归档后，再次 reconcile 必须 0 LLM 调用
        (await db.get(PracticeProblem, p_still_unmatched_id)).is_archived = True
        await db.commit()

        with patch("services.content.chapter_assignment.match_items_to_chapters", new=AsyncMock()) as spy_match:
            zero_report = await reconcile_course_chapters(db, cid, user_id=owner_id, mode="unassigned_only")
            assert spy_match.await_count == 0
            assert zero_report["problems_unchanged"] == 3
            assert zero_report["flashcards_unchanged"] == 3

        # 路径 B：dispatch_content 同源覆写同样保留唯一标题回挂且不残留悬空死 UUID
        job = IngestionJob(
            id=uuid.uuid4(),
            user_id=owner_id,
            course_id=cid,
            source_type="file",
            original_filename="c_notes.md",
            content_category="notes",
            extracted_markdown=(
                "# 第1章 C语言核心\n\n"
                "## 字符串\n字符数组末尾为 '\\0'。\n\n"
                "## 结构体\n使用 struct 关键字。\n"
            ),
        )
        db.add(job)
        with patch("services.agent.background_runtime.track_background_task"):
            await dispatch_content(db, job)
        await db.commit()

        refreshed_nodes = (
            await db.execute(
                select(CourseContentTree).where(
                    CourseContentTree.course_id == cid,
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).scalars().all()
        refreshed_by_title = {n.title: n.id for n in refreshed_nodes}
        assert refreshed_by_title["字符串"] == new_str_id
        assert refreshed_by_title["结构体"] == new_struct_id
        assert "指针与地址" not in refreshed_by_title
        assert (await db.get(PracticeProblem, p_str_id)).content_node_id == new_str_id
        assert (await db.get(PracticeProblem, p_unassigned_id)).content_node_id == new_struct_id
        # 《指针与地址》在本次 dispatch 中被软退役（不硬删），其引用可恢复且不再出现在活跃树中
        retired_ptr2 = await db.get(CourseContentTree, new_ptr_id)
        assert retired_ptr2 is not None and retired_ptr2.retired_at is not None
        assert (await db.get(PracticeProblem, p_ptr_manual_id)).content_node_id == new_ptr_id
        asset2 = (await db.execute(select(GeneratedAsset).where(GeneratedAsset.batch_id == batch_id))).scalar_one()
        assert asset2.content["cards"][0]["content_node_id"] == str(new_str_id)
        assert asset2.content["cards"][1]["content_node_id"] == str(new_struct_id)
