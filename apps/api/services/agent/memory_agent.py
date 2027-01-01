"""MemoryConsolidationAgent — background agent for memory maintenance.

Borrows from:
- OpenClaw Memory Flush: auto-flush to persistent storage near context limits
- OpenAkita consolidation: periodic dedup + decay routines
- memU layer hierarchy: Resource → Item → Category organization
- EverMemOS MemCell: atomic memory lifecycle management

Runs as a background task (OpenClaw Queue Lane: cron lane) for:
1. Real-time Flush: save important memories during long sessions
2. Periodic Consolidation: dedup + decay + categorize + merge
3. Session Episodic Summary: create session-level episode memories
4. Auto-consolidation: trigger after every N messages
"""

import json
import logging
import uuid
from collections import Counter, OrderedDict
from datetime import datetime, timezone

from sqlalchemy import select, func, case, literal_column
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from models.memory import ConversationMemory, MEMCELL_TYPES
from services.memory.pipeline import consolidate_memories, generate_embedding
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)


# ── Categorization (memU pattern) ──

CATEGORIZE_PROMPT = """Given these uncategorized memory entries for a student, assign each a category.

Categories should be course topics or learning themes, e.g.:
- "Linear Algebra / Eigenvalues"
- "Calculus / Limits"
- "Study Habits"
- "Error Patterns"

Memories:
{memories}

Output JSON array: [{{"id": "<memory_id>", "category": "<category>"}}]
Only categorize memories that clearly belong to a topic. Skip ambiguous ones."""


async def categorize_uncategorized(
    db: AsyncSession,
    user_id: uuid.UUID,
    batch_size: int = 20,
) -> dict:
    """Assign categories to uncategorized memories (memU 3-layer pattern).

    Runs periodically to organize flat memories into a hierarchy.
    """
    result = await db.execute(
        select(ConversationMemory)
        .where(
            ConversationMemory.user_id == user_id,
            ConversationMemory.category.is_(None),
        )
        .order_by(ConversationMemory.created_at.desc())
        .limit(batch_size)
    )
    memories = list(result.scalars().all())

    if not memories:
        return {"categorized": 0}

    # Build memory text for LLM
    mem_text = "\n".join(
        f'- id="{m.id}" type={m.memory_type}: {m.summary[:100]}'
        for m in memories
    )

    from libs.exceptions import LLMUnavailableError

    try:
        client = get_llm_client("fast")
        response, _ = await client.extract(
            "You are a memory organizer. Output valid JSON array.",
            CATEGORIZE_PROMPT.format(memories=mem_text),
        )
        response = response.strip()
        if "```" in response:
            json_start = response.find("[")
            json_end = response.rfind("]") + 1
            if json_start >= 0 and json_end > json_start:
                response = response[json_start:json_end]

        import json
        categories = json.loads(response)
        if not isinstance(categories, list):
            return {"categorized": 0}

        # Apply categories
        mem_map = {str(m.id): m for m in memories}
        categorized = 0
        for item in categories:
            mem_id = item.get("id")
            category = item.get("category", "").strip()
            if mem_id in mem_map and category:
                mem_map[mem_id].category = category[:100]
                categorized += 1

        if categorized:
            await db.flush()
        return {"categorized": categorized}

    except LLMUnavailableError:
        logger.debug("Memory categorization skipped: LLM unavailable")
        return {"categorized": 0}
    except (SQLAlchemyError, ConnectionError, TimeoutError, ValueError, json.JSONDecodeError, RuntimeError) as e:
        logger.exception("Memory categorization failed: %s", e)
        return {"categorized": 0}


# ── Full Consolidation Pipeline ──

async def run_full_consolidation(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
) -> dict:
    """Run the full memory consolidation pipeline.

    Combines:
    1. Deduplication + decay (EverMemOS + OpenAkita)
    2. Categorization (memU)
    3. Stats collection

    Intended to run as a cron job (OpenClaw cron lane).
    """
    # Step 1: Consolidate (dedup + decay) 并先提交释放写锁，再调用外部 LLM 分类
    consolidation_result = await consolidate_memories(db, user_id, course_id)
    await db.commit()

    # Step 2: Categorize uncategorized（无前置写锁等待外部 LLM）
    categorization_result = await categorize_uncategorized(db, user_id)
    await db.commit()

    # Step 3: Collect stats
    count_result = await db.execute(
        select(func.count(ConversationMemory.id))
        .where(ConversationMemory.user_id == user_id)
    )
    total_memories = count_result.scalar() or 0

    return {
        **consolidation_result,
        **categorization_result,
        "total_memories": total_memories,
    }


