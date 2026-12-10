"""Flashcard generation service.

Auto-generates flashcards from course content using LLM.
Reference: spaceforge — 6-provider AI flashcard generation pattern.
"""

import uuid
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree, INFO_CATEGORIES
from models.progress import LearningProgress
from services.content.chapter_assignment import AssignableItem, match_items_to_chapters
from services.content.subtree import select_subtree_content_nodes
from services.llm.router import get_llm_client
from services.spaced_repetition.fsrs import FSRSCard, review_card

logger = logging.getLogger(__name__)

FLASHCARD_PROMPT = """Generate flashcards from this educational content.

Content:
{content}

Create {count} flashcards. Each flashcard should have:
- A clear, specific question (front)
- A concise, accurate answer (back)
- A difficulty tag: easy, medium, or hard
- `knowledge_points`: 1-3 concise core concepts tested by this card
- `source_node_ref`: the exact section ref (e.g. "N1", "N2") from the content above that teaches this card's concept

Output as JSON array:
[
  {{"front": "question", "back": "answer", "difficulty": "medium", "knowledge_points": ["concept"], "source_node_ref": "N1"}},
  ...
]

Rules:
- Focus on key concepts and definitions
- Avoid trivial questions
- Make questions specific enough to have one clear answer
- Include a mix of recall, understanding, and application questions
- Set `source_node_ref` to the MOST SPECIFIC section ref (N1, N2, ...) where the concept is explained
- Match the primary language of the provided content for `front`, `back`, and `knowledge_points` (e.g., write Chinese flashcards for Chinese notes, keeping code/technical terms as-is), while keeping `difficulty` as `easy`, `medium`, or `hard`"""

_MODE_FLASHCARD_HINTS: dict[str, str] = {
    "exam_prep": "\nMode: EXAM PREP — Prefer cloze-deletion style and application questions. Bias toward harder difficulty.",
    "maintenance": "\nMode: MAINTENANCE — Only cover previously-seen core concepts. Focus on retention, not new material.",
    "self_paced": "\nMode: SELF-PACED — Include exploratory, open-ended questions. Encourage cross-topic connections.",
    "course_following": "\nMode: COURSE FOLLOWING — Follow the syllabus order. Only test concepts from the provided content.",
}


async def generate_flashcards(
    db: AsyncSession,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = None,
    count: int = 5,
    mode: str | None = None,
) -> list[dict]:
    """Generate flashcards from course content using LLM.

    If content_node_id is provided, generates from that specific node.
    Otherwise, generates from the most recent content.
    """
    # Get content
    if content_node_id is not None:
        nodes, _ = await select_subtree_content_nodes(db, course_id, content_node_id)
    else:
        result = await db.execute(
            select(CourseContentTree)
            .where(CourseContentTree.course_id == course_id)
            .order_by(CourseContentTree.created_at.desc())
        )
        all_nodes = list(result.scalars().all())
        nodes = [
            n
            for n in all_nodes
            if (n.content_category or "") not in INFO_CATEGORIES and (n.content or "").strip()
        ][:5]
        if not nodes:
            nodes = [
                n
                for n in all_nodes
                if (n.content_category or "") not in INFO_CATEGORIES and (n.title or "").strip()
            ][:5]
        if not nodes:
            return []

    ref_map: dict[str, CourseContentTree] = {
        f"N{idx}": node for idx, node in enumerate(nodes, start=1)
    }
    content = "\n\n".join(
        f"[{ref}] ## {n.title}\n{n.content or ''}"
        for ref, n in ref_map.items()
    )[:5000]  # Limit context size

    client = get_llm_client()
    prompt = FLASHCARD_PROMPT.format(content=content, count=count)
    if mode and mode in _MODE_FLASHCARD_HINTS:
        prompt += _MODE_FLASHCARD_HINTS[mode]
    response, _ = await client.chat(
        "You are an expert at creating educational flashcards. Output only valid JSON.",
        prompt,
    )

    # Parse response
    from libs.text_utils import parse_llm_json

    raw_flashcards = parse_llm_json(response, default=[])
    if not isinstance(raw_flashcards, list):
        logger.warning("Failed to parse flashcard JSON, returning empty")
        raw_flashcards = []

    flashcards = [c for c in raw_flashcards if isinstance(c, dict)]

    # 按 source_node_ref 映射真实节点；多节点且未填时收集待动态匹配
    unresolved_indices: list[int] = []
    assignable_items: list[AssignableItem] = []

    for i, card in enumerate(flashcards):
        card["id"] = str(uuid.uuid4())
        card["course_id"] = str(course_id)
        raw_ref = card.pop("source_node_ref", None)
        ref_key = str(raw_ref or "").strip().upper()
        matched_node = ref_map.get(ref_key) if ref_key else None

        raw_kps = card.get("knowledge_points")
        if isinstance(raw_kps, list):
            cleaned_kps = [str(k).strip() for k in raw_kps if str(k or "").strip()][:8]
            if cleaned_kps:
                card["knowledge_points"] = cleaned_kps
            else:
                card.pop("knowledge_points", None)
        else:
            cleaned_kps = []

        if matched_node is not None:
            card["content_node_id"] = str(matched_node.id)
            card["chapter_assignment_source"] = "auto"
        elif len(nodes) == 1:
            card["content_node_id"] = str(nodes[0].id)
            card["chapter_assignment_source"] = "auto"
        else:
            unresolved_indices.append(i)
            assignable_items.append(
                AssignableItem(
                    item_id=str(i),
                    kind="flashcard",
                    text=str(card.get("front") or ""),
                    answer=str(card.get("back") or ""),
                    knowledge_points=cleaned_kps,
                )
            )

        card["fsrs"] = {
            "difficulty": 5.0,
            "stability": 0.0,
            "reps": 0,
            "lapses": 0,
            "state": "new",
            "due": None,
        }

    if unresolved_indices:
        matched_map = await match_items_to_chapters(assignable_items, nodes, use_llm=True)
        for i in unresolved_indices:
            nid = matched_map.get(str(i))
            flashcards[i]["content_node_id"] = str(nid) if nid is not None else None
            flashcards[i]["chapter_assignment_source"] = "auto"

    return flashcards


def review_flashcard(card_data: dict, rating: int) -> dict:
    """Process a flashcard review using FSRS algorithm.

    rating: 1=Again, 2=Hard, 3=Good, 4=Easy
    Returns updated card data with next review date.
    """
    fsrs_data = card_data.get("fsrs", {})

    card = FSRSCard(
        difficulty=fsrs_data.get("difficulty", 5.0),
        stability=fsrs_data.get("stability", 0.0),
        reps=fsrs_data.get("reps", 0),
        lapses=fsrs_data.get("lapses", 0),
        state=fsrs_data.get("state", "new"),
        last_review=datetime.fromisoformat(fsrs_data["last_review"]) if fsrs_data.get("last_review") else None,
    )

    card, log = review_card(card, rating)

    card_data["fsrs"] = {
        "difficulty": card.difficulty,
        "stability": card.stability,
        "reps": card.reps,
        "lapses": card.lapses,
        "state": card.state,
        "last_review": card.last_review.isoformat() if card.last_review else None,
        "due": card.due.isoformat() if card.due else None,
    }

    return card_data
