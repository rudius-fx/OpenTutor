"""题目集 AI 章节生成与批量归章服务（支持根据题目内容自动建章 + 批量归属章节）。"""

from __future__ import annotations

import asyncio
from collections import Counter
import json
import logging
import re
from typing import Any, Literal
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import resolve_import_llm_concurrency
from libs.text_utils import parse_llm_json
from models.practice import PracticeProblem
from models.problem_set import ProblemSetSection
from models.user import User
from services.import_center.chapter_alignment import (
    clean_chapter_title,
    is_question_type_group_heading,
    normalize_chapter_key,
)
from services.problem_sets.access import get_problem_set_for_edit_or_404

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}|[\u4e00-\u9fff]")

_GENERATE_CHAPTERS_PROMPT = """You are an expert curriculum designer organizing a question bank into a clean textbook-style chapter directory.

Given:
- The problem set title
- Existing chapters (may be empty)
- Aggregated knowledge points (with frequencies) and representative problem snippets from the problem set

Task:
Propose ONLY the NEW canonical chapters (and optional 2nd-level sub-sections) needed to cover the problems that are NOT already well-covered by the existing chapters.

Strict rules:
1. NEVER duplicate or re-create an existing chapter (even with slightly different wording). If existing chapters already cover all problems, return an empty JSON array `[]`.
2. Use clean, concise, textbook-style chapter titles in the same language as the problems (e.g. "第1章 计算机网络概述", "物理层与数据通信", "传输层（TCP/UDP）", "应用层协议").
3. NEVER use question types ("选择题", "计算题", "填空题") or file/homework names ("作业9", "期末汇总") as chapter titles.
4. Keep the total chapter count (existing + new) clean and practical: typically 4 to 14 top-level chapters (at most 2 levels: top-level chapter -> sub-section). When `target_problem_count >= 80`, you MUST organize into a complete 2-level textbook directory (typically 5 to 12 top-level chapters, each with 2 to 6 focused 2nd-level sub-sections) covering ALL major topic domains in `top_knowledge_points` without omitting later chapters.
5. Output ONLY a valid JSON array of objects:
   [{"title": "<new chapter title>", "parent_title": "<null or exact title of an existing or earlier new top-level chapter>"}]
6. No markdown fences, no commentary."""

_ASSIGN_PROBLEMS_PROMPT = """You are a precise academic problem classifier.
Given a numbered list of chapters and a batch of problems (each with index `i`, question snippet `q`, and knowledge points `kp`), assign each problem to the single best-matching chapter.

Strict rules:
1. Prefer the most specific matching chapter/sub-section. When a parent chapter has child sub-sections, ALWAYS assign to a matching child sub-section; only assign to the parent chapter if the problem genuinely spans multiple sub-sections or is a general overview of that chapter.
2. Only return `null` for `chapter_index` if the problem truly does not fit ANY chapter.
3. Output ONLY a valid JSON object:
   {"assignments": [{"i": 0, "chapter_index": 2}]}
4. Cover every problem index `i` from the input batch. No markdown fences, no commentary."""


def _extract_tokens(text: str) -> set[str]:
    low = (text or "").lower()
    if not low.strip():
        return set()
    return set(_TOKEN_RE.findall(low))


def _is_real_llm_client(client: Any) -> bool:
    if client is None:
        return False
    if getattr(client, "provider_name", None) == "mock":
        return False
    if client.__class__.__name__.startswith("Mock"):
        return False
    return True


def _get_optional_llm_client(tier: str = "fast") -> Any | None:
    from libs.exceptions import LLMUnavailableError
    from services.llm.errors import is_fatal_llm_error

    try:
        from services.llm.router import get_llm_client

        client = get_llm_client(tier)
        if _is_real_llm_client(client):
            return client
        return None
    except Exception as exc:
        # 401/402/403 或熔断欠费/鉴权错误严禁静默返回 None 降级规则，必须立即向上抛出
        fatal, fatal_msg = is_fatal_llm_error(exc)
        if fatal:
            raise LLMUnavailableError(fatal_msg) from exc
        return None


def _extract_problem_kps(prob: PracticeProblem) -> list[str]:
    raw = prob.knowledge_points
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        if s and len(s) <= 60:
            out.append(s)
    return out


