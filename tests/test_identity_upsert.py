"""M1a Part 2 端到端测试：身份稳定原地 Upsert、409 同步门禁、跨源匹配防误抢、软退役读/写过滤与回填脚本。"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from libs.exceptions import AppError, ValidationError
from models.content import ContentSourceAlias, ContentSyncRun, CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from models.user import User
from types import SimpleNamespace
from routers import upload as upload_router
from services.auth.dependency import get_current_user
from services.content.subtree import collect_subtree_nodes
from services.practice.problem_repo import update_problem_fields


@pytest_asyncio.fixture
async def upsert_env():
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
        user = User(id=uuid.uuid4(), name="M1a Owner", email="m1a@example.com")
        seed_db.add(user)
        await seed_db.flush()
        course = Course(id=uuid.uuid4(), user_id=user.id, name="408 OS")
        seed_db.add(course)
        await seed_db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_req, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    app.state.test_session_factory = factory
    app.include_router(upload_router.router, prefix="/api/content")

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


@pytest.mark.asyncio
async def test_edit_rename_move_and_duplicate_titles_preserve_identity(upsert_env):
    client, factory, _user, course = upsert_env
    pad_a = "这是进程管理调度算法的详细推导与时间片轮转示例，包含周转时间、带权周转时间与响应比计算的完整分析过程。" * 6
    pad_b = "这是内存管理页面置换与地址变换的详细推导，包含逻辑地址到物理地址的页表查询、快表命中率与缺页中断处理。" * 6
    pad_ex1 = "进程调度经典例题：给定三个到达时间与服务时间不同的作业，分别计算 FCFS、SJF 与 RR 算法的平均周转时间与等待时间。" * 6
    pad_ex2 = "虚拟内存页表计算题：假设页面大小为 4KB、采用二级页表结构，计算访问指定虚拟地址时的页目录号、页表号与页内偏移量。" * 6
    v1 = (
        f"# 进程管理\n{pad_a}\n\n"
        f"## 经典例题\n{pad_ex1}\n\n"
        f"# 内存管理\n{pad_b}\n\n"
        f"## 经典例题\n{pad_ex2}\n"
    )
    r1 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "os.md", "content": v1},
    )
    assert r1.status_code == 200, r1.text

    async with factory() as db:
        nodes = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().all()
        assert all(n.identity_key for n in nodes)
        assert all(n.content_sha is not None for n in nodes)
        proc = next(n for n in nodes if n.title == "进程管理")
        mem = next(n for n in nodes if n.title == "内存管理")
        ex_nodes = [n for n in nodes if n.title == "经典例题"]
        assert len(ex_nodes) == 2
        proc_ex = next(n for n in ex_nodes if n.parent_id == proc.id)
        mem_ex = next(n for n in ex_nodes if n.parent_id == mem.id)
        # 预埋一个向量，验证正文变更时会被重置为 None
        proc.embedding = [0.1, 0.2, 0.3]
        await db.commit()
        proc_id, proc_key = proc.id, proc.identity_key
        mem_id, mem_key = mem.id, mem.identity_key
        proc_ex_id, proc_ex_key = proc_ex.id, proc_ex.identity_key
        mem_ex_id, mem_ex_key = mem_ex.id, mem_ex.identity_key

    # v2：修改进程管理正文、把内存管理改名（正文保持一致）、同名“经典例题”仍挂各自父节点
    v2 = (
        f"# 进程管理\n{pad_a} 补充线程模型与上下文切换开销分析。\n\n"
        f"## 经典例题\n{pad_ex1}\n\n"
        f"# 虚拟内存与存储管理\n{pad_b}\n\n"
        f"## 经典例题\n{pad_ex2}\n"
    )
    r2 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "os.md", "content": v2},
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["nodes_updated"] == len(nodes)
    assert b2["nodes_inserted"] == 0
    assert b2["nodes_retired"] == 0

    async with factory() as db:
        proc_after = await db.get(CourseContentTree, proc_id)
        mem_after = await db.get(CourseContentTree, mem_id)
        proc_ex_after = await db.get(CourseContentTree, proc_ex_id)
        mem_ex_after = await db.get(CourseContentTree, mem_ex_id)

        assert proc_after.identity_key == proc_key
        assert proc_after.embedding is None  # 正文变化必须重置向量
        assert mem_after.identity_key == mem_key
        assert mem_after.title == "虚拟内存与存储管理"
        assert proc_ex_after.identity_key == proc_ex_key and proc_ex_after.parent_id == proc_id
        assert mem_ex_after.identity_key == mem_ex_key and mem_ex_after.parent_id == mem_id


@pytest.mark.asyncio
async def test_dry_run_409_block_force_soft_retire_and_write_guard(upsert_env):
    client, factory, _user, course = upsert_env
    v1 = "# 计算机网络\n总览。\n\n## TCP 拥塞控制\n慢启动、拥塞避免与快重传。\n\n## UDP 协议\n无连接、不可靠交付。\n"
    r1 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "net.md", "content": v1},
    )
    assert r1.status_code == 200

    async with factory() as db:
        nodes = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().all()
        root = next(n for n in nodes if n.parent_id is None)
        udp = next(n for n in nodes if n.title == "UDP 协议")
        prob = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=udp.id,
            question_type="tf",
            question="UDP 是否面向连接？",
            correct_answer="False",
            order_index=1,
        )
        db.add(prob)
        await db.commit()
        root_id, udp_id, prob_id = root.id, udp.id, prob.id

    v2_drop_udp = "# 计算机网络\n总览。\n\n## TCP 拥塞控制\n慢启动、拥塞避免与快重传。\n"

    # 1. dry_run 预览：返回 blocked=True，写 dry_run 审计，内容树零变更
    r_dry = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "net.md", "content": v2_drop_udp, "dry_run": True},
    )
    assert r_dry.status_code == 200, r_dry.text
    dry_body = r_dry.json()
    assert dry_body["status"] == "dry_run"
    assert dry_body["report"]["blocked"] is True
    assert dry_body["sync_run_id"]

    # 2. 不带 force 推送：返回 HTTP 409 + sync_blocked + message + report，内容树零变更
    r_block = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "net.md", "content": v2_drop_udp},
    )
    assert r_block.status_code == 409, r_block.text
    block_body = r_block.json()
    assert block_body["code"] == "sync_blocked"
    assert block_body["message"]
    assert block_body["report"]["blocked"] is True
    assert block_body["report"]["blockers"][0]["reason"] == "unmatched-with-references"

    async with factory() as db:
        udp_still_active = await db.get(CourseContentTree, udp_id)
        assert udp_still_active is not None and udp_still_active.retired_at is None
        runs = (
            await db.execute(
                select(ContentSyncRun).where(ContentSyncRun.course_id == course.id)
            )
        ).scalars().all()
        assert {"applied", "dry_run", "blocked"} <= {r.status for r in runs}

    # 3. 带 force=True 放行：软退役 UDP 节点（不硬删），子树不可见，且禁止新题目绑定到已退役节点
    r_force = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "net.md", "content": v2_drop_udp, "force": True},
    )
    assert r_force.status_code == 200, r_force.text
    assert r_force.json()["nodes_retired"] == 1

    async with factory() as db:
        udp_after = await db.get(CourseContentTree, udp_id)
        assert udp_after is not None and udp_after.retired_at is not None
        subtree = await collect_subtree_nodes(db, course.id, root_id)
        assert subtree is not None
        assert udp_id not in {n.id for n in subtree}
        prob_obj = await db.get(PracticeProblem, prob_id)
        with pytest.raises(ValidationError):
            await update_problem_fields(
                db,
                prob_obj,
                fields_set={"content_node_id"},
                payload=SimpleNamespace(content_node_id=udp_id),
            )


@pytest.mark.asyncio
async def test_cross_source_common_title_no_hijack_and_file_rename_alias(upsert_env):
    client, factory, _user, course = upsert_env
    ch1 = (
        "# 第一章 绪论\n本章介绍数据结构的基本概念、抽象数据类型以及时间复杂度的渐近分析方法。\n\n"
        "## 概述\n这是第一章的概述正文，专门讨论逻辑结构与物理存储结构之间的映射关系。\n"
    )
    ch2 = (
        "# 第二章 线性表\n本章介绍顺序表与链表的实现、插入删除复杂度及典型应用。\n\n"
        "## 概述\n这是第二章的概述正文，聚焦顺序存储与链式存储的随机访问性能对比。\n"
    )
    assert (
        await client.post("/api/content/markdown", json={"course_id": str(course.id), "path": "ch1.md", "content": ch1})
    ).status_code == 200
    assert (
        await client.post("/api/content/markdown", json={"course_id": str(course.id), "path": "ch2.md", "content": ch2})
    ).status_code == 200

    async with factory() as db:
        active = (
            await db.execute(
                select(CourseContentTree).where(
                    CourseContentTree.course_id == course.id,
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).scalars().all()
        ch1_nodes = [n for n in active if n.source_file == "ch1.md"]
        ch2_nodes = [n for n in active if n.source_file == "ch2.md"]
        assert len(ch1_nodes) == 2
        assert len(ch2_nodes) == 2
        ch1_root = next(n for n in ch1_nodes if n.parent_id is None)
        ch1_root_id, ch1_root_key = ch1_root.id, ch1_root.identity_key

    # 将 ch1.md 整文件改名为 ch1_renamed.md 并删掉“概述”（无引用）
    renamed = "# 第一章 绪论\n本章介绍数据结构的基本概念、抽象数据类型以及时间复杂度的渐近分析方法。\n"
    r_rename = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "ch1_renamed.md", "content": renamed},
    )
    assert r_rename.status_code == 200, r_rename.text
    assert r_rename.json()["nodes_retired"] == 1

    async with factory() as db:
        migrated = await db.get(CourseContentTree, ch1_root_id)
        assert migrated is not None
        assert migrated.identity_key == ch1_root_key
        assert migrated.source_file == "ch1_renamed.md"
        assert migrated.retired_at is None

        # ch1.md 原剩余“概述”应已被软退役，不再留僵尸节点
        rem_active = (
            await db.execute(
                select(CourseContentTree).where(
                    CourseContentTree.course_id == course.id,
                    CourseContentTree.source_file == "ch1.md",
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).scalars().all()
        assert rem_active == []

        aliases = (
            await db.execute(
                select(ContentSourceAlias).where(ContentSourceAlias.course_id == course.id)
            )
        ).scalars().all()
        assert len(aliases) == 1
        assert aliases[0].old_source_file == "ch1.md"
        assert aliases[0].new_source_file == "ch1_renamed.md"


@pytest.mark.asyncio
async def test_cross_source_partial_move_split_children_blocks_and_force_promotes(upsert_env):
    client, factory, _user, course = upsert_env
    old_doc = (
        "# 根章节\n根章节说明，包含足够的正文长度用于区分不同文档的主题与核心背景知识。\n\n"
        "## 子章节 A\n子章节 A 的详细正文内容，包含足够长的完整技术描述用于跨源精确指纹匹配。\n\n"
        "### 孙章节 A1\n孙章节 A1 留在旧文件中。\n\n"
        "## 子章节 B\n子章节 B 也留在旧文件中。\n\n"
        "## 子章节 C\n子章节 C 也留在旧文件中。\n"
    )
    assert (
        await client.post("/api/content/markdown", json={"course_id": str(course.id), "path": "src_a.md", "content": old_doc})
    ).status_code == 200

    async with factory() as db:
        nodes = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().all()
        child_a1 = next(n for n in nodes if n.title == "孙章节 A1")
        child_a1_id = child_a1.id

    # 仅把“子章节 A”移入新文件 src_b.md，而把“孙章节 A1”留在 src_a.md → 触发父子跨源分裂 409
    moved_doc = "# 子章节 A\n子章节 A 的详细正文内容，包含足够长的完整技术描述用于跨源精确指纹匹配。\n"
    r_block = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "src_b.md", "content": moved_doc},
    )
    assert r_block.status_code == 409, r_block.text
    assert any(b["reason"] == "cross-source-split-children" for b in r_block.json()["report"]["blockers"])

    # 带 force=True 放行后，留守的孙章节 A1 parent_id 应被提升为 None，避免跨源父子指针残留
    r_force = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "src_b.md", "content": moved_doc, "force": True},
    )
    assert r_force.status_code == 200, r_force.text
    async with factory() as db:
        a1_after = await db.get(CourseContentTree, child_a1_id)
        assert a1_after is not None and a1_after.parent_id is None


@pytest.mark.asyncio
async def test_archive_old_problems_protects_imported_and_locked(upsert_env):
    client, factory, _user, course = upsert_env
    r1 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "c.md", "content": "# 指针\n基础概念。"},
    )
    assert r1.status_code == 200
    async with factory() as db:
        node = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().first()
        p_gen = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, content_node_id=node.id,
            question_type="tf", question="生成题", correct_answer="True", order_index=1, source="generated",
        )
        p_imp = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, content_node_id=node.id,
            question_type="tf", question="导入原题", correct_answer="True", order_index=2, source="imported",
        )
        p_lock = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, content_node_id=node.id,
            question_type="tf", question="锁定题", correct_answer="True", order_index=3, source="generated", locked=True,
        )
        db.add_all([p_gen, p_imp, p_lock])
        await db.commit()
        ids = (p_gen.id, p_imp.id, p_lock.id, node.id)

    r2 = await client.post(
        "/api/content/markdown",
        json={
            "course_id": str(course.id),
            "path": "c.md",
            "content": "# 指针\n补充指针运算说明。",
            "archive_old_problems": True,
        },
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["archived_problems"] == 1

    async with factory() as db:
        p_gen_a = await db.get(PracticeProblem, ids[0])
        p_imp_a = await db.get(PracticeProblem, ids[1])
        p_lock_a = await db.get(PracticeProblem, ids[2])
        assert p_gen_a.is_archived is True and p_gen_a.content_node_id is None
        assert p_imp_a.is_archived is False and p_imp_a.content_node_id == ids[3]
        assert p_lock_a.is_archived is False and p_lock_a.content_node_id == ids[3]


def test_backfill_content_identity_script_is_idempotent_and_verifies_zero_null(tmp_path: Path):
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from backfill_content_identity import backfill_database

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE course_content_tree (
            id TEXT PRIMARY KEY,
            course_id TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT,
            identity_key TEXT,
            content_sha TEXT,
            retired_at TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO course_content_tree (id, course_id, title, content, identity_key, content_sha, retired_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("n1", "c1", "字符串", "strcpy 容易越界", None, None, None),
            ("n2", "c1", "指针", "指针存地址", "node_existing0001", None, None),
            ("n3", "c1", "退役节", "旧内容", None, None, "2026-12-10T00:00:00Z"),
        ],
    )
    conn.commit()
    conn.close()

    # 1. verify-only 初始应失败（存在 NULL）
    summary_v0, code_v0 = backfill_database(db_path, verify_only=True)
    assert code_v0 == 1
    assert summary_v0["zero_null_gate_passed"] is False

    # 2. dry-run 不改库
    summary_dry, code_dry = backfill_database(db_path, dry_run=True)
    assert code_dry == 0
    assert summary_dry["after"]["null_identity_key"] == 2

    # 3. 正式回填：补齐全部 NULL，保留既有 identity_key
    summary_run1, code_run1 = backfill_database(db_path)
    assert code_run1 == 0
    assert summary_run1["updated_identity_keys"] == 2
    assert summary_run1["updated_content_shas"] == 3
    assert summary_run1["zero_null_gate_passed"] is True

    # 4. 重复执行 100% 幂等
    summary_run2, code_run2 = backfill_database(db_path)
    assert code_run2 == 0
    assert summary_run2["updated_identity_keys"] == 0
    assert summary_run2["updated_content_shas"] == 0

    conn = sqlite3.connect(str(db_path))
    n2_key = conn.execute("SELECT identity_key FROM course_content_tree WHERE id = 'n2'").fetchone()[0]
    conn.close()
    assert n2_key == "node_existing0001"

    # 5. verify-only 最终返回 0
    summary_v1, code_v1 = backfill_database(db_path, verify_only=True)
    assert code_v1 == 0
    assert summary_v1["zero_null_gate_passed"] is True
