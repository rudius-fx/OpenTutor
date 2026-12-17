"""M1c 概念级 FSRS + 04:00 日切调度切换与影子对账测试套件。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import sys
from pathlib import Path
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import models  # noqa: F401
from database import Base
from libs.datetime_utils import as_utc
from libs.schedule_clock import (
    due_date_from_scheduled_days,
    horizon_study_day,
    overdue_days_for_date,
    study_day_for,
)
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from models.progress import LearningProgress
from models.user import User
from services.knowledge.concept_manager import merge_concepts
from services.loom_mastery import (
    apply_concept_srs_action,
    classify_problem_evidence_mode,
    record_problem_concept_evidence,
    update_concept_mastery,
)
from services.practice.srs_actions import apply_problem_srs_action
from services.review.concept_queue import build_shadow_diff
from services.review.queue_builder import build_today_queue

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from scripts.backfill_concept_mastery import backfill_concept_mastery


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


async def _seed_user_course(db: AsyncSession, *, concept_enabled: bool | None = None, name: str = "C 语言"):
    user = User(name="Learner")
    db.add(user)
    await db.flush()
    meta = {}
    if concept_enabled is not None:
        meta["concept_scheduling_enabled"] = concept_enabled
    course = Course(user_id=user.id, name=name, metadata_=meta)
    db.add(course)
    await db.flush()
    return user, course


# ── 1. 本地日切时钟（P4） ──


def test_schedule_clock_day_cutoff_and_overdue():
    # Asia/Shanghai (UTC+8): 2026-12-17 03:59:59+08:00 == 2026-12-16 19:59:59Z
    before_cutoff = datetime(2026, 12, 16, 19, 59, 59, tzinfo=timezone.utc)
    at_cutoff = datetime(2026, 12, 16, 20, 0, 0, tzinfo=timezone.utc)

    assert study_day_for(before_cutoff, tz_name="Asia/Shanghai", cutoff_hour=4) == date(2026, 12, 16)
    assert study_day_for(at_cutoff, tz_name="Asia/Shanghai", cutoff_hour=4) == date(2026, 12, 17)

    # ahead_hours 换算到未来逻辑日
    assert horizon_study_day(at_cutoff, ahead_hours=24, tz_name="Asia/Shanghai", cutoff_hour=4) == date(2026, 12, 18)
    assert due_date_from_scheduled_days(at_cutoff, 3, tz_name="Asia/Shanghai", cutoff_hour=4) == date(2026, 12, 20)

    # 按天逾期
    assert overdue_days_for_date(date(2026, 12, 17), date(2026, 12, 17)) == (False, 0)
    assert overdue_days_for_date(date(2026, 12, 15), date(2026, 12, 17)) == (True, 2)
    assert overdue_days_for_date(date(2026, 12, 19), date(2026, 12, 17)) == (False, 0)


# ── 2. 双时钟状态机：首次答错 FSRS 衰减、阶梯重试、跨 04:00 日切不误报逾期 ──


@pytest.mark.asyncio
async def test_wrong_answer_decays_stability_once_and_avoids_cutoff_false_overdue(factory):
    async with factory() as db:
        user, course = await _seed_user_course(db, concept_enabled=True)
        node = KnowledgeNode(course_id=course.id, name="指针", canonical_name="指针")
        db.add(node)
        await db.flush()

        # 先建立一个高 stability 的已掌握概念
        day1 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc)
        cm = await update_concept_mastery(db, user.id, "指针", course.id, correct=True, now=day1)
        assert cm is not None
        cm.stability_days = 30.0
        cm.fsrs_difficulty = 4.2
        cm.practice_count = 5
        await db.flush()

        # 2026-12-17 03:55+08:00 (2026-12-16 19:55Z) 首次答错 → stability 必须衰减，learning_step=1，retry_at=+1m
        t_wrong1 = datetime(2026, 12, 16, 19, 55, 0, tzinfo=timezone.utc)
        cm = await update_concept_mastery(db, user.id, "指针", course.id, correct=False, now=t_wrong1)
        assert cm is not None
        assert cm.learning_step == 1
        assert cm.stability_days < 30.0  # 首次答错必须衰减
        decayed_stability = cm.stability_days
        assert as_utc(cm.retry_at) == t_wrong1 + timedelta(minutes=1)
        assert cm.due_date == date(2026, 12, 16)

        # 阶梯内 03:56+08:00 再次答错 → 不重复衰减 stability，learning_step=2，retry_at=04:06+08:00（跨日切归属 12-17）
        t_wrong2 = datetime(2026, 12, 16, 19, 56, 0, tzinfo=timezone.utc)
        cm = await update_concept_mastery(db, user.id, "指针", course.id, correct=False, now=t_wrong2)
        assert cm is not None
        assert cm.learning_step == 2
        assert cm.stability_days == pytest.approx(decayed_stability)  # 阶梯内不二次衰减
        assert as_utc(cm.retry_at) == t_wrong2 + timedelta(minutes=10)
        assert cm.due_date == date(2026, 12, 17)
        # 到了 04:06+08:00 逻辑日为 2026-12-17，不应误报逾期
        assert overdue_days_for_date(cm.due_date, date(2026, 12, 17)) == (False, 0)

        # 04:07+08:00 重试答对 → 清零 learning_step/retry_at，due_date 推进至少 1 天
        t_ok = datetime(2026, 12, 16, 20, 7, 0, tzinfo=timezone.utc)
        cm = await update_concept_mastery(db, user.id, "指针", course.id, correct=True, now=t_ok)
        assert cm is not None
        assert cm.learning_step == 0
        assert cm.retry_at is None
        assert cm.due_date >= date(2026, 12, 18)


# ── 3. 拆雷（§9.2）、degraded 连降 3 次标 needs_variant（§9.3）、一题多概念与闪卡边界（§9.5/9.6） ──


@pytest.mark.asyncio
async def test_degraded_streak_needs_variant_and_sync_no_typeerror(factory):
    async with factory() as db:
        user, course = await _seed_user_course(db, concept_enabled=True)
        cnode = CourseContentTree(course_id=course.id, title="第1章", content="指针基础", identity_key="node_01")
        db.add(cnode)
        await db.flush()
        kn1 = KnowledgeNode(course_id=course.id, name="指针", canonical_name="指针", content_node_id=cnode.id)
        kn2 = KnowledgeNode(course_id=course.id, name="数组", canonical_name="数组", content_node_id=cnode.id)
        db.add_all([kn1, kn2])
        # 故意写入 naive datetime 的 LearningProgress 验证拆雷不报 TypeError
        lp = LearningProgress(
            user_id=user.id,
            course_id=course.id,
            content_node_id=cnode.id,
            next_review_at=datetime(2026, 12, 20, 0, 0, 0),
        )
        db.add(lp)
        await db.flush()

        # 连续 3 次 degraded 答对：不推进 stability，due_date = today+1，同步更新 next_review_at，第 3 次标 needs_variant=True
        base = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc)
        for i in range(3):
            t = base + timedelta(days=i)
            cm = await update_concept_mastery(
                db, user.id, "指针", course.id, correct=True, evidence_mode="degraded", now=t
            )
            assert cm is not None
            assert cm.stability_days == pytest.approx(1.0)
            assert cm.due_date == study_day_for(t) + timedelta(days=1)
            assert cm.next_review_at is not None
            assert as_utc(cm.last_practiced_at) == t
        assert cm.degraded_evidence_streak == 3
        assert cm.needs_variant is True

        # 答错保留既有 needs_variant=True 不清空
        cm = await update_concept_mastery(db, user.id, "指针", course.id, correct=False, now=base + timedelta(days=3))
        assert cm is not None
        assert cm.needs_variant is True

        # 一题多概念：仅主概念 kn1 推进排期，副概念 kn2 只更新 mastery（due_date 保持 None）
        prob = PracticeProblem(
            course_id=course.id,
            content_node_id=cnode.id,
            question_type="mc",
            question="指针与数组",
            knowledge_points=["指针", "数组"],
        )
        db.add(prob)
        await db.flush()
        await record_problem_concept_evidence(
            db, user_id=user.id, problem=prob, is_correct=True, evidence_mode="fresh", now=base + timedelta(days=4)
        )
        cm2 = (
            await db.execute(
                select(ConceptMastery).where(
                    ConceptMastery.user_id == user.id,
                    ConceptMastery.knowledge_node_id == kn2.id,
                )
            )
        ).scalars().one()
        assert cm2.practice_count == 1
        assert cm2.due_date is None

        # 闪卡模式（advance_schedule=False）：不推进 due_date
        await update_concept_mastery(
            db, user.id, "数组", course.id, correct=True, advance_schedule=False, evidence_mode="flashcard", now=base + timedelta(days=5)
        )
        await db.refresh(cm2)
        assert cm2.practice_count == 2
        assert cm2.due_date is None


# ── 4. 概念级退场阀（easy 独立同日防护 / suspend / resume）与单题 easy 联动 ──


@pytest.mark.asyncio
async def test_concept_srs_actions_and_problem_easy_sync(factory):
    async with factory() as db:
        user, course = await _seed_user_course(db, concept_enabled=True)
        kn = KnowledgeNode(course_id=course.id, name="递归", canonical_name="递归")
        db.add(kn)
        await db.flush()
        prob = PracticeProblem(
            course_id=course.id,
            question_type="mc",
            question="递归终止条件",
            knowledge_points=["递归"],
        )
        db.add(prob)
        await db.flush()

        t1 = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc)
        # 单题 Easy 联动主概念 Easy
        res1 = await apply_problem_srs_action(db, user_id=user.id, problem=prob, action="easy", now=t1)
        assert res1["skipped_same_day"] is False

        cm = (
            await db.execute(
                select(ConceptMastery).where(
                    ConceptMastery.user_id == user.id,
                    ConceptMastery.knowledge_node_id == kn.id,
                )
            )
        ).scalars().one()
        assert cm.practice_count == 1
        assert cm.due_date is not None
        first_stability = cm.stability_days

        # 同日再次点概念 Easy → skipped_same_day=True，不双计 reps
        res2 = await apply_concept_srs_action(
            db, user_id=user.id, course_id=course.id, concept_id=kn.id, action="easy", now=t1 + timedelta(hours=2)
        )
        assert res2["skipped_same_day"] is True
        await db.refresh(cm)
        assert cm.practice_count == 1
        assert cm.stability_days == pytest.approx(first_stability)

        # Suspend / Resume
        res_sus = await apply_concept_srs_action(
            db, user_id=user.id, course_id=course.id, concept_id=kn.id, action="suspend", now=t1
        )
        assert res_sus["review_suspended"] is True
        res_res = await apply_concept_srs_action(
            db, user_id=user.id, course_id=course.id, concept_id=kn.id, action="resume", now=t1
        )
        assert res_res["review_suspended"] is False


# ── 5. 概念合并完整保留 M1c 新增 8 列 ──


@pytest.mark.asyncio
async def test_merge_concepts_preserves_m1c_scheduling_columns(factory):
    async with factory() as db:
        user, course = await _seed_user_course(db, concept_enabled=True)
        target = KnowledgeNode(course_id=course.id, name="链表", canonical_name="链表")
        source = KnowledgeNode(course_id=course.id, name="单链表", canonical_name="单链表")
        db.add_all([target, source])
        await db.flush()

        t_now = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc)
        await update_concept_mastery(db, user.id, "单链表", course.id, correct=False, now=t_now)
        src_cm = (
            await db.execute(select(ConceptMastery).where(ConceptMastery.knowledge_node_id == source.id))
        ).scalars().one()
        src_cm.needs_variant = True
        src_cm.degraded_evidence_streak = 3
        await db.flush()

        await merge_concepts(db, course_id=course.id, source_ids=[source.id], target_id=target.id)
        merged_cm = (
            await db.execute(select(ConceptMastery).where(ConceptMastery.knowledge_node_id == target.id))
        ).scalars().one()
        assert merged_cm.due_date is not None
        assert merged_cm.learning_step == 1
        assert merged_cm.retry_at is not None
        assert merged_cm.needs_variant is True
        assert merged_cm.degraded_evidence_streak == 3


# ── 6. 概念队列：P3 选代表题、跨概念同题去重次优回退、跨课混合分流、只读不变量与影子对账 ──


@pytest.mark.asyncio
async def test_concept_queue_p3_dedup_mixed_mode_readonly_and_shadow_diff(factory):
    async with factory() as db:
        user, c_concept = await _seed_user_course(db, concept_enabled=True, name="概念课")
        c_problem = Course(user_id=user.id, name="旧题目课", metadata_={"concept_scheduling_enabled": False})
        db.add(c_problem)
        await db.flush()

        now = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc)
        today = study_day_for(now)

        # 概念 A（逾期 3 天）与概念 B（逾期 1 天）共享题 p_shared；概念 B 另有备用题 p_b_alt（冷却中）
        # 概念 C（逾期 2 天）无任何题目 → 计入 concepts_without_problem
        kn_a = KnowledgeNode(course_id=c_concept.id, name="概念A", canonical_name="概念a")
        kn_b = KnowledgeNode(course_id=c_concept.id, name="概念B", canonical_name="概念b")
        kn_c = KnowledgeNode(course_id=c_concept.id, name="概念C", canonical_name="概念c")
        db.add_all([kn_a, kn_b, kn_c])
        await db.flush()

        p_shared = PracticeProblem(
            course_id=c_concept.id, question_type="mc", question="共享题", knowledge_points=["概念A", "概念B"]
        )
        p_b_alt = PracticeProblem(
            course_id=c_concept.id, question_type="mc", question="概念B备用冷却题", knowledge_points=["概念B"]
        )
        p_legacy = PracticeProblem(
            course_id=c_problem.id, question_type="mc", question="旧题目课到期题", knowledge_points=[]
        )
        db.add_all([p_shared, p_b_alt, p_legacy])
        await db.flush()

        # p_b_alt 处于冷却中；p_legacy 在旧题目课到期
        srs_b_alt = ProblemSRS(
            user_id=user.id, course_id=c_concept.id, problem_id=p_b_alt.id,
            next_review_at=now + timedelta(days=5), fsrs_stability=5.0, fsrs_state="review",
        )
        srs_legacy = ProblemSRS(
            user_id=user.id, course_id=c_problem.id, problem_id=p_legacy.id,
            next_review_at=now - timedelta(hours=2), fsrs_stability=1.0, fsrs_state="review",
        )
        db.add_all([srs_b_alt, srs_legacy])

        # 为三个概念初始化到期 ConceptMastery
        for kn, delta_days in ((kn_a, -3), (kn_b, -1), (kn_c, -2)):
            cm = await update_concept_mastery(db, user.id, kn.name, c_concept.id, correct=True, now=now - timedelta(days=10))
            assert cm is not None
            cm.due_date = today + timedelta(days=delta_days)
            cm.next_review_at = now + timedelta(days=delta_days)
        await db.commit()

        # 记录调用前快照以验证 100% 只读不变量
        srs_before = [(r.id, r.next_review_at, r.fsrs_stability, r.fsrs_reps) for r in (await db.execute(select(ProblemSRS).order_by(ProblemSRS.id))).scalars().all()]
        cm_before = [(r.id, r.due_date, r.stability_days, r.practice_count) for r in (await db.execute(select(ConceptMastery).order_by(ConceptMastery.id))).scalars().all()]

        q = await build_today_queue(db, user_id=user.id, now=now)
        assert q["observability"]["scheduling_mode"] == "mixed"
        assert q["observability"]["concepts_due"] == 3
        assert q["observability"]["concepts_without_problem"] == 1  # 仅概念 C
        assert q["observability"]["cooldown_conflicts"] == 1  # 概念 B 回退到冷却中的 p_b_alt

        due_by_pid = {item["problem_id"]: item for item in q["due"] if item["kind"] == "problem"}
        assert str(p_shared.id) in due_by_pid
        assert due_by_pid[str(p_shared.id)]["concept_id"] == str(kn_a.id)
        assert str(p_b_alt.id) in due_by_pid
        assert due_by_pid[str(p_b_alt.id)]["selection_mode"] == "degraded_cooldown"
        assert str(p_legacy.id) in due_by_pid

        # 影子对账端点（同时覆盖 now=None 默认分支，确保不缺 timezone 导入）
        diff = await build_shadow_diff(db, user_id=user.id, course_id=c_concept.id, now=now)
        assert diff["problem_queue"]["due_count"] == 0
        assert diff["concept_queue"]["due_count"] == 2
        assert len(diff["diff"]["only_in_concept_queue"]) == 2

        diff_default_now = await build_shadow_diff(db, user_id=user.id, course_id=c_concept.id)
        assert "observability" in diff_default_now

        # 确认 100% 只读不变量：problem_srs 与 concept_mastery 逐字节不变
        srs_after = [(r.id, r.next_review_at, r.fsrs_stability, r.fsrs_reps) for r in (await db.execute(select(ProblemSRS).order_by(ProblemSRS.id))).scalars().all()]
        cm_after = [(r.id, r.due_date, r.stability_days, r.practice_count) for r in (await db.execute(select(ConceptMastery).order_by(ConceptMastery.id))).scalars().all()]
        assert srs_after == srs_before
        assert cm_after == cm_before

        # classify_problem_evidence_mode 判定 p_b_alt 所属概念 B 全部在冷却 → 但 p_shared 未冷却所以为 repeat
        assert await classify_problem_evidence_mode(db, user_id=user.id, problem=p_b_alt, now=now) == "repeat"
        # 当 p_shared 也进入冷却后，p_b_alt 判定为 degraded
        db.add(ProblemSRS(user_id=user.id, course_id=c_concept.id, problem_id=p_shared.id, next_review_at=now + timedelta(days=3)))
        await db.flush()
        assert await classify_problem_evidence_mode(db, user_id=user.id, problem=p_b_alt, now=now) == "degraded"


# ── 7. 幂等回填脚本（三类存量数据 + --dry-run） ──


@pytest.mark.asyncio
async def test_backfill_concept_mastery_three_cases_and_idempotency(factory):
    async with factory() as db:
        user, course = await _seed_user_course(db, concept_enabled=False)
        now = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc)

        kn1 = KnowledgeNode(course_id=course.id, name="递归", canonical_name="递归")
        kn2 = KnowledgeNode(course_id=course.id, name="动态规划", canonical_name="动态规划")
        kn3 = KnowledgeNode(course_id=course.id, name="贪心", canonical_name="贪心")
        db.add_all([kn1, kn2, kn3])
        await db.flush()

        # Case 1: 存量 ConceptMastery 有 next_review_at 但 due_date IS NULL
        cm1 = await update_concept_mastery(db, user.id, "递归", course.id, correct=True, now=now)
        assert cm1 is not None
        cm1.due_date = None

        # Case 2: 无 ConceptMastery，仅有 PracticeResult
        p2 = PracticeProblem(course_id=course.id, question_type="mc", question="DP题", knowledge_points=["动态规划"])
        # Case 3: 无 ConceptMastery 且无 PracticeResult，仅有 ProblemSRS
        p3 = PracticeProblem(course_id=course.id, question_type="mc", question="贪心题", knowledge_points=["贪心"])
        db.add_all([p2, p3])
        await db.flush()

        db.add(PracticeResult(problem_id=p2.id, user_id=user.id, user_answer="A", is_correct=True, answered_at=now - timedelta(days=2)))
        db.add(ProblemSRS(user_id=user.id, course_id=course.id, problem_id=p3.id, next_review_at=now + timedelta(days=2), fsrs_stability=2.5, total_reviews=2, total_correct=2))
        await db.commit()

        course_id = course.id
        # dry-run 不落盘
        dry_report = await backfill_concept_mastery(db, course_id=course_id, dry_run=True)
        assert dry_report["created"] == 2
        assert dry_report["updated_due_date"] == 1
        assert dry_report["zero_null_due_gate_passed"] is True

        # 正式执行
        apply_report = await backfill_concept_mastery(db, course_id=course_id, dry_run=False)
        assert apply_report["created"] == 2
        assert apply_report["updated_due_date"] == 1
        assert apply_report["zero_null_due_gate_passed"] is True

        # 再次执行必须 100% 幂等
        rerun_report = await backfill_concept_mastery(db, course_id=course_id, dry_run=False)
        assert rerun_report["created"] == 0
        assert rerun_report["updated_due_date"] == 0
        assert rerun_report["zero_null_due_gate_passed"] is True
