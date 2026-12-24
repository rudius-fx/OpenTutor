"""v0.49.2 题目集 AI 建章上限修复与导入中心章节策略可视化选择单元测试。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.problem_set import ProblemSet, ProblemSetSection
from models.user import User
from services.import_center import pipeline
from services.problem_sets import chapters_ai


async def _make_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'v0492.db'}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


@pytest.mark.asyncio
async def test_chapters_ai_allows_over_24_sections_and_commits_phase1(tmp_path, monkeypatch):
    engine, factory = await _make_session(tmp_path)
    try:
        async with factory() as db:
            user = User(name="u", email="u@example.com")
            db.add(user)
            await db.flush()
            ps = ProblemSet(owner_id=user.id, title="计算机网络", organization_mode="workbook")
            db.add(ps)
            await db.flush()
            for i in range(1, 35):
                db.add(
                    PracticeProblem(
                        problem_set_id=ps.id,
                        question_type="mc",
                        question=f"第 {i} 题：测试知识点 {i}",
                        options={"A": "1", "B": "2"},
                        correct_answer="A",
                        knowledge_points=[f"考点{i}"],
                    )
                )
            await db.commit()

            # 模拟 LLM 返回 35 个二级目录节点（7 大章 + 28 子节），不得被旧 [:24] 截断
            proposals = []
            for ch in range(1, 8):
                parent_title = f"第{ch}章 主题{ch}"
                proposals.append({"title": parent_title, "parent_title": None})
                for sub in range(1, 5):
                    proposals.append({"title": f"子节{ch}.{sub}", "parent_title": parent_title})
            # 额外加 1 个故意不分配题目的空叶子子节，验证自动剪枝
            proposals.append({"title": "空叶子子节", "parent_title": "第7章 主题7"})

            class _StubClient:
                provider_name = "openai"

                async def extract(self, sys_p: str, usr_p: str):
                    if "Propose ONLY the NEW canonical chapters" in sys_p:
                        return json.dumps(proposals, ensure_ascii=False), {}
                    payload = json.loads(usr_p)
                    # 验证候选目录仅含叶子章节（29 个），不包含 7 个父章
                    assert "第1章 主题1" not in sys_p or '"parent_title": "第1章 主题1"' in sys_p
                    # 仅分配到前 28 个子节，第 29 个（index 28）“空叶子子节”保持 0 题
                    return json.dumps(
                        {
                            "assignments": [
                                {"i": p["i"], "chapter_index": (p["i"] % 28)}
                                for p in payload["problems"]
                            ]
                        }
                    ), {}

            monkeypatch.setattr(chapters_ai, "_get_optional_llm_client", lambda tier="fast": _StubClient())

            res = await chapters_ai.reconcile_problem_set_chapters(
                db,
                problem_set_id=ps.id,
                user=user,
                allow_create_sections=True,
                mode="unassigned_only",
                use_llm=True,
            )
            await db.commit()

            # 7 大章 + 28 有题子节 = 35；“空叶子子节”已被自动剪枝
            assert res["sections_created"] == 35
            assert res["problems_assigned"] == 34
            assert res["problems_still_unassigned"] == 0
            # 验证所有父章直挂题目数为 0（父章数量严格等于子章之和）
            all_secs = (
                await db.execute(select(ProblemSetSection).where(ProblemSetSection.problem_set_id == ps.id))
            ).scalars().all()
            parent_ids = {s.parent_id for s in all_secs if s.parent_id is not None}
            parent_direct_probs = (
                await db.execute(
                    select(PracticeProblem).where(
                        PracticeProblem.problem_set_id == ps.id,
                        PracticeProblem.section_id.in_(parent_ids),
                    )
                )
            ).scalars().all()
            assert parent_direct_probs == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_import_apply_section_chapter_strategies_and_stats(tmp_path, monkeypatch):
    engine, factory = await _make_session(tmp_path)
    try:
        async with factory() as db:
            user = User(name="u2", email="u2@example.com")
            db.add(user)
            await db.commit()

            # 构造 10 道候选题：3 题有 chapter_hint，7 题无 chapter_hint
            candidates = [
                {
                    "question": f"候选题目 {i} 内容测试",
                    "question_type": "mc",
                    "options": {"A": "甲", "B": "乙"},
                    "correct_answer": "A",
                    "chapter_hint": "第1章 绪论" if i <= 3 else None,
                    "knowledge_points": [f"KP{i}"],
                }
                for i in range(1, 11)
            ]
            ch_plan = {
                "reorder_by_file": False,
                "matched_count": 0,
                "new_count": 1,
                "existing_count": 0,
                "items": [
                    {
                        "file_title": "第1章 绪论",
                        "normalized_key": "绪论",
                        "action": "create",
                        "matched_node_id": None,
                        "matched_node_title": None,
                        "confidence": 1.0,
                        "parent_id": None,
                        "parent_title": None,
                        "level": 0,
                        "insert_after_node_id": None,
                        "insert_before_node_id": None,
                    }
                ],
            }

            async def _create_job() -> uuid.UUID:
                job_id = uuid.uuid4()
                asset = GeneratedAsset(
                    id=job_id,
                    user_id=user.id,
                    course_id=None,
                    asset_type=pipeline.UNIFIED_IMPORT_ASSET_TYPE,
                    title="test-job",
                    content={
                        "status": "ready_for_review",
                        "phase": "分析完成，等待确认应用",
                        "completed_steps": 1,
                        "total_steps": 1,
                        "options": {"import_mode": "bank"},
                        "sources_summary": [{"filename": "mix.json"}],
                        "chapter_plan": ch_plan,
                        "problem_count": len(candidates),
                        "problem_previews": [],
                        "candidate_problems": candidates,
                        "flashcard_count": 0,
                        "candidate_flashcards": [],
                        "warnings": [],
                    },
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                )
                db.add(asset)
                await db.commit()
                return job_id

            # 1) 验证 _serialize_unified_job 从 candidate_problems 兜底计算精确全量 chapter_hint_stats
            job_ai_id = await _create_job()
            serialized = await pipeline.get_unified_import_job(db, user_id=user.id, job_id=job_ai_id)
            assert serialized["chapter_hint_stats"] == {"total": 10, "with_hint": 3, "without_hint": 7}

            # 2) 策略 ai_reorganize：跳过文件雏形，直接由 reconcile_problem_set_chapters 统一建章归章
            reconcile_calls: list[dict] = []

            async def _fake_reconcile(
                session, *, problem_set_id, user, allow_create_sections, mode, use_llm
            ):
                reconcile_calls.append(
                    {
                        "problem_set_id": problem_set_id,
                        "allow_create_sections": allow_create_sections,
                        "mode": mode,
                        "use_llm": use_llm,
                    }
                )
                # 校验此时不应存在文件自带的 "第1章 绪论" 雏形
                existing_secs = (
                    await session.execute(
                        select(ProblemSetSection).where(ProblemSetSection.problem_set_id == problem_set_id)
                    )
                ).scalars().all()
                assert existing_secs == []
                return {
                    "sections_created": 8,
                    "problems_assigned": 10,
                    "problems_unchanged": 0,
                    "problems_still_unassigned": 0,
                    "used_llm": True,
                    "created_sections": [],
                }

            monkeypatch.setattr(
                "services.problem_sets.chapters_ai.reconcile_problem_set_chapters",
                _fake_reconcile,
            )

            done_ai = await pipeline.apply_unified_import_job(
                db,
                user_id=user.id,
                user=user,
                job_id=job_ai_id,
                target_mode="new_set",
                new_set_title="AI重构集",
                new_set_organization_mode="workbook",
                section_chapter_strategy="ai_reorganize",
                mount_to_course=False,
                import_mode="bank",
            )
            assert len(reconcile_calls) == 1
            assert reconcile_calls[0]["mode"] == "unassigned_only"
            assert done_ai["apply_result"]["sections_created"] == 8
            assert done_ai["apply_result"]["ai_chapter_reconcile"]["status"] == "ok"

            # 3) 策略 ai_reorganize 异常隔离：LLM 失败不回滚已入库题目，且记录 warning
            job_err_id = await _create_job()

            async def _boom_reconcile(*args, **kwargs):
                raise RuntimeError("upstream timeout")

            monkeypatch.setattr(
                "services.problem_sets.chapters_ai.reconcile_problem_set_chapters",
                _boom_reconcile,
            )
            done_err = await pipeline.apply_unified_import_job(
                db,
                user_id=user.id,
                user=user,
                job_id=job_err_id,
                target_mode="new_set",
                new_set_title="容错集",
                new_set_organization_mode="workbook",
                section_chapter_strategy="ai_reorganize",
                mount_to_course=False,
                import_mode="bank",
            )
            assert done_err["status"] == "applied"
            assert done_err["apply_result"]["problems_created"] == 10
            assert done_err["apply_result"]["ai_chapter_reconcile"]["status"] == "failed"
            assert any("ai_chapter_reconcile_failed" in w for w in done_err["warnings"])

            # 4) 旧参数向后兼容：create_sections_from_chapters=True（不传 section_chapter_strategy）走 from_files
            job_compat_id = await _create_job()
            done_compat = await pipeline.apply_unified_import_job(
                db,
                user_id=user.id,
                user=user,
                job_id=job_compat_id,
                target_mode="new_set",
                new_set_title="文件自带集",
                new_set_organization_mode="workbook",
                create_sections_from_chapters=True,
                mount_to_course=False,
                import_mode="bank",
            )
            assert done_compat["apply_result"]["section_chapter_strategy"] == "from_files"
            assert done_compat["apply_result"]["sections_created"] == 1
    finally:
        await engine.dispose()
