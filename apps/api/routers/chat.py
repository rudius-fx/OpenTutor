"""Chat endpoint with SSE streaming — multi-agent orchestrator architecture.

Upgraded from monolithic single-handler to Orchestrator + Specialist Agent pattern.
Borrows from: MetaGPT Team, HelloAgents ProgrammingTutor, OpenClaw multi-agent config.

The orchestrator handles:
1. Intent classification (rule pre-match + LLM fallback)
2. Parallel context loading (preferences, memories, RAG)
3. Routing to specialist agent (TeachingAgent, ExerciseAgent, etc.)
4. SSE streaming with [ACTION:...] marker parsing
5. Async post-processing (signal extraction, memory encoding)
"""

import json
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from database import get_db, async_session
from sqlalchemy.exc import SQLAlchemyError

from libs.exceptions import AppError, NotFoundError
from middleware.sse_limiter import StreamSlot, StreamLimitExceeded
from models.chat_message import ChatMessageLog
from models.chat_session import ChatSession
from models.user import User
from schemas.chat import ChatRequest
from services.agent.orchestrator import orchestrate_stream
from services.auth.dependency import get_current_user
from services.course_access import get_course_for_read_or_404
from services.llm.readiness import ensure_llm_ready
from config import settings
from utils.serializers import serialize_model

