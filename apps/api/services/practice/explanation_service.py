"""单题持久化解析服务（Cache-Once Explanation）。

规则：
1. 若题目已有非空 ``explanation`` 且 ``force=False``，直接命中缓存返回，不调 LLM、不强检 LLM 可用性。
2. 需要生成时，先拒绝 ``MockLLMClient`` 与未就绪 LLM，防止占位废话污染持久化缓存。
3. LLM 调用在无 SQLite 写锁状态下以短超时完成，仅在拿到有效解析后执行短事务落库。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import LLMUnavailableError
from models.content import CourseContentTree
from models.practice import PracticeProblem
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)

DEFAULT_EXPLANATION_TIMEOUT_SECONDS = 12.0
_MAX_CONTEXT_CHARS = 1600
_MAX_EXPLANATION_CHARS = 4000

_EXPLANATION_SYSTEM_PROMPT = """You are a clear, concise tutor writing a reusable solution explanation for a practice problem.

Rules:
- Explain WHY the correct answer is right (and briefly address key pitfalls or steps).
- Match the language of the question (Chinese if the question is in Chinese, English if in English).
- Keep the explanation focused and self-contained (80-280 words/characters for objective questions; structured step-by-step points for calculation/free-response questions).
- Output ONLY the plain explanation text (Markdown math/lists allowed), with no JSON wrapper or meta commentary."""


@dataclass(frozen=True)
class ExplanationOutcome:
    explanation: str
    cached: bool
    source: str  # "provided" | "ai_cached"


def _detect_existing_source(problem: PracticeProblem) -> str:
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    existing = meta.get("explanation_source")
    if existing in {"provided", "ai_cached"}:
        return existing
    return "provided"


def _format_problem_prompt(problem: PracticeProblem, note_excerpt: str | None) -> str:
    parts = [
        f"Question type: {problem.question_type}",
        f"Question:\n{problem.question}",
    ]
    if isinstance(problem.options, dict) and problem.options:
        options_text = "\n".join(f"{key}. {val}" for key, val in sorted(problem.options.items()))
        parts.append(f"Options:\n{options_text}")
    if (problem.correct_answer or "").strip():
        parts.append(f"Reference answer:\n{problem.correct_answer}")
    if problem.knowledge_points:
        kps = [str(kp) for kp in problem.knowledge_points if kp]
        if kps:
            parts.append(f"Knowledge points: {', '.join(kps)}")
    if note_excerpt:
        parts.append(f"Related course notes excerpt:\n{note_excerpt}")
    return "\n\n".join(parts)


async def _load_note_excerpt(
    db: AsyncSession,
    content_node_id: uuid.UUID | None,
) -> str | None:
    if content_node_id is None:
        return None
    result = await db.execute(
        select(CourseContentTree.title, CourseContentTree.content).where(
            CourseContentTree.id == content_node_id
        )
    )
    row = result.one_or_none()
    if row is None:
        return None
    title, content = row
    cleaned = (content or "").strip()
    if not cleaned:
        return None
    snippet = cleaned[:_MAX_CONTEXT_CHARS]
    return f"Section: {title}\n{snippet}" if title else snippet


def _clean_generated_explanation(raw: str | None) -> str:
    text = (raw or "").strip()
    # 剥离模型偶尔包裹的 ```markdown ... ``` 代码块
    fenced = re.fullmatch(r"```(?:markdown|md|text)?\s*\n(.*?)\n```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if len(text) > _MAX_EXPLANATION_CHARS:
        text = text[:_MAX_EXPLANATION_CHARS].rstrip()
    return text


async def generate_explanation_text(
    db: AsyncSession,
    problem: PracticeProblem,
    *,
    timeout_seconds: float = DEFAULT_EXPLANATION_TIMEOUT_SECONDS,
) -> str:
    """只读加载上下文并在无写锁状态下调用真实 LLM 生成解析文本（不落库）。"""
    try:
        client = get_llm_client()
    except Exception as exc:
        raise LLMUnavailableError(
            "Explanation generation requires a configured LLM provider."
        ) from exc
    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError(
            "Explanation generation requires a real LLM provider. Configure an LLM provider first."
        )

    note_excerpt = await _load_note_excerpt(db, problem.content_node_id)
    user_msg = _format_problem_prompt(problem, note_excerpt)

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(_EXPLANATION_SYSTEM_PROMPT, user_msg),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Explanation generation timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        logger.warning("Explanation LLM call failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Explanation generation is temporarily unavailable.") from exc

    cleaned = _clean_generated_explanation(raw if isinstance(raw, str) else None)
    if len(cleaned) < 4:
        raise LLMUnavailableError("LLM returned an empty explanation.")
    return cleaned


def apply_cached_explanation(problem: PracticeProblem, explanation: str) -> None:
    """将 AI 生成的解析写回 ORM 对象（构造新 dict 触发 SQLAlchemy JSON 脏检查）。"""
    problem.explanation = explanation
    meta = dict(problem.problem_metadata or {})
    meta["explanation_source"] = "ai_cached"
    problem.problem_metadata = meta


async def ensure_problem_explanation(
    db: AsyncSession,
    problem: PracticeProblem,
    *,
    force: bool = False,
    timeout_seconds: float = DEFAULT_EXPLANATION_TIMEOUT_SECONDS,
) -> ExplanationOutcome:
    """获取或按需生成并写入单题持久化解析（不提交事务，由调用方统一 commit）。"""
    existing = (problem.explanation or "").strip()
    if existing and not force:
        return ExplanationOutcome(
            explanation=existing,
            cached=True,
            source=_detect_existing_source(problem),
        )

    generated = await generate_explanation_text(
        db,
        problem,
        timeout_seconds=timeout_seconds,
    )
    apply_cached_explanation(problem, generated)
    return ExplanationOutcome(
        explanation=generated,
        cached=False,
        source="ai_cached",
    )
