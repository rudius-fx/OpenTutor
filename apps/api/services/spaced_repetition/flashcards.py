"""Flashcard generation service.

Auto-generates flashcards from course content using LLM.
Reference: spaceforge — 6-provider AI flashcard generation pattern.
"""

from collections.abc import Awaitable, Callable
import uuid
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import AppError, NotFoundError, ValidationError
from models.content import CourseContentTree, INFO_CATEGORIES
from models.course import Course
from models.knowledge_graph import ConceptAnchor, KnowledgeNode
from models.progress import LearningProgress
from services.content.chapter_assignment import AssignableItem, match_items_to_chapters
from services.content.subtree import resolve_allowed_node_ids, select_subtree_content_nodes
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.llm.router import get_llm_client
from services.spaced_repetition.flashcard_store import count_active_cards_by_concept
from services.spaced_repetition.fsrs import FSRSCard, review_card

logger = logging.getLogger(__name__)

MAX_FLASHCARD_COUNT = 20
DEFAULT_FLASHCARDS_PER_CONCEPT = 2
MIN_FLASHCARDS_PER_CONCEPT = 1
MAX_FLASHCARDS_PER_CONCEPT = 5
CONCEPT_FLASHCARD_CHUNK_SIZE = 5

CONCEPT_FLASHCARD_PROMPT = """Generate concept-targeted flashcards for the following knowledge concepts.

Target concepts (create EXACTLY {cards_per_concept} high-value flashcard(s) for EACH concept listed below):
{concept_blocks}

Output ONLY a valid JSON array where each element has:
- `concept_ref`: the exact ref tag (e.g. "C1", "C2") from the target concepts above
- `front`: a clear, specific question
- `back`: a concise, accurate answer
- `difficulty`: "easy", "medium", or "hard"
- `knowledge_points`: list of 1-3 concise core concept names, ALWAYS putting the target concept's exact name FIRST

Example JSON:
[
  {{"concept_ref": "C1", "front": "question", "back": "answer", "difficulty": "medium", "knowledge_points": ["Target Concept Name"]}}
]

Rules:
- Create EXACTLY {cards_per_concept} flashcard(s) per target concept; do NOT skip any concept and do NOT mix concepts across refs
- Focus on generalizable principles, syntax/formula templates, contrasts, pitfalls, and fresh-scenario transfer — NEVER parrot the source note's concrete example variable/type names repeatedly
- Avoid trivial definition-only cards; prefer active recall, misconception checks, and concise micro-application
- Use clean Markdown formatting (backticks for inline code, fenced blocks for multi-line code, `$...$` for math)
- Match the primary language of the provided concepts and source excerpts for `front`, `back`, and `knowledge_points`, while keeping `difficulty` in `easy` / `medium` / `hard`"""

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
- Focus on generalizable principles, syntax templates, contrasts, pitfalls, and applied transfer — treat concrete examples/identifiers in the source material (e.g. a specific struct/variable name or number) ONLY as teaching vehicles, NOT the tested target itself
- Anti-parroting: NEVER copy the source's concrete example variable/type names repeatedly across cards; whenever a card includes a code snippet or scenario, invent a FRESH equivalent scenario from a different domain (e.g. Student, Point, Book, Product, Rectangle) to test real transfer
- Aim for a balanced mix across cards: (1) core syntax/concept principle, (2) common pitfall / comparison / syntax bug check (if the source note contains a subtle syntax or conceptual typo, turn it into a pitfall/correction card rather than repeating the bug as correct), (3) fresh-scenario micro-application, and (4) at most 20%-30% immediately adjacent practical extensions of the SAME topic, clearly prefixed with `[延伸]` (or `[Extension]` for English notes) on the back — NEVER drift into unrelated chapters
- Avoid trivial questions and make each front specific enough to have one clear answer
- Use clean Markdown formatting when helpful: wrap inline code/identifiers in backticks, wrap multi-line code in fenced code blocks, and wrap math formulas in dollar delimiters (`$...$`)
- Anchor metadata strictly to the source topic: ALWAYS set `source_node_ref` to the MOST SPECIFIC anchor section ref (N1, N2, ...) that triggered the card — EVEN for pitfall or `[延伸]` cards (never leave `source_node_ref` empty or null); put the source note's core concept FIRST in `knowledge_points` (e.g. core topic first, then optional adjacent sub-concept, never only the fresh example's domain noun)
- Match the primary language of the provided content for `front`, `back`, and `knowledge_points` (e.g., write Chinese flashcards for Chinese notes, keeping code/technical terms as-is), while keeping `difficulty` as `easy`, `medium`, or `hard`"""

_MODE_FLASHCARD_HINTS: dict[str, str] = {
    "exam_prep": "\nMode: EXAM PREP — Prefer cloze-deletion style, pitfall contrasts, and fresh-scenario application cards. Bias toward harder difficulty.",
    "maintenance": "\nMode: MAINTENANCE — Focus on retaining previously-seen core concepts and pitfalls using fresh transfer scenarios rather than verbatim source examples.",
    "self_paced": "\nMode: SELF-PACED — Include deeper why/how questions and adjacent practical connections within the topic.",
    "course_following": "\nMode: COURSE FOLLOWING — Stay anchored to the current chapter's core concepts and immediately adjacent pitfalls/extensions (do not jump to unrelated chapters), while STILL using fresh scenarios instead of parroting the note's literal examples.",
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
    count = min(max(int(count), 1), MAX_FLASHCARD_COUNT)

    # Get content
    if content_node_id is not None:
        nodes, _ = await select_subtree_content_nodes(db, course_id, content_node_id)
    else:
        result = await db.execute(
            select(CourseContentTree)
            .where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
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

    flashcards = [c for c in raw_flashcards if isinstance(c, dict)][:count]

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


def resolve_course_flashcards_per_concept(
    course: Course,
    override: int | None = None,
) -> int:
    """读取并安全钳制课程级每知识点配卡数（1..5，默认 2）。"""
    raw: Any = override
    if raw is None:
        meta = getattr(course, "metadata_", None)
        if isinstance(meta, dict):
            raw = meta.get("flashcards_per_concept")
    if isinstance(raw, bool):
        return DEFAULT_FLASHCARDS_PER_CONCEPT
    if isinstance(raw, int):
        return min(max(raw, MIN_FLASHCARDS_PER_CONCEPT), MAX_FLASHCARDS_PER_CONCEPT)
    if isinstance(raw, str):
        try:
            parsed = int(raw.strip())
            return min(max(parsed, MIN_FLASHCARDS_PER_CONCEPT), MAX_FLASHCARDS_PER_CONCEPT)
        except ValueError:
            return DEFAULT_FLASHCARDS_PER_CONCEPT
    return DEFAULT_FLASHCARDS_PER_CONCEPT


async def _validate_active_content_node(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    content_node_id: uuid.UUID,
) -> CourseContentTree:
    row = (
        await db.execute(
            select(CourseContentTree).where(
                CourseContentTree.id == content_node_id,
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("ContentNode", content_node_id)
    return row


async def _load_scoped_concepts(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    concept_ids: list[uuid.UUID] | None = None,
    content_node_id: uuid.UUID | None = None,
    include_descendants: bool = True,
) -> tuple[list[KnowledgeNode], int, dict[uuid.UUID, list[tuple[ConceptAnchor, CourseContentTree]]]]:
    """按作用域加载课程活跃概念及有效（未软退役）锚点章节。"""
    all_concepts = list(
        (
            await db.execute(
                select(KnowledgeNode)
                .where(KnowledgeNode.course_id == course_id)
                .order_by(KnowledgeNode.created_at.asc(), KnowledgeNode.name.asc())
            )
        ).scalars().all()
    )
    course_total_concepts = len(all_concepts)
    all_by_id = {c.id: c for c in all_concepts}

    if concept_ids is not None:
        unique_ids = list(dict.fromkeys(concept_ids))
        if not unique_ids:
            raise ValidationError("concept_ids must not be empty.")
        missing_ids = [cid for cid in unique_ids if cid not in all_by_id]
        if missing_ids:
            raise NotFoundError("Concept", missing_ids[0])
        scoped_concepts = [all_by_id[cid] for cid in unique_ids]
    else:
        scoped_concepts = all_concepts

    # 加载全部活跃（未软退役）锚点及其章节正文，供作用域过滤与生成上下文复用
    scoped_ids = [c.id for c in scoped_concepts]
    anchors_by_kn: dict[uuid.UUID, list[tuple[ConceptAnchor, CourseContentTree]]] = {
        cid: [] for cid in scoped_ids
    }
    if scoped_ids:
        anchor_rows = (
            await db.execute(
                select(ConceptAnchor, CourseContentTree)
                .join(CourseContentTree, ConceptAnchor.content_node_id == CourseContentTree.id)
                .where(
                    ConceptAnchor.knowledge_node_id.in_(scoped_ids),
                    CourseContentTree.course_id == course_id,
                    CourseContentTree.retired_at.is_(None),
                )
                .order_by(ConceptAnchor.is_primary.desc(), ConceptAnchor.created_at.asc())
            )
        ).all()
        for anc, cnode in anchor_rows:
            anchors_by_kn.setdefault(anc.knowledge_node_id, []).append((anc, cnode))

    if concept_ids is None and content_node_id is not None:
        await _validate_active_content_node(
            db,
            course_id=course_id,
            content_node_id=content_node_id,
        )
        allowed_nodes = await resolve_allowed_node_ids(
            db,
            course_id,
            content_node_id,
            include_descendants=include_descendants,
        )
        allowed_set = set(allowed_nodes or ())
        filtered: list[KnowledgeNode] = []
        for c in scoped_concepts:
            in_direct = c.content_node_id in allowed_set
            in_anchor = any(
                cnode.id in allowed_set for _anc, cnode in anchors_by_kn.get(c.id, ())
            )
            if in_direct or in_anchor:
                filtered.append(c)
        scoped_concepts = filtered

    return scoped_concepts, course_total_concepts, anchors_by_kn


async def get_concept_flashcard_coverage(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    content_node_id: uuid.UUID | None = None,
    include_descendants: bool = True,
) -> dict[str, Any]:
    """查询指定课程或章节子树下的知识点闪卡覆盖率（D17）。"""
    cards_per_concept = resolve_course_flashcards_per_concept(course)
    scoped_concepts, course_total_concepts, _anchors = await _load_scoped_concepts(
        db,
        course_id=course.id,
        content_node_id=content_node_id,
        include_descendants=include_descendants,
    )
    counts_by_kn, _ = await count_active_cards_by_concept(
        db,
        user_id=user_id,
        course_id=course.id,
        concepts=scoped_concepts,
    )

    covered = 0
    missing_items: list[dict[str, Any]] = []
    for c in scoped_concepts:
        existing = counts_by_kn.get(c.id, 0)
        if existing >= 1:
            covered += 1
        else:
            missing_items.append(
                {
                    "concept_id": str(c.id),
                    "name": c.name,
                    "content_node_id": str(c.content_node_id) if c.content_node_id else None,
                    "existing_count": 0,
                }
            )

    return {
        "course_id": str(course.id),
        "cards_per_concept": cards_per_concept,
        "course_total_concepts": course_total_concepts,
        "total_concepts": len(scoped_concepts),
        "covered_concepts": covered,
        "missing_concepts": len(missing_items),
        "missing_items": missing_items,
    }


def _resolve_primary_active_node(
    concept: KnowledgeNode,
    anchors: list[tuple[ConceptAnchor, CourseContentTree]],
    active_nodes_by_id: dict[uuid.UUID, CourseContentTree],
) -> tuple[CourseContentTree | None, str | None]:
    """为概念解析主活跃章节节点与原文锚点（自动忽略已软退役节点）。"""
    if anchors:
        primary_anc, primary_node = anchors[0]
        return primary_node, primary_anc.source_anchor
    if concept.content_node_id is not None:
        direct_node = active_nodes_by_id.get(concept.content_node_id)
        if direct_node is not None:
            return direct_node, None
    return None, None


async def sync_flashcards_for_concepts(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    concept_ids: list[uuid.UUID] | None = None,
    content_node_id: uuid.UUID | None = None,
    include_descendants: bool = True,
    cards_per_concept: int | None = None,
    max_concepts: int = 10,
    mode: str | None = None,
    before_llm_call: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """D17 按知识点批量补配闪卡：已有卡的概念直接跳过，仅对缺卡概念分块生成并落盘（不提交事务）。"""
    per_concept = resolve_course_flashcards_per_concept(course, override=cards_per_concept)
    capped_max = min(max(int(max_concepts), 1), 30)

    scoped_concepts, _course_total, anchors_by_kn = await _load_scoped_concepts(
        db,
        course_id=course.id,
        concept_ids=concept_ids,
        content_node_id=content_node_id,
        include_descendants=include_descendants,
    )
    if not scoped_concepts:
        return {
            "status": "no_concepts",
            "course_id": str(course.id),
            "batch_id": None,
            "cards": [],
            "created_count": 0,
            "cards_per_concept": per_concept,
            "generated_concepts": [],
            "skipped_concepts": [],
            "failed_concepts": [],
            "remaining_missing_concepts": 0,
        }

    counts_by_kn, _ = await count_active_cards_by_concept(
        db,
        user_id=user_id,
        course_id=course.id,
        concepts=scoped_concepts,
    )

    skipped_concepts: list[str] = []
    missing_concepts: list[KnowledgeNode] = []
    for c in scoped_concepts:
        if counts_by_kn.get(c.id, 0) >= 1:
            skipped_concepts.append(c.name)
        else:
            missing_concepts.append(c)

    if not missing_concepts:
        return {
            "status": "up_to_date",
            "course_id": str(course.id),
            "batch_id": None,
            "cards": [],
            "created_count": 0,
            "cards_per_concept": per_concept,
            "generated_concepts": [],
            "skipped_concepts": skipped_concepts,
            "failed_concepts": [],
            "remaining_missing_concepts": 0,
        }

    to_generate = missing_concepts[:capped_max]
    remaining_missing = max(0, len(missing_concepts) - len(to_generate))

    # 仅在确认确实有缺卡概念需要生成时，才执行 LLM 就绪校验（且在分块 try/except 之前）
    if before_llm_call is not None:
        await before_llm_call()

    # 预加载候选概念直接挂接的未退役章节节点
    direct_node_ids = {
        c.content_node_id
        for c in to_generate
        if c.content_node_id is not None and not anchors_by_kn.get(c.id)
    }
    active_nodes_by_id: dict[uuid.UUID, CourseContentTree] = {}
    if direct_node_ids:
        rows = (
            await db.execute(
                select(CourseContentTree).where(
                    CourseContentTree.course_id == course.id,
                    CourseContentTree.id.in_(direct_node_ids),
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).scalars().all()
        active_nodes_by_id = {n.id: n for n in rows}

    from libs.text_utils import parse_llm_json
    from services.generated_assets import save_generated_asset

    client = get_llm_client()
    created_cards: list[dict[str, Any]] = []
    generated_concept_names: list[str] = []
    generated_concept_ids: list[str] = []
    failed_concepts: list[str] = []
    last_chunk_error: Exception | None = None

    for start in range(0, len(to_generate), CONCEPT_FLASHCARD_CHUNK_SIZE):
        chunk = to_generate[start : start + CONCEPT_FLASHCARD_CHUNK_SIZE]
        ref_to_concept: dict[str, KnowledgeNode] = {}
        canon_to_concept: dict[str, KnowledgeNode] = {}
        primary_node_by_cid: dict[uuid.UUID, CourseContentTree | None] = {}
        block_lines: list[str] = []

        for idx, concept in enumerate(chunk, start=1):
            ref = f"C{idx}"
            ref_to_concept[ref] = concept
            canon = concept.canonical_name or canonicalize_concept_name(concept.name)
            if canon:
                canon_to_concept[canon] = concept
            pnode, anchor_quote = _resolve_primary_active_node(
                concept,
                anchors_by_kn.get(concept.id, []),
                active_nodes_by_id,
            )
            primary_node_by_cid[concept.id] = pnode

            excerpt_parts = [f"[{ref}] Concept: {concept.name}"]
            if concept.description:
                excerpt_parts.append(f"Summary: {concept.description}")
            if anchor_quote:
                excerpt_parts.append(f"Anchor excerpt: {anchor_quote[:400]}")
            if pnode is not None:
                excerpt_parts.append(f"Section: {pnode.title}")
                body_text = (pnode.content or "").strip()
                if body_text:
                    excerpt_parts.append(f"Source text:\n{body_text[:900]}")
            block_lines.append("\n".join(excerpt_parts))

        prompt = CONCEPT_FLASHCARD_PROMPT.format(
            cards_per_concept=per_concept,
            concept_blocks="\n\n---\n\n".join(block_lines)[:6000],
        )
        if mode and mode in _MODE_FLASHCARD_HINTS:
            prompt += _MODE_FLASHCARD_HINTS[mode]

        try:
            response, _ = await client.chat(
                "You are an expert at creating concept-targeted educational flashcards. Output only valid JSON.",
                prompt,
            )
            raw_cards = parse_llm_json(response, default=[])
            if not isinstance(raw_cards, list):
                raw_cards = []
        except AppError:
            raise
        except Exception as exc:
            logger.warning("Concept flashcard chunk generation failed: %s", exc)
            last_chunk_error = exc
            failed_concepts.extend(c.name for c in chunk)
            continue

        cards_by_concept_id: dict[uuid.UUID, list[dict[str, Any]]] = {c.id: [] for c in chunk}
        for raw_card in raw_cards:
            if not isinstance(raw_card, dict):
                continue
            front = str(raw_card.get("front") or "").strip()
            back = str(raw_card.get("back") or "").strip()
            if not front or not back:
                continue

            raw_ref = str(raw_card.get("concept_ref") or "").strip().upper()
            target_concept = ref_to_concept.get(raw_ref) if raw_ref else None

            raw_kps = raw_card.get("knowledge_points")
            cleaned_kps: list[str] = []
            if isinstance(raw_kps, list):
                cleaned_kps = [str(k).strip() for k in raw_kps if str(k or "").strip()][:8]
            elif isinstance(raw_kps, str) and raw_kps.strip():
                cleaned_kps = [raw_kps.strip()]

            if target_concept is None:
                for kp in cleaned_kps:
                    cand = canon_to_concept.get(canonicalize_concept_name(kp))
                    if cand is not None:
                        target_concept = cand
                        break

            # 无法映射到本批目标概念的卡片直接丢弃，绝不跨概念串台
            if target_concept is None:
                continue

            bucket = cards_by_concept_id[target_concept.id]
            if len(bucket) >= per_concept:
                continue

            target_canon = target_concept.canonical_name or canonicalize_concept_name(target_concept.name)
            ordered_kps = [target_concept.name]
            seen_kp_canons = {target_canon} if target_canon else set()
            for kp in cleaned_kps:
                kp_canon = canonicalize_concept_name(kp)
                if kp_canon and kp_canon in seen_kp_canons:
                    continue
                if kp_canon:
                    seen_kp_canons.add(kp_canon)
                ordered_kps.append(kp)

            raw_diff = str(raw_card.get("difficulty") or "medium").strip().lower()
            difficulty = raw_diff if raw_diff in {"easy", "medium", "hard"} else "medium"
            pnode = primary_node_by_cid.get(target_concept.id)

            bucket.append(
                {
                    "id": str(uuid.uuid4()),
                    "course_id": str(course.id),
                    "concept_id": str(target_concept.id),
                    "front": front,
                    "back": back,
                    "difficulty": difficulty,
                    "knowledge_points": ordered_kps[:8],
                    "content_node_id": str(pnode.id) if pnode is not None else None,
                    "chapter_assignment_source": "auto",
                    "fsrs": {
                        "difficulty": 5.0,
                        "stability": 0.0,
                        "reps": 0,
                        "lapses": 0,
                        "state": "new",
                        "due": None,
                    },
                }
            )

        for concept in chunk:
            bucket = cards_by_concept_id[concept.id]
            if bucket:
                created_cards.extend(bucket)
                generated_concept_names.append(concept.name)
                generated_concept_ids.append(str(concept.id))
            else:
                failed_concepts.append(concept.name)

    if not created_cards:
        if last_chunk_error is not None:
            raise last_chunk_error
        return {
            "status": "partial",
            "course_id": str(course.id),
            "batch_id": None,
            "cards": [],
            "created_count": 0,
            "cards_per_concept": per_concept,
            "generated_concepts": [],
            "skipped_concepts": skipped_concepts,
            "failed_concepts": failed_concepts,
            "remaining_missing_concepts": remaining_missing + len(failed_concepts),
        }

    saved = await save_generated_asset(
        db,
        user_id=user_id,
        course_id=course.id,
        asset_type="flashcards",
        title=f"{course.name} · 知识点闪卡",
        content={"cards": created_cards},
        metadata={
            "count": len(created_cards),
            "generation_strategy": "by_concept",
            "cards_per_concept": per_concept,
            "concept_ids": generated_concept_ids,
        },
    )
    batch_id_str = str(saved["batch_id"])
    response_cards = [
        {**card, "batch_id": batch_id_str, "card_index": idx}
        for idx, card in enumerate(created_cards)
    ]
    status = "partial" if failed_concepts else "generated"
    return {
        "status": status,
        "course_id": str(course.id),
        "batch_id": batch_id_str,
        "cards": response_cards,
        "created_count": len(response_cards),
        "cards_per_concept": per_concept,
        "generated_concepts": generated_concept_names,
        "skipped_concepts": skipped_concepts,
        "failed_concepts": failed_concepts,
        "remaining_missing_concepts": remaining_missing + len(failed_concepts),
    }