from .chat_helpers import (
    resolve_chat_session as _resolve_chat_session,
    persist_chat_turn as _persist_chat_turn,
    serialize_session as _serialize_session,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/courses/{course_id}/sessions", summary="List chat sessions", description="Return paginated chat sessions for a course, ordered by most recent activity.")
async def list_chat_sessions(
    course_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    count_subquery = (
        select(
            ChatMessageLog.session_id,
            func.count(ChatMessageLog.id).label("message_count"),
        )
        .group_by(ChatMessageLog.session_id)
        .subquery()
    )
    result = await db.execute(
        select(ChatSession, func.coalesce(count_subquery.c.message_count, 0))
        .outerjoin(count_subquery, ChatSession.id == count_subquery.c.session_id)
        .where(
            ChatSession.user_id == user.id,
            ChatSession.course_id == course_id,
        )
        .order_by(ChatSession.updated_at.desc(), ChatSession.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return [_serialize_session(session, message_count) for session, message_count in result.all()]


@router.get("/sessions/{session_id}/messages", summary="Get session messages", description="Return paginated messages for a chat session with session metadata.")
async def get_chat_session_messages(
    session_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    session_result = await db.execute(
        select(ChatSession).where(
            ChatSession.id == session_id,
            ChatSession.user_id == user.id,
        )
    )
    session = session_result.scalar_one_or_none()
    if not session:
        raise NotFoundError("Chat session", session_id)

    count_result = await db.execute(
        select(func.count(ChatMessageLog.id)).where(ChatMessageLog.session_id == session_id)
    )
    total_count = count_result.scalar() or 0

    result = await db.execute(
        select(ChatMessageLog)
        .where(ChatMessageLog.session_id == session_id)
        .order_by(ChatMessageLog.created_at.asc())
        .limit(limit)
        .offset(offset)
    )
    messages = result.scalars().all()
    return {
        "session": _serialize_session(session, total_count),
        "messages": [
            serialize_model(message, ["id", "role", "content", "metadata_json", "created_at"])
            for message in messages
        ],
    }


@router.post("/", summary="Send chat message", description="Stream a tutoring response via SSE using the multi-agent orchestrator.")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Stream chat response using multi-agent orchestrator via SSE."""
    from middleware.security import detect_prompt_injection, sanitize_user_input

    body.message = sanitize_user_input(body.message)
    client_ip = request.client.host if request.client else "unknown"
    if detect_prompt_injection(body.message, client_ip=client_ip):
        logger.warning("Prompt injection detected from user %s: %.100s", user.id, body.message)

        async def injection_error():
            yield {
                "event": "error",
                "data": json.dumps({"error": "Your message was flagged by our safety filter. Please rephrase your request."}),
            }

        return EventSourceResponse(injection_error())

    # v3.2: User interrupt/steering — give the agent context that the user
    # interrupted a previous response to redirect the conversation.
    if body.interrupt:
        body.message = f"[User interrupted the previous response to say:] {body.message}"

    course = await get_course_for_read_or_404(db, body.course_id, user=user)
    await ensure_llm_ready("Chat tutoring")
    session_factory = getattr(request.app.state, "test_session_factory", None) or async_session

    resolved_scene = body.scene or course.active_scene
    session = await _resolve_chat_session(
        db=db,
        user_id=user.id,
        course_id=body.course_id,
        scene_id=resolved_scene,
        message=body.message,
        session_id=body.session_id,
    )
    await db.commit()

    _SSE_TIMEOUT_SECONDS = settings.sse_timeout_seconds

    from services.llm.context import bind_llm_context, get_llm_context, with_context_overrides

    chat_llm_ctx = with_context_overrides(
        get_llm_context(),
        course_id=body.course_id,
        call_source="chat",
    )

    async def event_generator():
        import asyncio

        with bind_llm_context(chat_llm_ctx):
            # The client must learn the session id before the first token. Aborting
            # the first reply otherwise starts a second session on the next send.
            yield {
                "event": "session",
                "data": json.dumps({"session_id": str(session.id)}),
            }

            try:
                async with StreamSlot(user.id):
                    assistant_chunks: list[str] = []
                    assistant_content = ""
                    assistant_metadata: dict | None = None
                    try:
                        async with asyncio.timeout(_SSE_TIMEOUT_SECONDS):
                            async for event in orchestrate_stream(
                                user_id=user.id,
                                course_id=body.course_id,
                                message=body.message,
                                db=db,
                                db_factory=session_factory,
                                conversation_id=body.conversation_id,
                                session_id=session.id,
                                history=[m.model_dump() for m in body.history],
                                active_tab=body.active_tab or "",
                                tab_context=body.tab_context,
                                scene=resolved_scene,
                                images=[img.model_dump() for img in body.images] if body.images else None,
                                learning_mode=body.learning_mode,
                                block_types=body.block_types or None,
                                dismissed_block_types=body.dismissed_block_types or None,
                            ):
                                # Stop streaming if client disconnected (saves LLM cost)
                                if await request.is_disconnected():
                                    logger.info("Client disconnected during SSE stream for session %s", session.id)
                                    break
                                if event.get("event") == "message":
                                    try:
                                        payload = json.loads(event["data"])
                                    except (KeyError, json.JSONDecodeError, TypeError):
                                        payload = {}
                                    if payload.get("content"):
                                        assistant_chunks.append(payload["content"])
                                elif event.get("event") == "done":
                                    try:
                                        payload = json.loads(event["data"])
                                    except (KeyError, json.JSONDecodeError, TypeError):
                                        payload = {}
                                    assistant_metadata = {
                                        "agent": payload.get("agent"),
                                        "intent": payload.get("intent"),
                                        "tokens": payload.get("tokens"),
                                        "provenance": payload.get("provenance"),
                                        "actions": payload.get("actions", []),
                                        "verifier": payload.get("verifier"),
                                        "verifier_diagnostics": payload.get("verifier_diagnostics"),
                                        "task_link": payload.get("task_link"),
                                        "reflection": payload.get("reflection"),
                                    }
                                elif event.get("event") == "replace":
                                    try:
                                        payload = json.loads(event["data"])
                                    except (KeyError, json.JSONDecodeError, TypeError):
                                        payload = {}
                                    if "content" in payload:
                                        assistant_chunks = [str(payload["content"])]
                                yield event
                        assistant_content = "".join(assistant_chunks)
                        # Use a fresh DB session for persistence to avoid stale state after SSE streaming
                        try:
                            async with session_factory() as persist_db:
                                await _persist_chat_turn(persist_db, session.id, body.message, assistant_content, assistant_metadata)
                        except SQLAlchemyError as persist_err:
                            logger.exception("Failed to persist chat turn: %s", persist_err)
                            yield {
                                "event": "warning",
                                "data": json.dumps({
                                    "type": "persistence_failed",
                                    "message": "Your conversation was not saved. You may need to resend your message.",
                                }),
                            }
                    except TimeoutError:
                        logger.warning("SSE stream timed out after %ds for session %s", _SSE_TIMEOUT_SECONDS, session.id)
                        yield {"event": "error", "data": json.dumps({"error": "Response timed out. Please try again with a simpler question."})}
                    except AppError as e:
                        logger.exception("Orchestrator AppError: %s", e)
                        yield {"event": "error", "data": json.dumps({"error": e.message})}
                    except (ValueError, KeyError, SQLAlchemyError, ConnectionError, OSError, RuntimeError) as e:
                        from libs.exceptions import is_llm_unavailable_error
                        if is_llm_unavailable_error(e):
                            error_msg = "The AI service is temporarily unavailable. Please try again shortly."
                        else:
                            error_msg = "An internal error occurred. Please try again."
                        logger.exception("Orchestrator error: %s", e)
                        yield {"event": "error", "data": json.dumps({"error": error_msg})}
            except StreamLimitExceeded:
                yield {
                    "event": "error",
                    "data": json.dumps({"error": "Too many active conversations. Please close one before starting another."}),
                }

    return EventSourceResponse(event_generator())


@router.get("/greeting/{course_id}", summary="Get personalized greeting", description="Generate a context-aware greeting using mastery graph and review state.")
async def get_greeting(
    course_id: uuid.UUID,
    lang: str | None = Query(None),
    request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Generate a personalized AI greeting when entering a course.

    Uses LOOM mastery graph, LECTOR review state, and active wrong answers / SRS
    due items to craft an accurate, localized greeting.
    """
    course = await get_course_for_read_or_404(db, course_id, user=user)

    raw_lang = (lang or "").strip().lower()
    if not raw_lang and request is not None:
        raw_lang = (request.headers.get("accept-language") or "").strip().lower()
    is_zh = raw_lang.startswith("zh")

    # Gather learning state
    greeting_parts = [
        f"欢迎回到 **{course.name}**！" if is_zh else f"Welcome back to **{course.name}**!"
    ]

    review: dict | None = None
    upcoming = None
    days_until: int | None = None
    degraded_features: list[str] = []

    try:
        from services.lector import get_review_summary
        review = await get_review_summary(db, user.id, course_id)

        if review.get("needs_review") and review.get("urgent_count", 0) > 0:
            concepts = review.get("concepts_at_risk", [])[:3]
            urgent_cnt = int(review.get("urgent_count", 0))
            if concepts:
                concept_list = ("、".join(f"**{c}**" for c in concepts)) if is_zh else (", ".join(f"**{c}**" for c in concepts))
                greeting_parts.append(
                    f"你有 {urgent_cnt} 个知识点建议优先复习：{concept_list}。"
                    if is_zh
                    else f"You have {urgent_cnt} concept(s) that could use a review: {concept_list}."
                )
            greeting_parts.append(
                "需要我带你开始一轮快速复习吗？"
                if is_zh
                else "Want me to start a quick review session?"
            )
        else:
            # LECTOR 无概念复习时，核查未掌握错题与到期 SRS 题目，避免误报「已全部完成」
            pending_wrong = 0
            due_srs = 0
            try:
                from models.ingestion import WrongAnswer
                from models.problem_srs import ProblemSRS

                now_utc = datetime.now(timezone.utc)
                pending_wrong = int(
                    (
                        await db.execute(
                            select(func.count(WrongAnswer.id)).where(
                                WrongAnswer.user_id == user.id,
                                WrongAnswer.course_id == course_id,
                                WrongAnswer.mastered.is_(False),
                            )
                        )
                    ).scalar()
                    or 0
                )
                due_srs = int(
                    (
                        await db.execute(
                            select(func.count(ProblemSRS.id)).where(
                                ProblemSRS.user_id == user.id,
                                ProblemSRS.course_id == course_id,
                                ProblemSRS.review_suspended.is_(False),
                                ProblemSRS.next_review_at <= now_utc,
                            )
                        )
                    ).scalar()
                    or 0
                )
            except (ImportError, SQLAlchemyError):
                pending_wrong = 0
                due_srs = 0

            pending_total = max(pending_wrong, due_srs)
            if pending_total > 0:
                greeting_parts.append(
                    f"本课目前有 {pending_total} 项待复习/错题，建议先巩固薄弱点。"
                    if is_zh
                    else f"You have {pending_total} pending review or wrong-answer item(s) in this course."
                )
            else:
                greeting_parts.append(
                    "目前暂无待复习项目，进度保持得很好！"
                    if is_zh
                    else "You're all caught up on reviews!"
                )
    except (ImportError, SQLAlchemyError, KeyError, ValueError, TypeError) as exc:
        logger.warning("Greeting: review summary unavailable: %s", exc)
        degraded_features.append("review_summary")

    try:
        from services.loom_graph import get_mastery_graph
        graph = await get_mastery_graph(db, user.id, course_id)

        if graph.get("weak_concepts"):
            weak = graph["weak_concepts"][:2]
            greeting_parts.append(
                f"薄弱环节：{'、'.join(weak)}。"
                if is_zh
                else f"Areas to strengthen: {', '.join(weak)}."
            )
        elif graph.get("nodes"):
            mastered = sum(1 for n in graph["nodes"] if n.get("mastery", 0) >= 0.8)
            total = len(graph["nodes"])
            if total > 0:
                greeting_parts.append(
                    f"目前已掌握 {mastered}/{total} 个知识点。"
                    if is_zh
                    else f"You've mastered {mastered}/{total} concepts so far."
                )
    except (ImportError, SQLAlchemyError, KeyError, ValueError, TypeError) as exc:
        logger.warning("Greeting: mastery graph unavailable: %s", exc)
        degraded_features.append("mastery_graph")

    # Check for upcoming deadlines
    try:
        from models.ingestion import Assignment
        now = datetime.now(timezone.utc)
        result = await db.execute(
            select(Assignment)
            .where(
                Assignment.course_id == course_id,
                Assignment.due_date >= now,
            )
            .order_by(Assignment.due_date.asc())
            .limit(1)
        )
        upcoming = result.scalar_one_or_none()
        if upcoming:
            days_until = (upcoming.due_date - now).days
            if days_until <= 3:
                greeting_parts.append(
                    f"提醒：**{upcoming.title}** 还有 {days_until} 天截止！"
                    if is_zh
                    else f"Heads up: **{upcoming.title}** is due in {days_until} day(s)!"
                )
    except (ImportError, SQLAlchemyError, KeyError, ValueError, TypeError) as exc:
        logger.warning("Greeting: deadlines unavailable: %s", exc)
        degraded_features.append("deadlines")

    greeting_parts.append("今天想先学习哪部分内容？" if is_zh else "What would you like to work on?")

    # Build suggested actions based on greeting context
    suggested_actions: list[dict[str, str]] = []
    if review and review.get("needs_review") and review.get("urgent_count", 0) > 0:
        suggested_actions.append({
            "action": "agent_insight",
            "value": "review_needed",
            "extra": f"{review.get('urgent_count', 0)} concept(s) at risk",
        })
    if upcoming and days_until is not None and days_until <= 7:
        suggested_actions.append({
            "action": "suggest_mode",
            "value": "exam_prep",
            "extra": f"{upcoming.title} due in {days_until} day(s)",
        })

    # Evaluate proactive session offer (Bloom 2σ — system-initiated learning)
    proactive_session = None
    try:
        from services.agent.proactive_session_planner import evaluate_proactive_session
        offer = await evaluate_proactive_session(db, user.id, course_id)
        if offer.should_initiate:
            proactive_session = {
                "should_initiate": True,
                "reason": offer.reason,
                "session_type": offer.session_type,
                "topic": offer.topic,
                "concepts_at_risk": offer.concepts_at_risk,
                "resumption_prompt": offer.resumption_prompt,
            }
            suggested_actions.insert(0, {
                "action": "start_guided_session",
                "value": offer.session_type,
                "extra": offer.reason,
            })
    except (ImportError, Exception) as exc:
        logger.debug("Proactive session evaluation skipped: %s", exc)

    response = {
        "greeting": " ".join(greeting_parts),
        "course_name": course.name,
        "suggested_actions": suggested_actions,
    }
    if proactive_session:
        response["proactive_session"] = proactive_session
    if degraded_features:
        response["degraded"] = degraded_features
    return response
