"""P2 结构化逐条打勾判分器（temperature=0 + 固定 JSON Schema + 服务端确定性得分收敛）。

设计原则：
1. 强制 temperature=0.0（通过 inspect.signature 兼容不接受 temperature 的单测 fake client）；
2. 要求模型先从参考答案提炼 2–5 条原子采分点，逐条核对学生作答并打勾（hit: true/false）；
3. 服务端按采分点命中率确定性重算 result_score = round(hits / total, 4) 与 is_correct = result_score >= 0.8，
   根治「同一答案两次判分漂移」；
4. 平滑兼容旧格式 JSON（仅含 is_correct + feedback、不含 points），确保既有语义判分单测 100% 兼容。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

from libs.exceptions import LLMUnavailableError
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)

STRUCTURED_PASS_THRESHOLD = 0.8
DEFAULT_STRUCTURED_GRADING_TIMEOUT_SECONDS = 12.0

_STRUCTURED_GRADING_PROMPT = """You are a strict yet fair teacher grading a student's response using rubric checkpoints.

Rules:
1. Break the reference into 2-5 concise, atomic scoring points.
   - If a "Reference solution" is provided (a full worked solution), the student is expected to show their work: the points MUST include (a) the formula / theorem / relationship used, (b) the key intermediate step(s) (substitution, intermediate results), and (c) the final value with unit when applicable. Build the rubric from that Reference solution, not from the final answer alone.
   - Otherwise (short answers): key concepts / distinctions.
2. Check each point against the student's answer and mark "hit": true or false with a brief note (under 15 words).
3. Accept semantically equivalent wording, standard synonyms, equivalent mathematical forms, or ANY valid alternative listed inside parentheses/slashes in the reference answer (e.g. "假（或 0）" accepts "0" or "假"; "'\\0'" accepts "\\0" or "'\\0'").
4. REJECT wrong values, opposite logic, missing essential points, or distinct technical symbols (e.g. for C null terminator "'\\0'", do NOT accept digit "'0'").
5. COMPLETENESS (when a Reference solution is provided): a response that only gives the final answer — even the correct one — without the formula/method and intermediate steps is INCOMPLETE. Mark the missing formula/step points "hit": false; the final answer must not compensate for missing working. Every point is mandatory.
6. Respond with ONLY a valid JSON object matching this exact schema:
{
  "points": [{"id": "p1", "label": "checkpoint", "hit": true, "note": "brief reason"}],
  "result_score": 1.0,
  "quality_score": 0.9,
  "feedback": "brief summary under 25 words"
}
7. Match the language of the question for labels, notes, and feedback."""


async def _call_chat_deterministic(
    client: Any,
    system_prompt: str,
    user_message: str,
) -> tuple[str, dict]:
    """若 client.chat 支持 temperature 关键字参数则显式传入 temperature=0.0。"""
    chat_fn = client.chat
    supports_temp = False
    try:
        sig = inspect.signature(chat_fn)
        params = sig.parameters
        if "temperature" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            supports_temp = True
    except (TypeError, ValueError):
        supports_temp = False

    if supports_temp:
        return await chat_fn(system_prompt, user_message, temperature=0.0)
    return await chat_fn(system_prompt, user_message)


def _clamp_score(value: Any, fallback: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return round(fallback, 4)
    if num != num:  # NaN
        return round(fallback, 4)
    return round(max(0.0, min(1.0, num)), 4)


def _normalize_points(raw_points: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_points, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_points, start=1):
        if not isinstance(item, dict):
            continue
        hit_val = item.get("hit")
        if not isinstance(hit_val, bool):
            continue
        label = str(item.get("label") or item.get("criterion") or item.get("id") or f"Point {idx}").strip()
        pid = str(item.get("id") or f"p{idx}").strip() or f"p{idx}"
        note = str(item.get("note") or item.get("reason") or "").strip()
        cleaned.append(
            {
                "id": pid,
                "label": label,
                "hit": hit_val,
                "note": note,
            }
        )
    return cleaned


async def grade_structured_answer(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
    question_type: str = "short_answer",
    reference_explanation: str | None = None,
    timeout_seconds: float = DEFAULT_STRUCTURED_GRADING_TIMEOUT_SECONDS,
    client: Any = None,
) -> dict[str, Any]:
    """执行 temperature=0 结构化逐条打勾判分，并确定性收敛得分与及格判定。"""
    if not (user_answer or "").strip():
        return {
            "is_correct": False,
            "result_score": 0.0,
            "quality_score": 0.0,
            "judge_points": None,
            "judge_mode": "deterministic",
            "feedback": "Empty answer.",
        }

    active_client = client
    if active_client is None:
        try:
            active_client = get_llm_client()
        except Exception as exc:
            raise LLMUnavailableError("Structured grading requires a configured LLM provider.") from exc

    if getattr(active_client, "provider_name", None) == "mock":
        raise LLMUnavailableError("Structured grading requires a real LLM provider.")

    reference_solution = (reference_explanation or "").strip()
    user_msg = (
        f"Question type: {question_type}\n"
        f"Question: {question}\n\n"
        f"Reference answer: {reference_answer}\n\n"
    )
    if reference_solution:
        user_msg += f"Reference solution (full worked solution; rubric source):\n{reference_solution}\n\n"
    user_msg += f"Student's answer: {user_answer}"

    try:
        raw, _ = await asyncio.wait_for(
            _call_chat_deterministic(active_client, _STRUCTURED_GRADING_PROMPT, user_msg),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise LLMUnavailableError("Structured grading timed out.") from exc
    except LLMUnavailableError:
        raise
    except Exception as exc:
        logger.warning("Structured grader LLM call failed (%s)", type(exc).__name__)
        raise LLMUnavailableError("Structured grading is temporarily unavailable.") from exc

    from libs.text_utils import parse_llm_json

    parsed = parse_llm_json(raw) if isinstance(raw, str) else None
    if not isinstance(parsed, dict):
        raise LLMUnavailableError("Structured grader returned an invalid verdict.")

    points = _normalize_points(parsed.get("points"))
    feedback = str(parsed.get("feedback") or parsed.get("reason") or "").strip()

    if points:
        hit_count = sum(1 for p in points if p["hit"])
        result_score = round(hit_count / len(points), 4)
        quality_score = _clamp_score(parsed.get("quality_score"), result_score)
        if reference_solution:
            # 解答题看中完整性：有解析（公式/步骤）时，每个采分点都必须命中——
            # 只报最终答案（哪怕数值对）也算不完整，由缺的采分点体现。
            is_correct = hit_count == len(points)
        else:
            is_correct = result_score >= STRUCTURED_PASS_THRESHOLD
        return {
            "is_correct": is_correct,
            "result_score": result_score,
            "quality_score": quality_score,
            "judge_points": points,
            "judge_mode": "rubric_llm",
            "feedback": feedback,
        }

    # 平滑兼容旧格式 JSON（仅返回 {"is_correct": bool, "feedback": "..."}）
    if isinstance(parsed.get("is_correct"), bool):
        is_correct = parsed["is_correct"]
        result_score = _clamp_score(parsed.get("result_score"), 1.0 if is_correct else 0.0)
        quality_score = _clamp_score(parsed.get("quality_score"), result_score)
        return {
            "is_correct": is_correct,
            "result_score": result_score,
            "quality_score": quality_score,
            "judge_points": None,
            "judge_mode": "semantic_llm",
            "feedback": feedback,
        }

    raise LLMUnavailableError("Structured grader returned neither valid points nor boolean verdict.")
