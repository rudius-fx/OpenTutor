"""填空题与简答题语义等价判分器（精确快速路径之后的 LLM 语义判别层）。

设计原则：
1. 仅在精确字面/数值匹配未命中且非纯数值题时触发，避免浪费 token 与延迟；
2. 接受同义表述、合理简写及参考答案括号内的任一等价项（如 ``假（或 0）`` 接受 ``0`` 或 ``假``），
   但严格拒绝概念混淆、符号错误（如 ``'\\0'`` vs 字符 ``'0'``）、数值偏差或答非所问；
3. 严格拦截 ``MockLLMClient`` 与未配置 LLM（抛出 ``LLMUnavailableError``），
   由调用方优雅回退为精确比对结果并记录 warning，不阻断离线作答主流程。
"""

from __future__ import annotations

import asyncio
import logging

from libs.exceptions import LLMUnavailableError
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)

DEFAULT_TEXT_GRADING_TIMEOUT_SECONDS = 10.0

_SEMANTIC_TEXT_GRADING_PROMPT = """You are a strict yet fair teacher grading a student's fill-in-the-blank or short-answer response.

Rules:
1. Accept semantically equivalent wording, standard synonyms, reasonable abbreviations, or ANY valid alternative listed inside parentheses/slashes in the reference answer (for example, if reference is "假（或 0）", accept "0" or "假"; if reference is "静态存储区（或全局数据区）", accept "静态存储区" or "全局数据区"; if reference is "'\\0'", accept "\\0" or "'\\0'").
2. REJECT wrong values, opposite logic, missing essential points, or distinct technical symbols (for example, for C string null terminator "'\\0'", do NOT accept the digit character "'0'").
3. Respond with ONLY a valid JSON object: {"is_correct": true/false, "feedback": "brief reason under 25 words"}.
4. Match the language of the question for feedback."""


async def grade_text_answer_semantic(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
    question_type: str = "short_answer",
    timeout_seconds: float = DEFAULT_TEXT_GRADING_TIMEOUT_SECONDS,
) -> dict:
    """用真实 LLM 判断填空/简答作答是否与参考答案语义等价。"""
    if not (user_answer or "").strip():
        return {"is_correct": False, "feedback": "Empty answer."}

    try:
        client = get_llm_client()
    except Exception as exc:
        raise LLMUnavailableError("Semantic text grading requires a configured LLM provider.") from exc

    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError("Semantic text grading requires a real LLM provider.")

    user_msg = (
        f"Question type: {question_type}\n"
        f"Question: {question}\n\n"
        f"Reference answer: {reference_answer}\n\n"
        f"Student's answer: {user_answer}"
    )

    try:
        raw, _ = await asyncio.wait_for(
            client.chat(_SEMANTIC_TEXT_GRADING_PROMPT, user_msg),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Semantic text grading timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        logger.warning("Semantic text grader LLM call failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Semantic text grading is temporarily unavailable.") from exc

    from libs.text_utils import parse_llm_json

    parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("is_correct"), bool):
        raise LLMUnavailableError("Semantic text grader returned an invalid verdict.")

    return {
        "is_correct": parsed["is_correct"],
        "feedback": str(parsed.get("feedback", "")).strip(),
    }
