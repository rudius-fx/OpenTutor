"""v0.26.0 P5 编程题题码协议与本地执行证据并置判分服务。

核心约束：
- 服务端永远不执行用户代码；
- 题码存在 ``PracticeProblem.problem_metadata["problem_code"]``（零 SQLite schema 变更）；
- 所有 JSON 查询均采用 SQLite 安全的 SQL 预筛 + Python 侧精确比对，禁止 PG 专属 JSONB 语法。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import Any
import uuid

from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, ValidationError
from models.course import Course
from models.practice import PracticeProblem
from services.practice.question_types import GradeOutcome, normalize_question_type

# 32 字符无歧义 Crockford 风格字符集（去除了 0/O/1/I）
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_CODE_PREFIX = "CD-"
_CODE_LENGTH = 6
_CODE_PATTERN = re.compile(r"^[A-Z0-9_-]{3,32}$")

_FENCED_LANG_RE = re.compile(r"```([A-Za-z0-9_+#-]+)")
_LANG_ALIASES: dict[str, str] = {
    "py": "python",
    "python": "python",
    "python3": "python",
    "c": "c",
    "cpp": "cpp",
    "c++": "cpp",
    "cc": "cpp",
    "cxx": "cpp",
    "java": "java",
    "js": "javascript",
    "javascript": "javascript",
    "ts": "typescript",
    "typescript": "typescript",
    "go": "go",
    "golang": "go",
    "rs": "rust",
    "rust": "rust",
    "sql": "sql",
}


def normalize_problem_code(raw_code: str) -> str:
    cleaned = (raw_code or "").strip().upper()
    if not _CODE_PATTERN.match(cleaned):
        raise ValidationError("Invalid problem code format.")
    return cleaned


def compute_problem_content_hash(problem: PracticeProblem) -> str:
    """计算题面与用例的内容摘要前 12 位，用于检测本地拉题后的版本漂移。"""
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    payload = {
        "question_type": normalize_question_type(problem.question_type),
        "question": (problem.question or "").strip(),
        "options": problem.options if isinstance(problem.options, dict) else None,
        "test_cases": meta.get("test_cases"),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def infer_coding_language(problem: PracticeProblem) -> str:
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    explicit = str(meta.get("language") or "").strip().lower()
    if explicit in _LANG_ALIASES:
        return _LANG_ALIASES[explicit]
    if explicit:
        return explicit[:30]

    q_text = problem.question or ""
    fenced = _FENCED_LANG_RE.search(q_text)
    if fenced:
        lang = fenced.group(1).strip().lower()
        if lang in _LANG_ALIASES:
            return _LANG_ALIASES[lang]

    low = q_text.lower()
    if "#include" in low or "printf(" in low or "scanf(" in low:
        return "cpp" if ("std::" in low or "iostream" in low or "cout" in low) else "c"
    if "public static void main" in low or "system.out.print" in low:
        return "java"
    if "select " in low and " from " in low:
        return "sql"
    return "python"


def _generate_candidate_code() -> str:
    suffix = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
    return f"{_CODE_PREFIX}{suffix}"


async def _code_exists_globally(
    db: AsyncSession,
    *,
    code: str,
) -> bool:
    stmt = (
        select(PracticeProblem.problem_metadata)
        .where(
            PracticeProblem.is_archived.is_(False),
            PracticeProblem.problem_metadata.isnot(None),
            cast(PracticeProblem.problem_metadata, Text).contains(code),
        )
    )
    rows = (await db.execute(stmt)).scalars().all()
    for meta in rows:
        if isinstance(meta, dict) and str(meta.get("problem_code") or "").upper() == code:
            return True
    return False


async def ensure_problem_code(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem: PracticeProblem,
    allow_create: bool = True,
) -> tuple[str, bool]:
    """为编程题惰性分配全局唯一不可枚举短码，返回 ``(code, created)``。"""
    from libs.exceptions import PermissionDeniedError

    _ = user_id
    if normalize_question_type(problem.question_type) != "coding":
        raise ValidationError("Problem codes are only supported for coding questions.")

    meta = dict(problem.problem_metadata) if isinstance(problem.problem_metadata, dict) else {}
    existing = str(meta.get("problem_code") or "").strip().upper()
    if existing and _CODE_PATTERN.match(existing):
        return existing, False

    if not allow_create:
        raise PermissionDeniedError("Only the course owner can allocate a new problem code.")

    for _ in range(10):
        candidate = _generate_candidate_code()
        if not await _code_exists_globally(db, code=candidate):
            problem.problem_metadata = {**meta, "problem_code": candidate}
            return candidate, True

    raise ValidationError("Failed to allocate a unique problem code. Please retry.")


async def resolve_problem_by_code(
    db: AsyncSession,
    *,
    user_id: uuid.UUID | None = None,
    user: Any | None = None,
    raw_code: str,
) -> tuple[PracticeProblem, str]:
    """按题码解析当前用户有读权限的未归档题目（兼容独立题目集与课程），返回 ``(problem, scope_name)``。"""
    from models.problem_set import ProblemSet
    from services.course_access import can_read_course
    from services.problem_sets.access import can_read_problem_set

    normalized = normalize_problem_code(raw_code)
    stmt = (
        select(PracticeProblem, Course, ProblemSet)
        .outerjoin(Course, PracticeProblem.course_id == Course.id)
        .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
        .where(
            PracticeProblem.is_archived.is_(False),
            PracticeProblem.problem_metadata.isnot(None),
            cast(PracticeProblem.problem_metadata, Text).contains(normalized),
        )
    )
    rows = (await db.execute(stmt)).all()
    for problem, course, ps in rows:
        meta = problem.problem_metadata
        if not (isinstance(meta, dict) and str(meta.get("problem_code") or "").upper() == normalized):
            continue
        scope_name = (course.name if course is not None else None) or (ps.title if ps is not None else "Problem Set")
        if user is not None:
            if ps is not None:
                if can_read_problem_set(ps, user):
                    return problem, scope_name
            elif course is not None and can_read_course(course, user):
                return problem, scope_name
        elif user_id is not None:
            if ps is not None:
                if not ps.is_archived and ps.owner_id == user_id:
                    return problem, scope_name
            elif course is not None and course.user_id == user_id:
                return problem, scope_name
    raise NotFoundError(resource="problem_code", resource_id=normalized)


def grade_with_execution_evidence(evidence: Any) -> GradeOutcome:
    """并置判分：采信本地真实执行证据，判分阶段零 LLM 消耗。"""
    passed = int(evidence.passed)
    total = int(evidence.total)
    if total <= 0 or passed < 0 or passed > total:
        raise ValidationError("Invalid execution_evidence: require 0 <= passed <= total and total >= 1.")

    score = round(passed / total, 4)
    is_correct = passed == total
    runtime = (getattr(evidence, "runtime", None) or "").strip()
    command = (getattr(evidence, "command", None) or "").strip()
    stdout = (getattr(evidence, "stdout", None) or "").strip()
    stderr = (getattr(evidence, "stderr", None) or "").strip()

    points: list[dict[str, Any]] = [
        {
            "id": "local_tests",
            "label": f"本地测试用例通过 ({passed}/{total})",
            "hit": is_correct,
            "note": command[:120] if command else (runtime[:80] if runtime else "local execution"),
        }
    ]
    if stderr and not is_correct:
        points.append(
            {
                "id": "local_stderr",
                "label": "错误输出摘要",
                "hit": False,
                "note": stderr[:200],
            }
        )

    feedback_parts = [f"本地执行结果：{passed}/{total} 通过（得分 {round(score * 100)}%）。"]
    if runtime:
        feedback_parts.append(f"环境：{runtime}。")
    if stderr and not is_correct:
        feedback_parts.append(f"错误输出：{stderr[:300]}")
    elif stdout:
        feedback_parts.append(f"输出摘要：{stdout[:300]}")

    return GradeOutcome(
        is_correct=is_correct,
        warnings=[],
        feedback=" ".join(feedback_parts),
        result_score=score,
        quality_score=score,
        judge_points=points,
        judge_mode="local_execution",
    )