# ── Memory Statistics ──

async def get_memory_stats(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
) -> dict:
    """Get memory health statistics for the analytics dashboard.

    Returns type distribution, age stats, importance distribution,
    and consolidation health indicators.
    """
    base_filter = [ConversationMemory.user_id == user_id]
    if course_id:
        base_filter.append(ConversationMemory.course_id == course_id)

    # Total count
    total_q = await db.execute(
        select(func.count(ConversationMemory.id)).where(*base_filter)
    )
    total = total_q.scalar() or 0

    if total == 0:
        return {
            "total": 0,
            "by_type": {},
            "avg_importance": 0,
            "needs_consolidation": False,
            "oldest_days": 0,
            "uncategorized": 0,
            "merged_count": 0,
        }

    # Count by type
    type_q = await db.execute(
        select(ConversationMemory.memory_type, func.count(ConversationMemory.id))
        .where(*base_filter)
        .group_by(ConversationMemory.memory_type)
    )
    by_type = {row[0]: row[1] for row in type_q.fetchall()}

    # Average importance
    imp_q = await db.execute(
        select(func.avg(ConversationMemory.importance)).where(*base_filter)
    )
    avg_importance = round(float(imp_q.scalar() or 0), 3)

    # Uncategorized count
    uncat_q = await db.execute(
        select(func.count(ConversationMemory.id))
        .where(*base_filter, ConversationMemory.category.is_(None))
    )
    uncategorized = uncat_q.scalar() or 0

    # Oldest memory age in days
    oldest_q = await db.execute(
        select(func.min(ConversationMemory.created_at)).where(*base_filter)
    )
    oldest = oldest_q.scalar()
    now = datetime.now(timezone.utc)
    if oldest:
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        oldest_days = int((now - oldest).total_seconds() / 86400)
    else:
        oldest_days = 0

    # Merged memories count (those with merge_count > 1 in metadata)
    # We can approximate from metadata_json but for now count all
    all_mems_q = await db.execute(
        select(ConversationMemory.metadata_json)
        .where(*base_filter)
        .where(ConversationMemory.metadata_json.isnot(None))
    )
    merged_count = sum(
        1 for row in all_mems_q.scalars().all()
        if isinstance(row, dict) and row.get("merge_count", 1) > 1
    )

    # Consolidation health: suggest if > 100 memories or > 30% uncategorized
    needs_consolidation = total > 100 or (uncategorized / total > 0.3 if total else False)

    return {
        "total": total,
        "by_type": by_type,
        "avg_importance": avg_importance,
        "needs_consolidation": needs_consolidation,
        "oldest_days": oldest_days,
        "uncategorized": uncategorized,
        "merged_count": merged_count,
    }


# ── Auto-consolidation Trigger ──

# Track message counts per user to trigger consolidation (bounded LRU)
_MAX_MESSAGE_COUNTER_USERS = 5_000
_message_counters: OrderedDict[str, int] = OrderedDict()
AUTO_CONSOLIDATE_EVERY = 20  # Run consolidation every N messages


async def maybe_auto_consolidate(
    db: AsyncSession,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
) -> dict | None:
    """Check if auto-consolidation should run based on message count.

    Called during post-processing. Returns consolidation results if triggered,
    None otherwise.
    """
    key = str(user_id)
    count = _message_counters.get(key, 0) + 1
    _message_counters[key] = count
    _message_counters.move_to_end(key)
    while len(_message_counters) > _MAX_MESSAGE_COUNTER_USERS:
        _message_counters.popitem(last=False)

    if count >= AUTO_CONSOLIDATE_EVERY:
        _message_counters[key] = 0
        logger.info("Auto-consolidation triggered for user %s (every %d messages)", user_id, AUTO_CONSOLIDATE_EVERY)
        result = await run_full_consolidation(db, user_id, course_id)
        return result

    return None
