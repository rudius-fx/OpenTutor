"""v0.47.0 综合测试：sqlite_20261222_05、全链路模考保护 R5、课程原地考挂载套卷 R10、
解除模式硬锁 R3、级联清理与安全删卷 R4、跨集复制/安全原子移动 R8、Fork 血缘与壓碑 R9。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from types import SimpleNamespace

from database import Base, get_db
from main import app
from models.course import Course
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem
from models.problem_set import CourseProblemSet, ProblemSet
from models.problem_srs import ProblemSRS
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.practice.explanation_service import complete_course_missing_solutions
from services.problem_sets.mounting import compute_fork_content_hash
from services.sqlite_migrations import REVISION, schema_changes, upgrade_sqlite


class _Env:
    def __init__(
        self,
        client: AsyncClient,
        sf: async_sessionmaker[AsyncSession],
        admin_id: uuid.UUID,
        learner_id: uuid.UUID,
        admin_h: dict[str, str],
        learner_h: dict[str, str],
    ):
        self.client = client
        self.sf = sf
        self.admin = SimpleNamespace(id=admin_id)
        self.learner = SimpleNamespace(id=learner_id)
        self.admin_h = admin_h
        self.learner_h = learner_h


@pytest_asyncio.fixture
async def env(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_db():
        async with sf() as session:
            yield session

    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        jwt_secret_key="v0470-test-secret-key-at-least-32-bytes-long",
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=60,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_a = await client.post(
                "/api/auth/register",
                json={"email": "admin47@test.local", "password": "Password123!", "name": "Admin47"},
            )
            assert r_a.status_code == 201, r_a.text
            admin_id = uuid.UUID(r_a.json()["id"])
            la = await client.post(
                "/api/auth/login", json={"email": "admin47@test.local", "password": "Password123!"}
            )
            admin_h = {"Authorization": f"Bearer {la.json()['access_token']}"}
            await client.put(
                "/api/admin/registration-settings",
                json={"registration_mode": "open"},
                headers=admin_h,
            )
            r_u = await client.post(
                "/api/auth/register",
                json={"email": "learner47@test.local", "password": "Password123!", "name": "Learner47"},
            )
            assert r_u.status_code == 201, r_u.text
            learner_id = uuid.UUID(r_u.json()["id"])
            lu = await client.post(
                "/api/auth/login", json={"email": "learner47@test.local", "password": "Password123!"}
            )
            learner_h = {"Authorization": f"Bearer {lu.json()['access_token']}"}
            yield _Env(client, sf, admin_id, learner_id, admin_h, learner_h)
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _seed_course_with_default_set(sf, owner_id: uuid.UUID, name: str = "计网") -> tuple[uuid.UUID, uuid.UUID]:
    async with sf() as db:
        course = Course(id=uuid.uuid4(), user_id=owner_id, name=name, visibility="private")
        ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title=f"{name} 随堂题库",
            organization_mode="flat",
            visibility="private",
            is_course_default=True,
        )
        db.add_all([course, ps])
        await db.flush()
        db.add(CourseProblemSet(course_id=course.id, problem_set_id=ps.id, sort_order=0, is_default=True))
        await db.commit()
        return course.id, ps.id


@pytest.mark.asyncio
async def test_sqlite_20261222_05_pure_create_table(tmp_path):
    """验证 sqlite_20261222_05 仅纯建表 user_paper_preferences，零旧表重建，外键完好。"""
    import sqlalchemy as sa

    db_file = tmp_path / "v0470_upgrade.db"
    async_eng = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    await upgrade_sqlite(async_eng)
    await async_eng.dispose()

    eng = sa.create_engine(f"sqlite:///{db_file}")
    with eng.connect() as conn:
        rev = conn.execute(text("SELECT revision FROM opentutor_schema_version")).scalar_one()
        assert rev == REVISION == "sqlite_20261222_05"
        missing, rebuild, indexes = schema_changes(conn)
        assert missing == []
        assert rebuild == []
        assert indexes == []
        fk_err = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
        assert fk_err == []
        tables = set(sa.inspect(conn).get_table_names())
        assert "user_paper_preferences" in tables
    eng.dispose()


@pytest.mark.asyncio
async def test_r5_exam_shield_full_lifecycle_and_r10_course_mounted_paper_exam(env: _Env):
    """覆盖 R5（默认保护、个人覆盖、课程原地开考、跨端防导出、交卷自动解锁、已做题永不倒锁）+ R10（删课保历史）。"""
    course_id, _ = await _seed_course_with_default_set(env.sf, env.learner.id, "操作系统")

    # 1. Admin 创建公开题集（flat 模式，验证 R3 解锁）并含 1 套默认开启保护的套卷
    r_ps = await env.client.post(
        "/api/problem-sets",
        json={"title": "OS 真题册", "organization_mode": "flat", "visibility": "internal_public"},
        headers=env.admin_h,
    )
    assert r_ps.status_code == 200
    ps_id = r_ps.json()["id"]

    r_p1 = await env.client.post(
        f"/api/problem-sets/{ps_id}/problems",
        json={
            "question_type": "mc",
            "question": "进程调度算法题",
            "options": {"A": "FCFS", "B": "SJF"},
            "correct_answer": "A",
            "explanation": "解析",
            "source_priority": "past_exam",
        },
        headers=env.admin_h,
    )
    assert r_p1.status_code == 200
    p1_id = r_p1.json()["id"]

    r_sec = await env.client.post(
        f"/api/problem-sets/{ps_id}/sections",
        json={
            "title": "2025 OS 真题卷",
            "section_type": "paper",
            "paper_config": {
                "duration_minutes": 90,
                "paper_kind": "past_exam",
                "exam_shield": True,
                "sections": [
                    {"title": "一、单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [p1_id]}
                ],
            },
        },
        headers=env.admin_h,
    )
    assert r_sec.status_code == 200
    sec_id = r_sec.json()["id"]
    assert r_sec.json()["paper_config"]["paper_kind"] == "past_exam"
    assert r_sec.json()["paper_config"]["exam_shield"] is True

    # 挂载到 Learner 课程
    r_mount = await env.client.post(
        f"/api/courses/{course_id}/problem-sets",
        json={"problem_set_id": ps_id},
        headers=env.learner_h,
    )
    assert r_mount.status_code == 200

    # 2. 默认未考：课程题库列表与抽题均屏蔽 p1，include_exam_protected=true 可见且标注保护
    r_bank = await env.client.get(f"/api/question-bank/{course_id}", headers=env.learner_h)
    assert r_bank.status_code == 200
    assert r_bank.json()["total"] == 0
    assert r_bank.json()["exam_protected_hidden_count"] == 1

    r_bank_show = await env.client.get(
        f"/api/question-bank/{course_id}?include_exam_protected=true",
        headers=env.learner_h,
    )
    assert r_bank_show.json()["total"] == 1
    assert r_bank_show.json()["items"][0]["is_exam_protected"] is True

    r_prac = await env.client.post(
        f"/api/question-bank/{course_id}/practice-set",
        json={"limit": 10},
        headers=env.learner_h,
    )
    assert r_prac.json()["total_matched"] == 0
    assert r_prac.json()["excluded_exam_protected_count"] == 1

    # 3. Learner 个人覆盖提前解锁 -> 立即放行；清除覆盖 -> 恢复保护
    r_unlock = await env.client.put(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/shield-preference",
        json={"shield_override": "unlock"},
        headers=env.learner_h,
    )
    assert r_unlock.status_code == 200
    assert r_unlock.json()["effective_shield"] is False
    assert r_unlock.json()["reason"] == "override_unlock"

    r_bank_unlocked = await env.client.get(f"/api/question-bank/{course_id}", headers=env.learner_h)
    assert r_bank_unlocked.json()["total"] == 1

    r_clear = await env.client.put(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/shield-preference",
        json={"shield_override": None},
        headers=env.learner_h,
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["effective_shield"] is True

    # 4. R10 课程内原地开考挂载套卷 -> 跨端工坊导出答案必须 409 防泄题！
    r_start = await env.client.post(
        f"/api/exams/{course_id}/mounted-papers/{ps_id}/{sec_id}/start",
        json={},
        headers=env.learner_h,
    )
    assert r_start.status_code == 200, r_start.text
    round_id = r_start.json()["id"]

    r_export_blocked = await env.client.get(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/export?include_answers=true",
        headers=env.learner_h,
    )
    assert r_export_blocked.status_code == 409

    # 5. 交卷（实际作答 1 题）-> 自动解锁 + 工坊历史可见 + 再次手动加锁时已做题永不倒锁
    r_sub = await env.client.post(
        f"/api/exams/rounds/{round_id}/submit",
        json={"answers": [{"problem_id": p1_id, "user_answer": "A"}]},
        headers=env.learner_h,
    )
    assert r_sub.status_code == 200, r_sub.text

    r_hist_set = await env.client.get(
        f"/api/problem-sets/{ps_id}/exams/history",
        headers=env.learner_h,
    )
    assert r_hist_set.status_code == 200
    assert any(h["id"] == round_id for h in r_hist_set.json())

    # 即使手动重新加锁，因 Learner 已作答 p1，p1 永不倒锁
    await env.client.put(
        f"/api/problem-sets/{ps_id}/sections/{sec_id}/shield-preference",
        json={"shield_override": "lock"},
        headers=env.learner_h,
    )
    r_bank_after = await env.client.get(f"/api/question-bank/{course_id}", headers=env.learner_h)
    assert r_bank_after.json()["total"] == 1

    # 6. R10 删除课程：空默认题集归档；课程内考完的挂载套卷历史与成绩单在工坊仍完好存活
    r_del_course = await env.client.delete(f"/api/courses/{course_id}", headers=env.learner_h)
    assert r_del_course.status_code == 204

    r_hist_after_del = await env.client.get(
        f"/api/problem-sets/{ps_id}/exams/history",
        headers=env.learner_h,
    )
    assert r_hist_after_del.status_code == 200
    assert any(h["id"] == round_id for h in r_hist_after_del.json())

    r_rep_after_del = await env.client.get(
        f"/api/problem-sets/exams/{round_id}/report",
        headers=env.learner_h,
    )
    assert r_rep_after_del.status_code == 200


@pytest.mark.asyncio
async def test_r4_cascade_prune_section_delete_preview_and_cycle_guard(env: _Env):
    """覆盖 R4：删题级联清理 paper_config、删套卷严格独有题计算、create/update_section 环路与类型防护。"""
    r_ps = await env.client.post(
        "/api/problem-sets",
        json={"title": "结构完整测试集", "organization_mode": "workbook", "visibility": "private"},
        headers=env.admin_h,
    )
    ps_id = r_ps.json()["id"]

    # 创建两章，验证环路检测
    c1 = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={"title": "第一章", "section_type": "chapter"},
            headers=env.admin_h,
        )
    ).json()["id"]
    c2 = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={"title": "第1.1节", "section_type": "chapter", "parent_id": c1},
            headers=env.admin_h,
        )
    ).json()["id"]
    # 把 c1 的 parent 设为 c2 -> 成环 422
    r_cycle = await env.client.patch(
        f"/api/problem-sets/{ps_id}/sections/{c1}",
        json={"parent_id": c2},
        headers=env.admin_h,
    )
    assert r_cycle.status_code == 422

    # 建 3 题：p_in_ch 归属第一章，p_excl 无章节仅归属套卷 A，p_shared 被 A 和 B 共同引用
    p_in_ch = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={"question_type": "mc", "question": "章内题", "options": {"A": "1"}, "correct_answer": "A", "section_id": c1},
            headers=env.admin_h,
        )
    ).json()["id"]
    p_excl = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={"question_type": "mc", "question": "卷A独有题", "options": {"A": "1"}, "correct_answer": "A"},
            headers=env.admin_h,
        )
    ).json()["id"]
    p_shared = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/problems",
            json={"question_type": "mc", "question": "双卷共享题", "options": {"A": "1"}, "correct_answer": "A"},
            headers=env.admin_h,
        )
    ).json()["id"]

    paper_a = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={
                "title": "套卷 A",
                "section_type": "paper",
                "paper_config": {
                    "sections": [
                        {
                            "title": "一、单选",
                            "question_type": "mc",
                            "points_per_question": 10,
                            "problem_ids": [p_in_ch, p_excl, p_shared],
                        }
                    ]
                },
            },
            headers=env.admin_h,
        )
    ).json()["id"]
    paper_b = (
        await env.client.post(
            f"/api/problem-sets/{ps_id}/sections",
            json={
                "title": "套卷 B",
                "section_type": "paper",
                "paper_config": {
                    "sections": [
                        {
                            "title": "一、单选",
                            "question_type": "mc",
                            "points_per_question": 5,
                            "problem_ids": [p_shared],
                        }
                    ]
                },
            },
            headers=env.admin_h,
        )
    ).json()["id"]

    # 1. 删套卷 A 预览：总关联 3 题，严格独有仅 1 题（p_excl）
    r_prev = await env.client.get(
        f"/api/problem-sets/{ps_id}/sections/{paper_a}/delete-preview",
        headers=env.admin_h,
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["total_referenced_count"] == 3
    assert r_prev.json()["exclusive_problem_count"] == 1

    # 2. 删除套卷 A 并选择 archive_exclusive_problems=true -> 仅归档 p_excl，p_in_ch 与 p_shared 存活
    r_del_a = await env.client.delete(
        f"/api/problem-sets/{ps_id}/sections/{paper_a}?archive_exclusive_problems=true",
        headers=env.admin_h,
    )
    assert r_del_a.status_code == 200
    assert r_del_a.json()["archived_problem_count"] == 1

    # 3. 删除 p_shared -> 级联清理套卷 B 的 paper_config 死 ID 与总分
    r_del_p = await env.client.delete(
        f"/api/problem-sets/{ps_id}/problems/{p_shared}",
        headers=env.admin_h,
    )
    assert r_del_p.status_code == 200
    detail = (await env.client.get(f"/api/problem-sets/{ps_id}", headers=env.admin_h)).json()
    sec_b = next(s for s in detail["sections"] if s["id"] == paper_b)
    assert sec_b["paper_config"]["sections"][0]["problem_ids"] == []
    assert sec_b["paper_config"]["total_points"] == 0.0


@pytest.mark.asyncio
async def test_r8_transfer_copy_safe_move_and_r9_fork_lineage(env: _Env):
    """覆盖 R8（Copy 防重、Move 私有源集限制、结构化 409 套卷解绑二次确认、全用户 SRS/WrongAnswer 级联）与 R9（Fork 血缘与 focus_problem_id）。"""
    # 1. 公开题集（用于测试 Fork 血缘 + Copy + 公开集禁止 Move）
    pub_ps = (
        await env.client.post(
            "/api/problem-sets",
            json={"title": "公开源集", "organization_mode": "flat", "visibility": "internal_public"},
            headers=env.admin_h,
        )
    ).json()["id"]
    pub_p = (
        await env.client.post(
            f"/api/problem-sets/{pub_ps}/problems",
            json={"question_type": "mc", "question": "公开题干", "options": {"A": "对", "B": "错"}, "correct_answer": "A", "explanation": "原解"},
            headers=env.admin_h,
        )
    ).json()["id"]

    # R9：Fork 带 focus_problem_id -> 验证 focused_new_problem_id、upstream_sync 与 cloned_content_hash
    r_fork = await env.client.post(
        f"/api/problem-sets/{pub_ps}/fork",
        json={"title": "我的私有 Fork", "focus_problem_id": pub_p},
        headers=env.learner_h,
    )
    assert r_fork.status_code == 200
    fork_set_id = r_fork.json()["problem_set_id"]
    focused_new_id = r_fork.json()["focused_new_problem_id"]
    assert focused_new_id and focused_new_id != pub_p

    async with env.sf() as db:
        fork_ps_obj = (await db.execute(select(ProblemSet).where(ProblemSet.id == uuid.UUID(fork_set_id)))).scalar_one()
        assert fork_ps_obj.metadata_["upstream_sync"]["forked_from_id"] == pub_ps
        fork_prob = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == uuid.UUID(focused_new_id)))).scalar_one()
        assert fork_prob.problem_metadata["cloned_from_problem_id"] == pub_p
        assert fork_prob.problem_metadata["cloned_content_hash"] == compute_fork_content_hash(
            fork_prob.question, fork_prob.options, fork_prob.correct_answer, fork_prob.explanation
        )

    # R8：公开集禁止 Move（422），允许 Copy（且第二次 Copy 自动去重）
    target_ps = (
        await env.client.post(
            "/api/problem-sets",
            json={"title": "专题目标集", "organization_mode": "flat", "visibility": "private"},
            headers=env.admin_h,
        )
    ).json()["id"]
    r_move_pub = await env.client.post(
        "/api/problem-sets/problems/transfer",
        json={"mode": "move", "problem_ids": [pub_p], "target_problem_set_id": target_ps},
        headers=env.admin_h,
    )
    assert r_move_pub.status_code == 422

    r_copy1 = await env.client.post(
        "/api/problem-sets/problems/transfer",
        json={"mode": "copy", "problem_ids": [pub_p], "target_problem_set_id": target_ps},
        headers=env.admin_h,
    )
    assert r_copy1.status_code == 200 and r_copy1.json()["transferred_count"] == 1
    r_copy2 = await env.client.post(
        "/api/problem-sets/problems/transfer",
        json={"mode": "copy", "problem_ids": [pub_p], "target_problem_set_id": target_ps},
        headers=env.admin_h,
    )
    assert r_copy2.status_code == 200
    assert r_copy2.json()["transferred_count"] == 0
    assert r_copy2.json()["skipped_duplicate_count"] == 1

    # R8：私有源集 Move（含套卷引用结构化 409 两步确认 + 全用户 SRS/WrongAnswer 级联 + Fork 壓碑）
    paper_in_fork = (
        await env.client.post(
            f"/api/problem-sets/{fork_set_id}/sections",
            json={
                "title": "私有套卷",
                "section_type": "paper",
                "paper_config": {
                    "sections": [{"title": "单选", "question_type": "mc", "points_per_question": 5, "problem_ids": [focused_new_id]}]
                },
            },
            headers=env.learner_h,
        )
    ).json()["id"]
    learner_target = (
        await env.client.post(
            "/api/problem-sets",
            json={"title": "Learner 新集", "organization_mode": "flat", "visibility": "private"},
            headers=env.learner_h,
        )
    ).json()["id"]

    # 为该题种下另一个用户（admin）的 WrongAnswer 和 ProblemSRS，验证 Move 不限 user_id 全用户级联
    async with env.sf() as db:
        db.add(
            ProblemSRS(
                user_id=env.admin.id,
                problem_id=uuid.UUID(focused_new_id),
                problem_set_id=uuid.UUID(fork_set_id),
                fsrs_state="review",
                fsrs_stability=2.0,
                fsrs_difficulty=5.0,
            )
        )
        db.add(
            WrongAnswer(
                user_id=env.admin.id,
                problem_id=uuid.UUID(focused_new_id),
                problem_set_id=uuid.UUID(fork_set_id),
                user_answer="B",
                correct_answer="A",
            )
        )
        await db.commit()

    # 首次不带 confirm_detach_papers -> 返回结构化 409 details
    r_need_confirm = await env.client.post(
        "/api/problem-sets/problems/transfer",
        json={"mode": "move", "problem_ids": [focused_new_id], "target_problem_set_id": learner_target},
        headers=env.learner_h,
    )
    assert r_need_confirm.status_code == 409
    body_409 = r_need_confirm.json()
    assert body_409["details"]["requires_paper_detach_confirmation"] is True
    assert len(body_409["details"]["affected_papers"]) == 1

    # 二次确认 confirm_detach_papers=True -> 成功移动、级联解绑套卷、全用户 SRS/WA 同步、源集写壓碑
    r_moved = await env.client.post(
        "/api/problem-sets/problems/transfer",
        json={
            "mode": "move",
            "problem_ids": [focused_new_id],
            "target_problem_set_id": learner_target,
            "confirm_detach_papers": True,
        },
        headers=env.learner_h,
    )
    assert r_moved.status_code == 200
    assert r_moved.json()["detached_paper_count"] == 1

    async with env.sf() as db:
        srs_row = (await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == uuid.UUID(focused_new_id)))).scalar_one()
        assert str(srs_row.problem_set_id) == learner_target
        wa_row = (await db.execute(select(WrongAnswer).where(WrongAnswer.problem_id == uuid.UUID(focused_new_id)))).scalar_one()
        assert str(wa_row.problem_set_id) == learner_target
        fork_ps_reloaded = (await db.execute(select(ProblemSet).where(ProblemSet.id == uuid.UUID(fork_set_id)))).scalar_one()
        assert pub_p in fork_ps_reloaded.metadata_["upstream_sync"]["ignored_problem_ids"]
        moved_prob = (await db.execute(select(PracticeProblem).where(PracticeProblem.id == uuid.UUID(focused_new_id)))).scalar_one()
        assert "cloned_from_problem_id" not in (moved_prob.problem_metadata or {})


@pytest.mark.asyncio
async def test_r10_sql_hide_empty_course_default_and_owner_only_ai_backfill(env: _Env):
    """覆盖 R10：mine 列表隐藏 0 题默认空壳；课程 AI 补解严禁篡改第三方公开题集。"""
    course_id, _ = await _seed_course_with_default_set(env.sf, env.learner.id, "空壳课程")

    # 1. 空默认题集在 scope=mine 中被 SQL 隐藏
    r_mine = await env.client.get("/api/problem-sets?scope=mine", headers=env.learner_h)
    assert r_mine.status_code == 200
    assert r_mine.json()["total"] == 0

    # 2. Admin 创建公开题集含 1 道缺解析题，挂载到 Learner 课程 -> Learner 调 complete_course_missing_solutions 不应扫描到第三方题
    pub_ps = (
        await env.client.post(
            "/api/problem-sets",
            json={"title": "第三方缺解析集", "organization_mode": "flat", "visibility": "internal_public"},
            headers=env.admin_h,
        )
    ).json()["id"]
    await env.client.post(
        f"/api/problem-sets/{pub_ps}/problems",
        json={"question_type": "mc", "question": "缺解析题", "options": {"A": "1"}, "correct_answer": "A"},
        headers=env.admin_h,
    )
    await env.client.post(
        f"/api/courses/{course_id}/problem-sets",
        json={"problem_set_id": pub_ps},
        headers=env.learner_h,
    )
    async with env.sf() as db:
        outcome = await complete_course_missing_solutions(
            db, course_id, owner_user_id=env.learner.id
        )
        assert outcome.missing_found == 0