def _score_problem_against_chapter(prob: PracticeProblem, chapter_title: str) -> float:
    """确定性规则打分：结合知识点与题干词项重合度匹配章节。"""
    ch_norm = normalize_chapter_key(chapter_title)
    if not ch_norm:
        return 0.0
    ch_tokens = _extract_tokens(ch_norm)
    if not ch_tokens:
        return 0.0

    score = 0.0
    kps = _extract_problem_kps(prob)
    for kp in kps:
        kp_norm = normalize_chapter_key(kp)
        if not kp_norm:
            continue
        if kp_norm == ch_norm or (len(kp_norm) >= 2 and (kp_norm in ch_norm or ch_norm in kp_norm)):
            score = max(score, 1.0)
            break
        kp_tokens = _extract_tokens(kp_norm)
        if kp_tokens:
            overlap = len(kp_tokens & ch_tokens) / max(1, min(len(kp_tokens), len(ch_tokens)))
            score = max(score, 0.85 * overlap)

    q_text = str(prob.question or "")[:300]
    q_norm = normalize_chapter_key(q_text)
    if len(ch_norm) >= 2 and ch_norm in q_norm:
        score = max(score, 0.8)
    else:
        q_tokens = _extract_tokens(q_text)
        if q_tokens:
            inter = len(ch_tokens & q_tokens)
            if inter > 0:
                cov = inter / max(1, len(ch_tokens))
                score = max(score, 0.65 * cov)
    return round(score, 4)


def _match_problem_by_rules(
    prob: PracticeProblem,
    chapters: list[ProblemSetSection],
) -> uuid.UUID | None:
    best_id: uuid.UUID | None = None
    best_score = 0.0
    for sec in chapters:
        sc = _score_problem_against_chapter(prob, sec.title)
        if sc > best_score:
            best_score = sc
            best_id = sec.id
    if best_score >= 0.30 and best_id is not None:
        return best_id
    return None


def _propose_chapters_by_rules(
    *,
    set_title: str,
    problems: list[PracticeProblem],
    existing_chapters: list[ProblemSetSection],
) -> list[dict[str, str | None]]:
    """无 LLM 时的确定性建章兜底：基于高频 knowledge_points 聚类生成章节。"""
    existing_keys = {normalize_chapter_key(sec.title) for sec in existing_chapters}
    kp_counter: Counter[str] = Counter()
    kp_display: dict[str, str] = {}
    for prob in problems:
        seen_in_prob: set[str] = set()
        for kp in _extract_problem_kps(prob):
            cleaned = clean_chapter_title(kp)
            if not cleaned or is_question_type_group_heading(cleaned):
                continue
            nk = normalize_chapter_key(cleaned)
            if not nk or nk in existing_keys or nk in seen_in_prob:
                continue
            seen_in_prob.add(nk)
            kp_counter[nk] += 1
            kp_display.setdefault(nk, cleaned)

    proposals: list[dict[str, str | None]] = []
    min_freq = 2 if len(problems) >= 6 else 1
    for nk, cnt in kp_counter.most_common(12):
        if cnt < min_freq and len(proposals) >= 3:
            break
        proposals.append({"title": kp_display[nk][:200], "parent_title": None})
        if len(proposals) >= 10:
            break

    if not proposals and not existing_chapters and problems:
        fallback_title = f"{set_title.strip()[:60]} 综合章节" if set_title.strip() else "综合章节"
        proposals.append({"title": fallback_title, "parent_title": None})
    return proposals


