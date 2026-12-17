"""M1b 端到端与边界测试：多锚点、原文锚点校验、离线增量抽取、D7 改名/多源合并/删除、sync_gate 联动。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from libs.exceptions import AppError
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptAnchor, ConceptMastery, KnowledgeEdge, KnowledgeNode
from models.practice import PracticeProblem
from models.user import User
from routers import concepts as concepts_router
from services.auth.dependency import get_current_user
from services.ingestion.identity_match import content_fingerprint, new_identity_key
from services.ingestion.sync_gate import inventory_references
from services.knowledge.concept_extractor import (
    canonicalize_concept_name,
    extract_course_concepts_incremental,
    verify_source_anchor,
)


class _StubLLM:
    def __init__(self, responses: dict[str, list[dict]]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    async def extract(self, _system: str, prompt: str):
        for title, items in self.responses.items():
            if f"章节标题：{title}" in prompt:
                self.calls.append(title)
                return json.dumps(items, ensure_ascii=False), {}
        self.calls.append("UNKNOWN")
        return "[]", {}


@pytest_asyncio.fixture
async def m1b_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as seed_db:
        user = User(id=uuid.uuid4(), name="M1b Owner", email="m1b@example.com")
        seed_db.add(user)
        await seed_db.flush()
        course = Course(id=uuid.uuid4(), user_id=user.id, name="C 语言与数据结构")
        seed_db.add(course)
        await seed_db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_req, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    app.include_router(concepts_router.router, prefix="/api/courses")

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        async with factory() as session:
            return (await session.execute(select(User).where(User.id == user.id))).scalar_one()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, factory, user, course

    await engine.dispose()


def test_verify_source_anchor_nfkc_case_and_rejection():
    source = "The ﬁrst-order Chain Rule states that d/dx f(g(x)) = f'(g(x))g'(x). 指针保存变量的内存地址。"

    # 1. 精确命中
    assert verify_source_anchor("指针保存变量的内存地址", source) == "指针保存变量的内存地址"

    # 2. NFKC 变长字符（ﬁ -> fi）+ 大小写差异，必须精确切出原始子串
    matched = verify_source_anchor("first-order chain rule", source)
    assert matched == "ﬁrst-order Chain Rule"

    # 3. 锚点改写未命中时，兜底回退到包含概念名的原句
    fallback = verify_source_anchor("完全改写过的句子", source, concept_name="指针")
    assert fallback is not None and "指针保存变量的内存地址" in fallback

    # 4. 单字符概念名不得随机命中
    assert verify_source_anchor("不存在的锚点", source, concept_name="f") is None

    # 5. 幻觉锚点且概念名也不在原文中 → 拒收
    assert verify_source_anchor("量子力学薛定谔方程", source, concept_name="量子纠缠") is None


@pytest.mark.asyncio
async def test_incremental_extraction_multi_anchor_skip_prune_truncation_and_dry_run(m1b_env):
    _client, factory, _user, course = m1b_env
    text_ch1 = (
        "指针是 C 语言中最核心的概念，指针变量保存的是另一个变量的内存地址，通过解引用运算符 * 可以访问目标值。"
        "此外数组名在表达式中通常会退化为首元素指针。"
        "理解指针与数组之间的关系、空指针检查、指针算术运算以及函数参数按地址传递，是掌握 C 语言内存模型与底层编程的关键基础。"
        "在实际编写程序时，还需要注意区分指向常量的指针与常量指针，避免野指针和悬空指针引发未定义行为。"
        "同时在多维数组传参和字符串遍历场景中，灵活结合指针偏移与下标访问能够显著提升代码的可读性与执行效率。"
        "在结构体和动态内存管理章节中，指针更是串联复杂数据结构的核心桥梁，建议结合内存示意图反复练习解引用与取地址操作，"
        "确保对每一级间接寻址、类型转换规则以及数组退化触发条件都能做出准确判断，避免常见的越界访问和类型不匹配编译警告。"
        "进一步在函数指针回调、缓冲区读写和链表节点操作中，正确区分指针自身的值与指向目标的值尤为重要，这也是考试与工程面试的高频考点。"
        "最后还需要熟悉 sizeof 运算符作用于数组名与指针变量时的本质差异，以及 const 修饰符在不同位置对读写权限的精确限制，避免误改只读内存区域。"
    )
    text_ch2 = (
        "链表节点之间通过指针串联，结构体中的 next 指针指向下一个节点，从而实现动态内存分配与 O(1) 插入删除操作。"
        "与定长数组相比，链表在运行期按需调用 malloc 申请节点空间并在删除时及时 free 释放，能够灵活应对长度变化的数据集合，"
        "但在随机访问时需要从头节点顺序遍历，且每个节点需要额外存储指针域并维护头尾边界条件，避免断链、悬空指针或内存泄漏问题，在工程中常配合哨兵节点简化边界处理。"
    )

    async with factory() as db:
        ch1 = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="第1章 指针基础",
            content=text_ch1,
            level=1,
            order_index=0,
            source_file="c1.md",
            source_type="markdown",
            content_category="notes",
            identity_key=new_identity_key(),
            content_sha=None,  # 刻意留 None，验证不会因 None == None 被跳过
        )
        ch2 = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            title="第2章 链表",
            content=text_ch2,
            level=1,
            order_index=1,
            source_file="c2.md",
            source_type="markdown",
            content_category="notes",
            identity_key=new_identity_key(),
            content_sha=content_fingerprint(text_ch2),
        )
        db.add_all([ch1, ch2])
        await db.commit()
        ch1_id, ch2_id = ch1.id, ch2.id

    stub = _StubLLM(
        {
            "第1章 指针基础": [
                {
                    "name": "指针",
                    "description": "保存变量内存地址的变量",
                    "source_anchor": "指针变量保存的是另一个变量的内存地址",
                    "bloom_level": "understand",
                    "prerequisites": [],
                    "related": ["数组退化"],
                },
                {
                    "name": "数组退化",
                    "description": "数组名在表达式中退化为首元素指针",
                    "source_anchor": "数组名在表达式中通常会退化为首元素指针",
                    "bloom_level": "understand",
                    "prerequisites": ["指针"],
                    "related": [],
                },
                {
                    "name": "幻觉概念",
                    "description": "原文中完全不存在",
                    "source_anchor": "这是编造的句子",
                    "bloom_level": "remember",
                },
            ],
            "第2章 链表": [
                {
                    "name": "指针",
                    "description": "用于串联链表节点",
                    "source_anchor": "链表节点之间通过指针串联",
                    "bloom_level": "apply",
                },
                {
                    "name": "动态内存分配",
                    "description": "链表支持按需申请节点空间",
                    "source_anchor": "从而实现动态内存分配与 O(1) 插入删除操作",
                    "bloom_level": "apply",
                    "prerequisites": ["指针"],
                },
            ],
        }
    )

    # 1. dry_run 预览：不落库
    async with factory() as db:
        dry_res = await extract_course_concepts_incremental(
            db, course_id=course.id, dry_run=True, llm_client=stub
        )
        assert dry_res["dry_run"] is True
        assert dry_res["concepts_created"] == 3
        assert dry_res["concepts_reused"] == 1
        assert dry_res["anchor_verification_failures"] == 1
        kn_count = len((await db.execute(select(KnowledgeNode))).scalars().all())
        assert kn_count == 0

    # 2. 预算截断（max_concepts_per_run=1）：被截断节点不得写入 concept_extracted_sha
    stub.calls.clear()
    async with factory() as db:
        trunc_res = await extract_course_concepts_incremental(
            db, course_id=course.id, max_concepts_per_run=1, llm_client=stub
        )
        await db.commit()
        assert trunc_res["truncated_by_budget"] is True
        assert trunc_res["concepts_created"] == 1
        ch1_after = await db.get(CourseContentTree, ch1_id)
        assert (ch1_after.metadata_ or {}).get("concept_extracted_sha") is None

    # 3. 正式全量抽取：补齐剩余概念 + “指针”跨两章复用 1 个 KnowledgeNode + 2 条 ConceptAnchor
    stub.calls.clear()
    async with factory() as db:
        res = await extract_course_concepts_incremental(db, course_id=course.id, llm_client=stub)
        await db.commit()
        assert res["nodes_extracted"] == 2
        assert res["concepts_created"] == 2  # 数组退化 + 动态内存分配（指针已存在）
        assert res["anchors_created"] >= 3

        ptr_node = (
            await db.execute(
                select(KnowledgeNode).where(
                    KnowledgeNode.course_id == course.id,
                    KnowledgeNode.canonical_name == "指针",
                )
            )
        ).scalar_one()
        ptr_anchors = (
            await db.execute(
                select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id == ptr_node.id)
            )
        ).scalars().all()
        assert {a.content_node_id for a in ptr_anchors} == {ch1_id, ch2_id}

        # sync_gate 必须保护非主锚点章节 ch2
        refs = await inventory_references(db, course_id=course.id, node_ids=[str(ch2_id)])
        assert refs[str(ch2_id)].knowledge >= 1

    # 4. 再次增量运行：两节均未改动，0 LLM 调用
    stub.calls.clear()
    async with factory() as db:
        skip_res = await extract_course_concepts_incremental(db, course_id=course.id, llm_client=stub)
        assert skip_res["nodes_skipped_unchanged"] == 2
        assert skip_res["nodes_extracted"] == 0
        assert stub.calls == []

    # 5. 修改第1章正文并更新 content_sha（删掉“数组退化”），重抽仅处理第1章且清理陈旧锚点
    new_text_ch1 = "指针是 C 语言中最核心的概念，指针变量保存的是另一个变量的内存地址，通过解引用运算符 * 可以访问目标值，现已移除数组退化段落。"
    async with factory() as db:
        ch1_row = await db.get(CourseContentTree, ch1_id)
        ch1_row.content = new_text_ch1
        ch1_row.content_sha = content_fingerprint(new_text_ch1)
        await db.commit()

    stub_v2 = _StubLLM(
        {
            "第1章 指针基础": [
                {
                    "name": "指针",
                    "description": "保存变量内存地址",
                    "source_anchor": "指针变量保存的是另一个变量的内存地址",
                    "bloom_level": "understand",
                }
            ]
        }
    )
    async with factory() as db:
        re_res = await extract_course_concepts_incremental(db, course_id=course.id, llm_client=stub_v2)
        await db.commit()
        assert re_res["nodes_extracted"] == 1
        assert re_res["nodes_skipped_unchanged"] == 1
        assert re_res["anchors_pruned"] == 1  # “数组退化”在 ch1 上的陈旧锚点被清理


@pytest.mark.asyncio
async def test_concepts_api_list_rename_merge_and_delete(m1b_env):
    client, factory, user, course = m1b_env
    now_aware = datetime.now(timezone.utc)
    earlier_naive = (now_aware - timedelta(days=2)).replace(tzinfo=None)

    async with factory() as db:
        cn1 = CourseContentTree(
            id=uuid.uuid4(), course_id=course.id, title="第1章", content="A" * 80,
            level=1, order_index=0, source_type="markdown", content_category="notes",
            identity_key=new_identity_key(), content_sha=content_fingerprint("A" * 80),
        )
        cn2 = CourseContentTree(
            id=uuid.uuid4(), course_id=course.id, title="第2章", content="B" * 80,
            level=1, order_index=1, source_type="markdown", content_category="notes",
            identity_key=new_identity_key(), content_sha=content_fingerprint("B" * 80),
        )
        db.add_all([cn1, cn2])
        await db.flush()

        # 刻意留一个历史 canonical_name=None 节点验证查重兼容
        kn_target = KnowledgeNode(
            id=uuid.uuid4(), course_id=course.id, name="chain rule", canonical_name=None, content_node_id=cn1.id
        )
        kn_s1 = KnowledgeNode(
            id=uuid.uuid4(), course_id=course.id, name="链式法则", canonical_name="链式法则", content_node_id=cn1.id
        )
        kn_s2 = KnowledgeNode(
            id=uuid.uuid4(), course_id=course.id, name="复合函数求导", canonical_name="复合函数求导", content_node_id=cn2.id
        )
        kn_mid = KnowledgeNode(
            id=uuid.uuid4(), course_id=course.id, name="导数定义", canonical_name="导数定义", content_node_id=cn1.id
        )
        db.add_all([kn_target, kn_s1, kn_s2, kn_mid])
        await db.flush()

        # 多锚点（kn_s1 与 kn_target 共享 cn1，kn_s2 锚定 cn2）
        db.add_all(
            [
                ConceptAnchor(id=uuid.uuid4(), knowledge_node_id=kn_target.id, content_node_id=cn1.id, source_anchor="A" * 10, is_primary=True),
                ConceptAnchor(id=uuid.uuid4(), knowledge_node_id=kn_s1.id, content_node_id=cn1.id, source_anchor="A" * 10, is_primary=True),
                ConceptAnchor(id=uuid.uuid4(), knowledge_node_id=kn_s2.id, content_node_id=cn2.id, source_anchor="B" * 10, is_primary=True),
            ]
        )

        # 构造合并后会成环的 prerequisite 边：target -> mid -> s1
        db.add_all(
            [
                KnowledgeEdge(id=uuid.uuid4(), source_id=kn_target.id, target_id=kn_mid.id, relation_type="prerequisite"),
                KnowledgeEdge(id=uuid.uuid4(), source_id=kn_mid.id, target_id=kn_s1.id, relation_type="prerequisite"),
            ]
        )

        # 构造 naive/aware 混合与 practice_count=0 的掌握度记录
        db.add_all(
            [
                ConceptMastery(
                    id=uuid.uuid4(), user_id=user.id, knowledge_node_id=kn_target.id,
                    mastery_score=0.4, practice_count=0, correct_count=0, wrong_count=0,
                    stability_days=1.0, last_practiced_at=earlier_naive, next_review_at=now_aware + timedelta(days=3),
                ),
                ConceptMastery(
                    id=uuid.uuid4(), user_id=user.id, knowledge_node_id=kn_s1.id,
                    mastery_score=0.7, practice_count=0, correct_count=0, wrong_count=0,
                    stability_days=2.5, last_practiced_at=now_aware, next_review_at=now_aware + timedelta(days=1),
                ),
            ]
        )

        prob1 = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, content_node_id=cn1.id,
            question_type="tf", question="测试题1", correct_answer="True",
            knowledge_points=["链式法则", "复合函数求导"], order_index=1,
        )
        prob_orphan = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, content_node_id=cn1.id,
            question_type="tf", question="无概念题", correct_answer="True",
            knowledge_points=["未注册概念"], order_index=2,
        )
        db.add_all([prob1, prob_orphan])
        await db.flush()
        wa1 = WrongAnswer(
            id=uuid.uuid4(), user_id=user.id, problem_id=prob1.id, course_id=course.id,
            user_answer="False", correct_answer="True", knowledge_points=["链式法则"],
        )
        db.add(wa1)
        await db.commit()
        ids = (kn_target.id, kn_s1.id, kn_s2.id, kn_mid.id, prob1.id, wa1.id)

    # 1. GET 列表与观测指标
    r_list = await client.get(f"/api/courses/{course.id}/concepts")
    assert r_list.status_code == 200, r_list.text
    list_body = r_list.json()
    assert list_body["metrics"]["total_concepts"] == 4
    assert list_body["metrics"]["problems_without_concept"] == 1
    assert list_body["metrics"]["unextracted_content_nodes"] == 2

    # 2. PATCH 改名：仅改大小写允许；与历史 canonical_name=None 节点重名返 409
    r_case = await client.patch(
        f"/api/courses/{course.id}/concepts/{ids[0]}",
        json={"name": "Chain Rule", "description": "复合函数求导法则"},
    )
    assert r_case.status_code == 200, r_case.text
    assert r_case.json()["name"] == "Chain Rule"

    r_conflict = await client.patch(
        f"/api/courses/{course.id}/concepts/{ids[1]}",
        json={"name": "chain   rule"},
    )
    assert r_conflict.status_code == 409

    # 3. POST 多源合并（s1 + s2 -> target）：去重锚点、断环、UTC+零除安全掌握度、重写题目/错题、无 CASCADE 误删
    r_merge = await client.post(
        f"/api/courses/{course.id}/concepts/merge",
        json={"source_concept_ids": [str(ids[1]), str(ids[2])], "target_concept_id": str(ids[0])},
    )
    assert r_merge.status_code == 200, r_merge.text
    m_body = r_merge.json()
    assert m_body["merged_source_count"] == 2
    assert m_body["anchors_moved"] == 1
    assert m_body["anchors_deduped"] == 1
    assert m_body["cycles_broken"] == 1
    assert m_body["problems_updated"] == 1
    assert m_body["wrong_answers_updated"] == 1

    async with factory() as db:
        kept_anchors = (
            await db.execute(select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id == ids[0]))
        ).scalars().all()
        assert len(kept_anchors) == 2  # 未被 CASCADE 误删
        kept_mastery = (
            await db.execute(select(ConceptMastery).where(ConceptMastery.knowledge_node_id == ids[0]))
        ).scalar_one()
        assert kept_mastery.mastery_score == pytest.approx(0.7)
        assert kept_mastery.stability_days == pytest.approx(2.5)
        prob_after = await db.get(PracticeProblem, ids[4])
        wa_after = await db.get(WrongAnswer, ids[5])
        assert prob_after.knowledge_points == ["Chain Rule"]
        assert wa_after.knowledge_points == ["Chain Rule"]

    # 4. DELETE 删除概念：显式返回子表清理计数，题目暴露进 problems_without_concept
    r_del = await client.delete(f"/api/courses/{course.id}/concepts/{ids[0]}")
    assert r_del.status_code == 200, r_del.text
    del_body = r_del.json()
    assert del_body["anchors_deleted"] == 2
    assert del_body["masteries_deleted"] == 1

    r_list2 = await client.get(f"/api/courses/{course.id}/concepts")
    assert r_list2.json()["metrics"]["problems_without_concept"] == 2


def test_compute_node_concept_cap_and_prompt_json_validity():
    import json
    from services.knowledge.concept_extractor import (
        _INCREMENTAL_EXTRACT_PROMPT,
        _format_existing_concepts_hint,
        compute_node_concept_cap,
    )

    assert compute_node_concept_cap(0, 5) == 0
    assert compute_node_concept_cap(100, 0) == 0
    assert compute_node_concept_cap(86, 5) == 1
    assert compute_node_concept_cap(179, 5) == 1
    assert compute_node_concept_cap(180, 5) == 2
    assert compute_node_concept_cap(449, 5) == 2
    assert compute_node_concept_cap(450, 5) == 3
    assert compute_node_concept_cap(900, 5) == 4
    assert compute_node_concept_cap(1600, 5) == 5
    assert compute_node_concept_cap(1600, 2) == 2

    assert _format_existing_concepts_hint([]) == "（暂无）"
    assert _format_existing_concepts_hint(["指针", "结构体"]) == "指针、结构体"
    long_hint = _format_existing_concepts_hint([f"概念名称很长_{i}" * 5 for i in range(100)])
    assert len(long_hint) <= 1500

    # 确保渲染后的 Prompt 中 JSON 示例本身可被 json.loads 严格解析
    rendered = _INCREMENTAL_EXTRACT_PROMPT.format(
        max_concepts=2,
        existing_concepts="（暂无）",
        title="测试章节",
        content="测试正文内容",
    )
    start = rendered.find("[\n")
    end = rendered.find("\n]", start) + 2
    sample = json.loads(rendered[start:end])
    assert isinstance(sample, list) and len(sample) == 1
    assert sample[0]["name"] == "字符串结束符"
