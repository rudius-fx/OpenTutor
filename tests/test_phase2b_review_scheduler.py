"""Phase 2B (v0.9.0) 专项测试：防雪崩复习调度、多课配额、时间预算、退场阀与错题重做闭环。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import uuid

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from main import app
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from models.user import User
from routers.today import get_today_queue
from services.auth.dependency import get_current_user


@pytest_asyncio.fixture
async def phase2b_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    owner_id = uuid.uuid4()

    async with session_factory() as db:
        user = User(id=owner_id, email="phase2b@example.com", name="Phase2B")
        db.add(user)
        await db.commit()

    async def override_get_db():
        async with session_factory() as db:
            yield db

    async def override_current_user():
        return SimpleNamespace(id=owner_id, email="phase2b@example.com")

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "owner_id": owner_id,
            "user": SimpleNamespace(id=owner_id, email="phase2b@example.com"),
        }

    app.dependency_overrides.clear()
    await engine.dispose()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _add_problem_with_srs(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    question: str,
    question_type: str = "mc",
    options: dict | None = None,
    correct_answer: str = "A",
    source: str = "extracted",
    knowledge_points: list[str] | None = None,
    problem_metadata: dict | None = None,
    due_delta: timedelta = timedelta(hours=-2),
    last_reviewed_delta: timedelta = timedelta(days=-3),
    stability: float = 2.0,
    reps: int = 2,
    lapses: int = 0,
    total_reviews: int = 2,
    total_correct: int = 2,
) -> tuple[PracticeProblem, ProblemSRS]:
    now = _utcnow()
    prob = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course_id,
        question_type=question_type,
        question=question,
        options=options or ({"A": "optA", "B": "optB"} if question_type in {"mc", "select_all"} else None),
        correct_answer=correct_answer,
        knowledge_points=knowledge_points,
        source=source,
        problem_metadata=problem_metadata or {},
        order_index=1,
    )
    db.add(prob)
    await db.flush()

    srs = ProblemSRS(
        id=uuid.uuid4(),
        user_id=user_id,
        problem_id=prob.id,
        course_id=course_id,
        fsrs_difficulty=5.0,
        fsrs_stability=stability,
        fsrs_reps=reps,
        fsrs_lapses=lapses,
        fsrs_state="review",
        next_review_at=now + due_delta,
        last_reviewed_at=now + last_reviewed_delta,
        total_reviews=total_reviews,
        total_correct=total_correct,
    )
    db.add(srs)
    await db.flush()
    return prob, srs


@pytest.mark.asyncio
async def test_concept_collapse_representative_priority_and_d3_readonly(phase2b_env):
    owner_id = phase2b_env["owner_id"]
    user = phase2b_env["user"]

    async with phase2b_env["session_factory"]() as db:
        course = Course(id=uuid.uuid4(), user_id=owner_id, name="高等数学")
        db.add(course)
        await db.flush()

        # 10 道同知识点“极限”到期题：7 道 AI 题 + 2 道导入原题 + 1 道历史错题
        ai_probs = []
        for idx in range(7):
            p, _ = await _add_problem_with_srs(
                db,
                user_id=owner_id,
                course_id=course.id,
                question=f"AI 极限题 {idx}",
                source="extracted",
                knowledge_points=["极限"],
                due_delta=timedelta(hours=-10 - idx),
                stability=1.0,
            )
            ai_probs.append(p)

        imp_p1, _ = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="真题极限 1",
            source="imported",
            knowledge_points=["极限"],
            due_delta=timedelta(hours=-3),
            stability=2.0,
        )
        await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="真题极限 2",
            source="imported",
            knowledge_points=["极限"],
            due_delta=timedelta(hours=-1),
            stability=2.5,
        )
        wrong_p, _ = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="曾经做错的极限题",
            source="extracted",
            knowledge_points=["极限"],
            due_delta=timedelta(minutes=-30),
            lapses=1,
            total_reviews=2,
            total_correct=1,
        )

        # 另加 2 道无知识点且无章节的孤立题，验证不会互相误折
        orphan_1, _ = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="孤立题 1",
            knowledge_points=["general"],
            due_delta=timedelta(hours=-4),
        )
        orphan_2, _ = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="孤立题 2",
            knowledge_points=None,
            due_delta=timedelta(hours=-5),
        )
        await db.commit()

        # 记录调用前全部 ProblemSRS 状态快照（D3 纯只读断言）
        before_rows = (
            await db.execute(select(ProblemSRS).where(ProblemSRS.user_id == owner_id))
        ).scalars().all()
        before_snapshot = {
            r.id: (r.next_review_at, r.fsrs_stability, r.fsrs_reps, r.fsrs_lapses, r.total_reviews)
            for r in before_rows
        }

        res = await get_today_queue(
            limit=200,
            course_id=None,
            ahead_hours=0,
            new_cards=20,
            sprint=True,
            max_per_concept=1,
            course_quota=False,
            user=user,
            db=db,
        )

        # 10 道极限题折叠为 1 道（历史错题优先）+ 2 道孤立题 = 3 道
        assert res["counts"]["raw_due_total"] == 12
        assert res["counts"]["collapsed_by_concept"] == 9
        assert res["counts"]["due"] == 3
        due_ids = [item["problem_id"] for item in res["due"]]
        assert str(wrong_p.id) in due_ids
        assert str(orphan_1.id) in due_ids and str(orphan_2.id) in due_ids
        wrong_item = next(item for item in res["due"] if item["problem_id"] == str(wrong_p.id))
        assert wrong_item["collapsed_count"] == 9
        assert wrong_item["concept_label"] == "极限"

        # 当关闭 course_quota 时，保留下来的条目仍按 sort_key（最久未复习优先）有序
        due_timestamps = [datetime.fromisoformat(item["due_at"]).timestamp() for item in res["due"]]
        assert due_timestamps == sorted(due_timestamps)

        # D3 断言：problem_srs 零修改
        after_rows = (
            await db.execute(select(ProblemSRS).where(ProblemSRS.user_id == owner_id))
        ).scalars().all()
        after_snapshot = {
            r.id: (r.next_review_at, r.fsrs_stability, r.fsrs_reps, r.fsrs_lapses, r.total_reviews)
            for r in after_rows
        }
        assert after_snapshot == before_snapshot

        # 若无错题，则导入原题（1.5x）优先于更早到期的 AI 题（1.0x）
        wrong_p.is_archived = True
        await db.commit()
        res_no_wrong = await get_today_queue(
            limit=200,
            course_id=None,
            ahead_hours=0,
            new_cards=20,
            sprint=True,
            max_per_concept=1,
            user=user,
            db=db,
        )
        picked_ids = {item["problem_id"] for item in res_no_wrong["due"]}
        assert str(imp_p1.id) in picked_ids
        assert all(str(p.id) not in picked_ids for p in ai_probs)


@pytest.mark.asyncio
async def test_multi_course_fair_quota_budget_clipping_and_upcoming_cards(phase2b_env):
    owner_id = phase2b_env["owner_id"]
    user = phase2b_env["user"]
    now = _utcnow()

    async with phase2b_env["session_factory"]() as db:
        # 课程 A：强制冲刺（无 exam_date → days_left=None），4 道到期大题（每题 180s）
        c_sprint = Course(id=uuid.uuid4(), user_id=owner_id, name="考研数学", metadata_={"sprint": True})
        # 课程 B：普通课，含新闪卡（due_at=None）+ 12 小时后到期的 upcoming 闪卡 + 2 道题
        c_cards = Course(id=uuid.uuid4(), user_id=owner_id, name="操作系统")
        # 课程 C：积压普通课，5 道到期题
        c_backlog = Course(id=uuid.uuid4(), user_id=owner_id, name="数据结构")
        db.add_all([c_sprint, c_cards, c_backlog])
        await db.flush()

        for i in range(4):
            await _add_problem_with_srs(
                db,
                user_id=owner_id,
                course_id=c_sprint.id,
                question=f"数学冲刺 {i}",
                question_type="free_response",
                knowledge_points=[f"数学考点{i}"],
                due_delta=timedelta(hours=-1 - i),
            )
        for i in range(1):
            await _add_problem_with_srs(
                db,
                user_id=owner_id,
                course_id=c_cards.id,
                question=f"OS 题 {i}",
                question_type="mc",
                knowledge_points=[f"OS考点{i}"],
                due_delta=timedelta(hours=-1 - i),
            )
        for i in range(5):
            await _add_problem_with_srs(
                db,
                user_id=owner_id,
                course_id=c_backlog.id,
                question=f"DS 积压题 {i}",
                question_type="mc",
                knowledge_points=[f"DS考点{i}"],
                due_delta=timedelta(hours=-10 - i),
            )

        db.add(
            GeneratedAsset(
                id=uuid.uuid4(),
                batch_id=uuid.uuid4(),
                user_id=owner_id,
                course_id=c_cards.id,
                asset_type="flashcards",
                title="OS Cards",
                content={
                    "cards": [
                        {"id": "new-1", "front": "什么是死锁？", "back": "循环等待", "fsrs": {"due": None}},
                        {
                            "id": "up-1",
                            "front": "页表作用？",
                            "back": "虚实地址映射",
                            "fsrs": {"due": (now + timedelta(hours=12)).isoformat(), "stability": 3.0},
                        },
                    ]
                },
                metadata_={"count": 2},
                is_archived=False,
            )
        )
        await db.commit()

        # 同时开启 course_quota=True、budget_minutes=15、ahead_hours=24：绝不抛 None 比较异常
        res = await get_today_queue(
            limit=200,
            course_id=None,
            ahead_hours=24,
            new_cards=20,
            sprint=True,
            budget_minutes=15,
            max_per_concept=1,
            course_quota=True,
            user=user,
            db=db,
        )

        # 冲刺课按 2:1 配额优先，且不会把其他课完全饿死
        course_seq = [item["course_id"] for item in res["due"]]
        assert course_seq[0] == str(c_sprint.id)
        assert course_seq[1] == str(c_sprint.id)
        assert str(c_backlog.id) in course_seq
        assert str(c_cards.id) in course_seq

        # 预算裁剪生效且统计自洽
        assert res["counts"]["deferred_by_budget"] > 0
        assert res["counts"]["total_due"] + res["counts"]["deferred_by_budget"] == res["counts"]["raw_due_total"]
        assert sum(item["est_seconds"] for item in res["due"]) <= 15 * 60

        # ahead_hours=24 时，cards 必须同时包含 due 新卡和 upcoming 卡片
        card_ids = {c["id"] for c in res["cards"]}
        assert "new-1" in card_ids and "up-1" in card_ids

        # by_course 聚合必须与最终返回队列严格一致
        assert sum(c["due"] for c in res["by_course"]) == res["counts"]["due"]
        assert sum(c["upcoming"] for c in res["by_course"]) == len(res["upcoming"])

        # 极小预算保底测试：即使第 1 题超预算也至少保留 1 题
        c_heavy = Course(id=uuid.uuid4(), user_id=owner_id, name="单题超预算")
        db.add(c_heavy)
        await db.flush()
        await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=c_heavy.id,
            question="超长编程题",
            question_type="code_external",  # 300s
            due_delta=timedelta(hours=-1),
        )
        await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=c_heavy.id,
            question="第二道超长编程题",
            question_type="code_external",  # 300s
            due_delta=timedelta(hours=-1),
        )
        await db.commit()

        res_tiny = await get_today_queue(
            limit=200,
            course_id=c_heavy.id,
            ahead_hours=0,
            new_cards=20,
            sprint=True,
            budget_minutes=5,
            user=user,
            db=db,
        )
        assert len(res_tiny["due"]) == 1
        assert res_tiny["counts"]["deferred_by_budget"] == 1


@pytest.mark.asyncio
async def test_srs_exit_valves_same_day_guard_and_out_of_scope_exclusion(phase2b_env):
    client = phase2b_env["client"]
    owner_id = phase2b_env["owner_id"]
    user = phase2b_env["user"]

    async with phase2b_env["session_factory"]() as db:
        sprint_course = Course(id=uuid.uuid4(), user_id=owner_id, name="冲刺课", metadata_={"sprint": True})
        db.add(sprint_course)
        await db.flush()

        p_due, srs_due = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=sprint_course.id,
            question="待测 Easy 题",
            due_delta=timedelta(hours=-2),
            last_reviewed_delta=timedelta(days=-3),
            stability=2.0,
            reps=2,
            total_reviews=2,
            total_correct=1,
        )
        wa = WrongAnswer(
            id=uuid.uuid4(),
            user_id=owner_id,
            problem_id=p_due.id,
            course_id=sprint_course.id,
            user_answer="B",
            correct_answer="A",
            mastered=False,
        )
        p_oos, _ = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=sprint_course.id,
            question="已标超纲题",
            problem_metadata={"note_coverage": {"status": "out_of_scope"}},
            due_delta=timedelta(hours=-2),
        )
        db.add(wa)
        await db.commit()

    # 1. out_of_scope 默认排除
    q0 = await client.get("/api/today")
    assert q0.status_code == 200
    body0 = q0.json()
    assert body0["counts"]["out_of_scope_excluded"] == 1
    assert [item["problem_id"] for item in body0["due"]] == [str(p_due.id)]

    # 2. 首次 Easy（距上次复习 >= 1 天）：拉长间隔，skipped_same_day=False，且错题标 mastered=True
    easy_1 = await client.post(f"/api/quiz/problems/{p_due.id}/srs-action", json={"action": "easy"})
    assert easy_1.status_code == 200
    e1 = easy_1.json()
    assert e1["skipped_same_day"] is False
    assert e1["fsrs_stability"] > 2.0
    assert e1["next_review_at"] is not None

    async with phase2b_env["session_factory"]() as db:
        srs_after_1 = (
            await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == p_due.id))
        ).scalar_one()
        wa_after_1 = await db.get(WrongAnswer, wa.id)
        assert srs_after_1.total_reviews == 3
        assert srs_after_1.last_rating == 4
        assert wa_after_1.mastered is True

    # 3. 同日再次 Easy：触发同日防护，skipped_same_day=True，绝不双计 total_reviews
    easy_2 = await client.post(f"/api/quiz/problems/{p_due.id}/srs-action", json={"action": "easy"})
    assert easy_2.status_code == 200
    assert easy_2.json()["skipped_same_day"] is True

    async with phase2b_env["session_factory"]() as db:
        srs_after_2 = (
            await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == p_due.id))
        ).scalar_one()
        assert srs_after_2.total_reviews == 3
        # 把题重新设回已到期，继续测试 suspend / resume
        srs_after_2.next_review_at = _utcnow() - timedelta(hours=1)
        await db.commit()

    # 4. Suspend：移出今日队列、不归档题目、不误点亮冲刺横幅，并在题库返回 review_suspended=True
    sus = await client.post(f"/api/quiz/problems/{p_due.id}/srs-action", json={"action": "suspend"})
    assert sus.status_code == 200
    assert sus.json()["review_suspended"] is True

    q_sus = await client.get("/api/today")
    assert q_sus.status_code == 200
    assert q_sus.json()["counts"]["due"] == 0
    assert q_sus.json()["counts"]["suspended_excluded"] == 1
    assert q_sus.json()["sprint"]["active"] is False

    quiz_list = await client.get(f"/api/quiz/{sprint_course.id}")
    assert quiz_list.status_code == 200
    listed = {p["id"]: p for p in quiz_list.json()}
    assert listed[str(p_due.id)]["review_suspended"] is True

    # 5. Resume：重新回归今日队列
    res_resume = await client.post(f"/api/quiz/problems/{p_due.id}/srs-action", json={"action": "resume"})
    assert res_resume.status_code == 200
    assert res_resume.json()["review_suspended"] is False

    q_resumed = await client.get("/api/today")
    assert [item["problem_id"] for item in q_resumed.json()["due"]] == [str(p_due.id)]


@pytest.mark.asyncio
async def test_wrong_answer_retry_uses_unified_grader_and_writes_back_fsrs(phase2b_env):
    client = phase2b_env["client"]
    owner_id = phase2b_env["owner_id"]

    async with phase2b_env["session_factory"]() as db:
        course = Course(id=uuid.uuid4(), user_id=owner_id, name="C语言")
        db.add(course)
        await db.flush()

        p_multi, srs_multi = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="以下哪些是循环语句？",
            question_type="select_all",
            options={"A": "for", "B": "if", "C": "while"},
            correct_answer="A,C",
            due_delta=timedelta(hours=-5),
            last_reviewed_delta=timedelta(days=-2),
        )
        wa_multi_1 = WrongAnswer(
            id=uuid.uuid4(),
            user_id=owner_id,
            problem_id=p_multi.id,
            course_id=course.id,
            user_answer="A",
            correct_answer="A,C",
            mastered=False,
        )
        wa_multi_2 = WrongAnswer(
            id=uuid.uuid4(),
            user_id=owner_id,
            problem_id=p_multi.id,
            course_id=course.id,
            user_answer="B",
            correct_answer="A,C",
            mastered=False,
        )

        p_fill, srs_fill = await _add_problem_with_srs(
            db,
            user_id=owner_id,
            course_id=course.id,
            question="while 表达式为 _____ 时退出循环。",
            question_type="fill_blank",
            correct_answer="假（或 0）",
            due_delta=timedelta(hours=-5),
            last_reviewed_delta=timedelta(days=-2),
        )
        wa_fill = WrongAnswer(
            id=uuid.uuid4(),
            user_id=owner_id,
            problem_id=p_fill.id,
            course_id=course.id,
            user_answer="1",
            correct_answer="假（或 0）",
            mastered=False,
        )
        db.add_all([wa_multi_1, wa_multi_2, wa_fill])
        await db.commit()
        old_due_multi = srs_multi.next_review_at
        old_due_fill = srs_fill.next_review_at

    # 1. 多选题乱序 "C,A" 判对，同时将同题全部未掌握错题置为 mastered=True 并推进 FSRS + 写入 PracticeResult
    r_multi = await client.post(
        f"/api/wrong-answers/{wa_multi_1.id}/retry",
        json={"user_answer": "C,A"},
    )
    assert r_multi.status_code == 200
    assert r_multi.json()["is_correct"] is True

    async with phase2b_env["session_factory"]() as db:
        assert (await db.get(WrongAnswer, wa_multi_1.id)).mastered is True
        assert (await db.get(WrongAnswer, wa_multi_2.id)).mastered is True
        srs_m_after = (
            await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == p_multi.id))
        ).scalar_one()
        assert srs_m_after.next_review_at > old_due_multi
        pr_rows = (
            await db.execute(select(PracticeResult).where(PracticeResult.problem_id == p_multi.id))
        ).scalars().all()
        assert len(pr_rows) == 1 and pr_rows[0].is_correct is True

    # 2. 填空题语义等价判分（mock semantic grader）
    with patch(
        "services.diagnosis.text_grader.grade_text_answer_semantic",
        new=AsyncMock(return_value={"is_correct": True, "reason": "等价"}),
    ):
        r_fill = await client.post(
            f"/api/wrong-answers/{wa_fill.id}/retry",
            json={"user_answer": "0"},
        )
    assert r_fill.status_code == 200
    assert r_fill.json()["is_correct"] is True

    async with phase2b_env["session_factory"]() as db:
        assert (await db.get(WrongAnswer, wa_fill.id)).mastered is True
        srs_f_after = (
            await db.execute(select(ProblemSRS).where(ProblemSRS.problem_id == p_fill.id))
        ).scalar_one()
        assert srs_f_after.next_review_at > old_due_fill