async def _propose_chapters_with_llm(
    client: Any,
    *,
    set_title: str,
    problems: list[PracticeProblem],
    existing_chapters: list[ProblemSetSection],
    timeout_seconds: float = 45.0,
) -> list[dict[str, str | None]] | None:
    """调用 LLM 基于题目知识点分布与代表性题干生成缺失的章节目录。"""
    sec_by_id = {s.id: s for s in existing_chapters}
    existing_payload = [
        {
            "title": s.title,
            "parent_title": sec_by_id[s.parent_id].title
            if s.parent_id and s.parent_id in sec_by_id
            else None,
        }
        for s in existing_chapters
    ]

    kp_counter: Counter[str] = Counter()
    for p in problems:
        for kp in _extract_problem_kps(p):
            kp_counter[kp] += 1
    top_kps = [{"name": k, "count": c} for k, c in kp_counter.most_common(80)]

    # 均匀抽样最多 80 道题，覆盖整批题目首尾与中间
    sample_limit = 80
    if len(problems) <= sample_limit:
        sampled = problems
    else:
        step = len(problems) / sample_limit
        sampled = [problems[int(i * step)] for i in range(sample_limit)]

    snippets = [
        {
            "type": p.question_type,
            "q": str(p.question or "").strip()[:140],
            "kp": _extract_problem_kps(p)[:5],
        }
        for p in sampled
    ]

    user_msg = json.dumps(
        {
            "problem_set_title": set_title,
            "existing_chapters": existing_payload,
            "target_problem_count": len(problems),
            "top_knowledge_points": top_kps,
            "sample_problems": snippets,
        },
        ensure_ascii=False,
    )

    try:
        raw, _ = await asyncio.wait_for(
            client.extract(_GENERATE_CHAPTERS_PROMPT, user_msg),
            timeout=timeout_seconds,
        )
        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
        if isinstance(parsed, dict):
            for key in ("chapters", "sections", "items", "nodes"):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
        if not isinstance(parsed, list):
            return None
    except Exception as exc:
        from libs.exceptions import LLMUnavailableError
        from services.llm.errors import is_fatal_llm_error

        if isinstance(exc, LLMUnavailableError):
            raise
        fatal, fatal_msg = is_fatal_llm_error(exc, client)
        if fatal:
            logger.warning("LLM chapter generation aborted on fatal error: %s", fatal_msg)
            raise LLMUnavailableError(fatal_msg) from exc
        logger.warning("LLM chapter generation failed (%s), falling back to rules", type(exc).__name__)
        return None

    out: list[dict[str, str | None]] = []
    for entry in parsed[:80]:
        if not isinstance(entry, dict):
            continue
        title = clean_chapter_title(str(entry.get("title") or ""))
        if not title or is_question_type_group_heading(title):
            continue
        raw_parent = entry.get("parent_title")
        parent_title = clean_chapter_title(str(raw_parent)) if raw_parent else None
        out.append({"title": title[:200], "parent_title": parent_title[:200] if parent_title else None})
    return out


async def _assign_problems_with_llm(
    client: Any,
    *,
    problems: list[PracticeProblem],
    chapters: list[ProblemSetSection],
    all_sections_by_id: dict[uuid.UUID, ProblemSetSection] | None = None,
    batch_size: int = 40,
    timeout_seconds: float = 45.0,
) -> dict[uuid.UUID, uuid.UUID | None]:
    """并发分批调用 LLM 将题目归属至最合适的叶子章节。"""
    sec_by_id = all_sections_by_id if all_sections_by_id is not None else {s.id: s for s in chapters}
    chapter_catalog = [
        {
            "chapter_index": idx,
            "title": s.title,
            "parent_title": sec_by_id[s.parent_id].title
            if s.parent_id and s.parent_id in sec_by_id
            else None,
        }
        for idx, s in enumerate(chapters)
    ]

    batches = [problems[i : i + batch_size] for i in range(0, len(problems), batch_size)]
    sem = asyncio.Semaphore(resolve_import_llm_concurrency())
    assigned: dict[uuid.UUID, uuid.UUID | None] = {}
    # 将跨批不变的章节目录移入 system_prompt 固定前缀以命中 Prompt Caching（100% 保持 LLM 裁决）
    effective_system_prompt = (
        f"{_ASSIGN_PROBLEMS_PROMPT}\n\n"
        f"Available chapters:\n{json.dumps(chapter_catalog, ensure_ascii=False)}"
    )

    async def _run_batch(batch: list[PracticeProblem]) -> list[tuple[uuid.UUID, uuid.UUID | None]]:
        payload = {
            "problems": [
                {
                    "i": idx,
                    "q": str(p.question or "").strip()[:220],
                    "kp": _extract_problem_kps(p)[:6],
                }
                for idx, p in enumerate(batch)
            ],
        }
        try:
            async with sem:
                raw, _ = await asyncio.wait_for(
                    client.extract(effective_system_prompt, json.dumps(payload, ensure_ascii=False)),
                    timeout=timeout_seconds,
                )
            parsed = parse_llm_json(raw) if isinstance(raw, str) else None
            rows = parsed.get("assignments") if isinstance(parsed, dict) else parsed
            if not isinstance(rows, list):
                return []
        except Exception as exc:
            from libs.exceptions import LLMUnavailableError
            from services.llm.errors import is_fatal_llm_error

            if isinstance(exc, LLMUnavailableError):
                raise
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                logger.warning("LLM problem-to-chapter batch aborted on fatal error: %s", fatal_msg)
                raise LLMUnavailableError(fatal_msg) from exc
            logger.warning("LLM problem-to-chapter batch failed (%s)", type(exc).__name__)
            return []

        batch_out: list[tuple[uuid.UUID, uuid.UUID | None]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            p_idx = row.get("i")
            ch_idx = row.get("chapter_index")
            if not (isinstance(p_idx, int) and not isinstance(p_idx, bool)):
                continue
            if not (0 <= p_idx < len(batch)):
                continue
            if ch_idx is None:
                batch_out.append((batch[p_idx].id, None))
            elif isinstance(ch_idx, int) and not isinstance(ch_idx, bool) and 0 <= ch_idx < len(chapters):
                batch_out.append((batch[p_idx].id, chapters[ch_idx].id))
        return batch_out

    tasks = [asyncio.create_task(_run_batch(b)) for b in batches]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    for batch_pairs in results:
        for pid, sec_id in batch_pairs:
            assigned[pid] = sec_id
    return assigned


async def reconcile_problem_set_chapters(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    allow_create_sections: bool = True,
    mode: Literal["unassigned_only", "all"] = "unassigned_only",
    problem_ids: list[uuid.UUID] | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """根据题目集内题目自动生成/补充章节目录，并批量将题目归属到章节。"""
    ps = await get_problem_set_for_edit_or_404(db, problem_set_id, user)

    existing_chapters = list(
        (
            await db.execute(
                select(ProblemSetSection)
                .where(
                    ProblemSetSection.problem_set_id == ps.id,
                    ProblemSetSection.section_type == "chapter",
                )
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    stmt = (
        select(PracticeProblem)
        .where(
            PracticeProblem.problem_set_id == ps.id,
            PracticeProblem.is_archived.is_(False),
            PracticeProblem.is_diagnostic.is_(False),
        )
        .order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
    )
    if problem_ids:
        stmt = stmt.where(PracticeProblem.id.in_(problem_ids))
    elif mode == "unassigned_only":
        stmt = stmt.where(PracticeProblem.section_id.is_(None))

    target_problems = list((await db.execute(stmt)).scalars().all())
    if not target_problems:
        return {
            "sections_created": 0,
            "problems_assigned": 0,
            "problems_unchanged": 0,
            "problems_still_unassigned": 0,
            "used_llm": False,
            "created_sections": [],
        }

    client = _get_optional_llm_client("fast") if use_llm else None
    used_llm = False

    # ── 阶段 1：根据题目生成/补充章节目录 ──
    created_sections_objs: list[ProblemSetSection] = []
    if allow_create_sections:
        proposals: list[dict[str, str | None]] | None = None
        if client is not None:
            proposals = await _propose_chapters_with_llm(
                client,
                set_title=ps.title,
                problems=target_problems,
                existing_chapters=existing_chapters,
            )
            if proposals is not None:
                used_llm = True
        if proposals is None:
            proposals = _propose_chapters_by_rules(
                set_title=ps.title,
                problems=target_problems,
                existing_chapters=existing_chapters,
            )

        if proposals:
            max_order = (
                await db.execute(
                    select(func.max(ProblemSetSection.order_index)).where(
                        ProblemSetSection.problem_set_id == ps.id
                    )
                )
            ).scalar()
            next_order = int(max_order) + 1 if max_order is not None else 0

            by_norm: dict[str, ProblemSetSection] = {}
            by_parent_norm: dict[tuple[uuid.UUID | None, str], ProblemSetSection] = {}
            for sec in existing_chapters:
                nk = normalize_chapter_key(sec.title)
                if nk:
                    by_norm.setdefault(nk, sec)
                    by_parent_norm.setdefault((sec.parent_id, nk), sec)

            for prop in proposals:
                title = str(prop.get("title") or "").strip()[:200]
                nk = normalize_chapter_key(title)
                if not title or not nk:
                    continue
                parent_title = str(prop.get("parent_title") or "").strip()
                parent_sec = by_norm.get(normalize_chapter_key(parent_title)) if parent_title else None
                parent_id = parent_sec.id if parent_sec is not None else None
                # 最多 2 级：如果命中的 parent 本身已有 parent，则平挂为顶层
                if parent_sec is not None and parent_sec.parent_id is not None:
                    parent_id = None

                if (parent_id, nk) in by_parent_norm or (parent_id is None and nk in by_norm):
                    continue

                new_sec = ProblemSetSection(
                    id=uuid.uuid4(),
                    problem_set_id=ps.id,
                    parent_id=parent_id,
                    section_type="chapter",
                    title=title,
                    description=None,
                    order_index=next_order,
                    paper_config=None,
                )
                db.add(new_sec)
                existing_chapters.append(new_sec)
                created_sections_objs.append(new_sec)
                by_norm.setdefault(nk, new_sec)
                by_parent_norm[(parent_id, nk)] = new_sec
                next_order += 1

            if created_sections_objs:
                await db.flush()

    # 在提交释放写锁前先快照纯 dict 列表，防止任何 expire_on_commit=True 调用方后续触发 ORM 懒加载
    created_sections_snapshot = [
        {
            "id": str(s.id),
            "title": s.title,
            "parent_id": str(s.parent_id) if s.parent_id else None,
        }
        for s in created_sections_objs
    ]
    if created_sections_objs:
        # 释放 SQLite 写锁再并发执行耗时数十秒的阶段 2 LLM 归章（依赖 session expire_on_commit=False）
        await db.commit()

    if not existing_chapters:
        return {
            "sections_created": 0,
            "problems_assigned": 0,
            "problems_unchanged": 0,
            "problems_still_unassigned": len(target_problems),
            "used_llm": used_llm,
            "created_sections": [],
        }

    # ── 阶段 2：批量归章（强制仅向叶子章节归章，杜绝有子章的父章直挂题目）──
    parent_ids_with_children = {s.parent_id for s in existing_chapters if s.parent_id is not None}
    leaf_chapters = [s for s in existing_chapters if s.id not in parent_ids_with_children]
    assignable_chapters = leaf_chapters if leaf_chapters else existing_chapters
    all_sections_by_id = {s.id: s for s in existing_chapters}

    llm_assignments: dict[uuid.UUID, uuid.UUID | None] = {}
    if client is not None:
        llm_assignments = await _assign_problems_with_llm(
            client,
            problems=target_problems,
            chapters=assignable_chapters,
            all_sections_by_id=all_sections_by_id,
        )
        if llm_assignments:
            used_llm = True

    problems_assigned = 0
    problems_unchanged = 0
    problems_still_unassigned = 0

    for prob in target_problems:
        chosen_sec_id: uuid.UUID | None = None
        if prob.id in llm_assignments:
            chosen_sec_id = llm_assignments[prob.id]
        if chosen_sec_id is None:
            chosen_sec_id = _match_problem_by_rules(prob, assignable_chapters)

        if chosen_sec_id is None:
            if prob.section_id is None:
                problems_still_unassigned += 1
            else:
                problems_unchanged += 1
            continue

        if prob.section_id == chosen_sec_id:
            problems_unchanged += 1
        else:
            prob.section_id = chosen_sec_id
            problems_assigned += 1

    await db.flush()

    # ── 阶段 3：全量归章模式下自动剪枝本次新建的 0 题空叶子章节（避免产生如「UDP协议 (0)」的空章；局部 problem_ids 模式保留）──
    if created_sections_objs and not problem_ids:
        created_leaf_ids = {
            s.id for s in created_sections_objs if s.id not in parent_ids_with_children
        }
        if created_leaf_ids:
            non_empty_ids = set(
                (
                    await db.execute(
                        select(PracticeProblem.section_id)
                        .where(
                            PracticeProblem.problem_set_id == ps.id,
                            PracticeProblem.is_archived.is_(False),
                            PracticeProblem.section_id.in_(created_leaf_ids),
                        )
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            empty_leaf_ids = created_leaf_ids - non_empty_ids
            if empty_leaf_ids:
                for sec_obj in list(created_sections_objs):
                    if sec_obj.id in empty_leaf_ids:
                        await db.delete(sec_obj)
                empty_id_strs = {str(sid) for sid in empty_leaf_ids}
                created_sections_snapshot = [
                    row for row in created_sections_snapshot if row["id"] not in empty_id_strs
                ]
                await db.flush()

    return {
        "sections_created": len(created_sections_snapshot),
        "problems_assigned": problems_assigned,
        "problems_unchanged": problems_unchanged,
        "problems_still_unassigned": problems_still_unassigned,
        "used_llm": used_llm,
        "created_sections": created_sections_snapshot,
    }
