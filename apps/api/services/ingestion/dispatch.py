"""Step 6: Dispatch extracted content to appropriate business tables.

Routes classified content into content_tree, assignments, or exam records,
then triggers deadline extraction and auto-generation of learning content.
"""

import logging
import re
import uuid
from collections import Counter

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.ingestion import IngestionJob, Assignment

logger = logging.getLogger(__name__)

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?\n)---[ \t]*(?:\n|\Z)", re.DOTALL)


def strip_yaml_frontmatter(markdown: str) -> tuple[str, str | None]:
    """剥离文档开头的合法 YAML Frontmatter，避免其中的 # 注释污染章节树。"""
    match = _FRONTMATTER_RE.match(markdown)
    if not match:
        return markdown, None
    return markdown[match.end():], match.group(1).strip()


async def replace_markdown_content_nodes(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
    normalized_content: str,
    archive_old_problems: bool = False,
) -> dict:
    """按 (course_id, source_file) 替换 Markdown 内容树节点，保护既有题目与学习进度。

    与完整 dispatch_content 不同，本函数专为 JSON 推送接口设计：
    - 绝不无条件触发后台 LLM 出题或截止日期提取；
    - 删旧节点前显式断开 LearningProgress / KnowledgeNode / PracticeProblem 外键，
      避免 SQLite ON DELETE CASCADE 静默销毁章节级学习进度；
    - 建新树后按唯一标题回挂关系，保住题库与进度绑定。
    """
    from sqlalchemy import delete as sa_delete
    from models.content import CourseContentTree
    from models.knowledge_graph import KnowledgeNode
    from models.practice import PracticeProblem
    from models.progress import LearningProgress
    from services.parser.pdf import _markdown_to_tree

    # 1. 查找并记录旧节点及其关联实体
    old_rows = (
        await db.execute(
            select(CourseContentTree.id, CourseContentTree.title).where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.source_file == source_file,
            )
        )
    ).all()
    old_id_to_title = {row.id: row.title for row in old_rows}
    old_ids = list(old_id_to_title.keys())

    problem_old_titles: dict[uuid.UUID, str] = {}
    progress_old_meta: list[tuple[uuid.UUID, uuid.UUID, str]] = []  # (progress_id, user_id, old_title)
    knowledge_old_titles: dict[uuid.UUID, str] = {}
    archived_problems = 0

    if old_ids:
        prob_rows = (
            await db.execute(
                select(
                    PracticeProblem.id,
                    PracticeProblem.content_node_id,
                    PracticeProblem.is_archived,
                    PracticeProblem.locked,
                    PracticeProblem.source,
                ).where(PracticeProblem.content_node_id.in_(old_ids))
            )
        ).all()
        # 关键保护：用户导入原题（source=="imported"）或显式锁定的题目绝不在同步笔记时自动归档
        archivable_problem_ids = [
            r.id
            for r in prob_rows
            if not r.is_archived and not r.locked and r.source != "imported"
        ]
        archivable_set = set(archivable_problem_ids)
        for r in prob_rows:
            will_archive = archive_old_problems and (r.id in archivable_set)
            if not r.is_archived and not will_archive and r.content_node_id in old_id_to_title:
                problem_old_titles[r.id] = old_id_to_title[r.content_node_id]

        prog_rows = (
            await db.execute(
                select(
                    LearningProgress.id,
                    LearningProgress.user_id,
                    LearningProgress.content_node_id,
                ).where(LearningProgress.content_node_id.in_(old_ids))
            )
        ).all()
        for r in prog_rows:
            if r.content_node_id in old_id_to_title:
                progress_old_meta.append((r.id, r.user_id, old_id_to_title[r.content_node_id]))

        kn_rows = (
            await db.execute(
                select(KnowledgeNode.id, KnowledgeNode.content_node_id).where(
                    KnowledgeNode.content_node_id.in_(old_ids)
                )
            )
        ).all()
        for r in kn_rows:
            if r.content_node_id in old_id_to_title:
                knowledge_old_titles[r.id] = old_id_to_title[r.content_node_id]

        # 解除 PracticeProblem 外键（仅显式要求时才归档可归档旧题，跳过 locked/imported 原题）
        if archive_old_problems and archivable_problem_ids:
            await db.execute(
                PracticeProblem.__table__.update()
                .where(PracticeProblem.id.in_(archivable_problem_ids))
                .values(is_archived=True, content_node_id=None)
            )
            archived_problems = len(archivable_problem_ids)
        await db.execute(
            PracticeProblem.__table__.update()
            .where(PracticeProblem.content_node_id.in_(old_ids))
            .values(content_node_id=None)
        )

        # 关键保护：显式置空 LearningProgress / KnowledgeNode 外键，阻断 ON DELETE CASCADE 删进度
        await db.execute(
            LearningProgress.__table__.update()
            .where(LearningProgress.content_node_id.in_(old_ids))
            .values(content_node_id=None)
        )
        await db.execute(
            KnowledgeNode.__table__.update()
            .where(KnowledgeNode.content_node_id.in_(old_ids))
            .values(content_node_id=None)
        )

        # 断开自引用并删除旧内容节点
        await db.execute(
            CourseContentTree.__table__.update()
            .where(CourseContentTree.id.in_(old_ids))
            .values(parent_id=None)
        )
        await db.execute(
            CourseContentTree.__table__.update()
            .where(CourseContentTree.parent_id.in_(old_ids))
            .values(parent_id=None)
        )
        await db.execute(
            sa_delete(CourseContentTree).where(CourseContentTree.id.in_(old_ids))
        )
        await db.flush()

    # 2. 剥离 Frontmatter 并构建新内容树（含空树兜底）
    body, frontmatter = strip_yaml_frontmatter(normalized_content)
    effective_body = body.strip()
    nodes = (
        _markdown_to_tree(markdown=body, course_id=course_id, source_file=source_file)
        if effective_body
        else []
    )
    if not nodes:
        fallback_title = source_file.rsplit("/", 1)[-1] or source_file
        nodes = [
            CourseContentTree(
                id=uuid.uuid4(),
                course_id=course_id,
                parent_id=None,
                title=fallback_title[:500],
                level=0,
                order_index=0,
                content=effective_body or normalized_content.strip(),
                source_file=source_file,
                source_type="markdown",
                content_category="notes",
            )
        ]

    for idx, node in enumerate(nodes):
        node.source_type = "markdown"
        node.source_file = source_file
        node.content_category = "notes"
        if idx == 0 and frontmatter is not None:
            node.metadata_ = {**(node.metadata_ or {}), "frontmatter": frontmatter}
        db.add(node)
    await db.flush()

    # 3. 按唯一标题回挂 PracticeProblem / KnowledgeNode / LearningProgress
    title_counts = Counter(node.title for node in nodes)
    unique_title_to_id = {
        node.title: node.id for node in nodes if title_counts[node.title] == 1
    }
    root_node_id = next((n.id for n in nodes if n.parent_id is None), nodes[0].id)

    relinked_problems = 0
    if problem_old_titles:
        for pid, old_title in problem_old_titles.items():
            target_id = unique_title_to_id.get(old_title)
            if target_id is not None:
                await db.execute(
                    PracticeProblem.__table__.update()
                    .where(PracticeProblem.id == pid)
                    .values(content_node_id=target_id)
                )
                relinked_problems += 1

    if knowledge_old_titles:
        for kn_id, old_title in knowledge_old_titles.items():
            target_id = unique_title_to_id.get(old_title)
            if target_id is not None:
                await db.execute(
                    KnowledgeNode.__table__.update()
                    .where(KnowledgeNode.id == kn_id)
                    .values(content_node_id=target_id)
                )

    relinked_progress = 0
    if progress_old_meta:
        # 查询该课程当前所有 LearningProgress 占用情况，防唯一冲突与多 NULL 行冲突
        existing_prog_rows = (
            await db.execute(
                select(
                    LearningProgress.id,
                    LearningProgress.user_id,
                    LearningProgress.content_node_id,
                ).where(LearningProgress.course_id == course_id)
            )
        ).all()
        occupied_node_keys: set[tuple[uuid.UUID, uuid.UUID]] = {
            (r.user_id, r.content_node_id)
            for r in existing_prog_rows
            if r.content_node_id is not None
        }
        null_progress_ids_by_user: dict[uuid.UUID, set[uuid.UUID]] = {}
        for r in existing_prog_rows:
            if r.content_node_id is None:
                null_progress_ids_by_user.setdefault(r.user_id, set()).add(r.id)

        for prog_id, uid, old_title in progress_old_meta:
            target_id = unique_title_to_id.get(old_title)
            if target_id is not None and (uid, target_id) not in occupied_node_keys:
                await db.execute(
                    LearningProgress.__table__.update()
                    .where(LearningProgress.id == prog_id)
                    .values(content_node_id=target_id)
                )
                occupied_node_keys.add((uid, target_id))
                null_progress_ids_by_user.get(uid, set()).discard(prog_id)
                relinked_progress += 1
            elif (
                len(null_progress_ids_by_user.get(uid, set())) > 1
                and (uid, root_node_id) not in occupied_node_keys
            ):
                # 章节改名且该用户已有其他 NULL 进度行时，优先回挂到文档根节点避免多 NULL 行冲突
                await db.execute(
                    LearningProgress.__table__.update()
                    .where(LearningProgress.id == prog_id)
                    .values(content_node_id=root_node_id)
                )
                occupied_node_keys.add((uid, root_node_id))
                null_progress_ids_by_user.get(uid, set()).discard(prog_id)
                relinked_progress += 1

    await db.flush()
    return {
        "nodes": nodes,
        "nodes_created": len(nodes),
        "nodes_replaced": len(old_ids),
        "archived_problems": archived_problems,
        "relinked_problems": relinked_problems,
        "relinked_progress": relinked_progress,
    }


async def dispatch_content(db: AsyncSession, job: IngestionJob) -> dict:
    """Step 6: Dispatch extracted content to appropriate business tables."""
    result = {}

    if not job.course_id or not job.extracted_markdown:
        return result

    category = job.content_category or "other"
    source_name = (job.original_filename or "").lower()
    inferred_text_source = (
        source_name.endswith((".md", ".txt", ".rst", ".html", ".htm"))
        or (job.mime_type or "").startswith("text/")
        or job.source_type == "url"
    )

    if category in ("lecture_slides", "textbook", "notes", "syllabus") or (
        category == "other" and inferred_text_source
    ):
        # Build content tree using PageIndex pattern
        from services.parser.pdf import _markdown_to_tree
        from models.content import CourseContentTree
        source_label = job.original_filename or job.url or "Untitled"
        # A page title may change or be shared by several URLs; dedup and
        # provenance must retain the original URL, while the tree uses its title.
        source_file = job.url if job.source_type == "url" and job.url else source_label

        # Dedup: remove existing content tree nodes from the same source
        # before inserting new ones (prevents duplicates on re-ingestion)
        existing = await db.execute(
            select(CourseContentTree.id).where(
                CourseContentTree.course_id == job.course_id,
                CourseContentTree.source_file == source_file,
            )
        )
        old_ids = existing.scalars().all()
        if old_ids:
            from models.practice import PracticeProblem
            from sqlalchemy import delete as sa_delete

            # 1. Nullify FK references from practice_problems
            await db.execute(
                PracticeProblem.__table__.update()
                .where(PracticeProblem.content_node_id.in_(old_ids))
                .values(content_node_id=None)
            )
            # 2. Break self-referential parent_id chain (NO ACTION on delete):
            #    a) NULL out parent_id of the nodes being deleted
            await db.execute(
                CourseContentTree.__table__.update()
                .where(CourseContentTree.id.in_(old_ids))
                .values(parent_id=None)
            )
            #    b) NULL out parent_id of any OTHER node whose parent is being deleted
            await db.execute(
                CourseContentTree.__table__.update()
                .where(CourseContentTree.parent_id.in_(old_ids))
                .values(parent_id=None)
            )
            # 3. Bulk delete — all FK chains are now clear
            await db.execute(
                sa_delete(CourseContentTree).where(
                    CourseContentTree.id.in_(old_ids)
                )
            )
            await db.flush()
            logger.info("Dedup: removed %d existing nodes for source %s", len(old_ids), source_label)

        # PPT files: split per slide for precise search
        is_pptx = source_name.endswith((".pptx", ".ppt"))
        if is_pptx:
            import uuid as _uuid
            full_content = job.extracted_markdown.strip()
            slide_separator = "\n\n---\n\n"
            slide_chunks = [s.strip() for s in full_content.split(slide_separator) if s.strip()]

            root_summary = full_content[:500] + "..." if len(full_content) > 500 else full_content
            root = CourseContentTree(
                id=_uuid.uuid4(),
                course_id=job.course_id,
                parent_id=None,
                title=job.original_filename or "Presentation",
                level=0,
                order_index=0,
                content=root_summary,
                source_file=source_file,
                source_type=job.source_type,
            )
            nodes = [root]

            for i, slide_content in enumerate(slide_chunks):
                lines = slide_content.split("\n")
                title = lines[0].lstrip("#").strip() if lines else f"Slide {i + 1}"
                if not title or len(title) > 100:
                    title = f"Slide {i + 1}"
                child = CourseContentTree(
                    id=_uuid.uuid4(),
                    course_id=job.course_id,
                    parent_id=root.id,
                    title=title,
                    level=1,
                    order_index=i,
                    content=slide_content,
                    source_file=source_file,
                    source_type=job.source_type,
                )
                nodes.append(child)
            logger.info("PPT split into %d slide nodes for %s", len(slide_chunks), source_label)
        else:
            nodes = _markdown_to_tree(
                markdown=job.extracted_markdown,
                course_id=job.course_id,
                source_file=source_label,
            )
        for node in nodes:
            # Normalize source metadata to the ingestion source (file/url).
            node.source_type = job.source_type
            node.source_file = source_file
            node.content_category = category
            db.add(node)
        await db.flush()  # Assign IDs before indexing

        result["content_tree"] = len(nodes)

        # Queue auto-generation of learning content (notes, practice, flashcards)
        # Uses its own DB session to avoid sharing the caller's session across tasks.
        if nodes and job.course_id:
            from services.ingestion.auto_generation import _auto_generate_learning_content
            from database import async_session as async_session_factory
            import asyncio as _asyncio_dispatch

            async def _safe_auto_generate(course_id, user_id, node_data):
                """Run auto-generation with an independent DB session."""
                # Brief yield so the caller's transaction has time to commit
                # before we try to reference content_node_id FKs from a new session.
                await _asyncio_dispatch.sleep(1)
                try:
                    async with async_session_factory() as bg_db:
                        await _auto_generate_learning_content(bg_db, course_id, user_id, node_data)
                        await bg_db.commit()
                except (
                    sa.exc.SQLAlchemyError,
                    ConnectionError,
                    TimeoutError,
                    RuntimeError,
                    ValueError,
                    OSError,
                ):
                    logger.exception("Background auto-generation failed")

            from services.agent.background_runtime import track_background_task
            track_background_task(_asyncio_dispatch.create_task(
                _safe_auto_generate(job.course_id, job.user_id, nodes)
            ))

    elif category == "assignment":
        # Extract assignment info
        from services.ingestion.content_trimmer import trim_for_llm

        assignment = Assignment(
            course_id=job.course_id,
            title=job.original_filename or "Assignment",
            description=trim_for_llm(job.extracted_markdown, max_tokens=2000) if job.extracted_markdown else None,
            assignment_type="homework",
            source_ingestion_id=job.id,
        )
        db.add(assignment)
        result["assignments"] = 1

    elif category == "exam_schedule":
        from services.ingestion.content_trimmer import trim_for_llm

        assignment = Assignment(
            course_id=job.course_id,
            title=job.original_filename or "Exam",
            description=trim_for_llm(job.extracted_markdown, max_tokens=2000) if job.extracted_markdown else None,
            assignment_type="exam",
            source_ingestion_id=job.id,
        )
        db.add(assignment)
        result["assignments"] = 1

    # ── Cold-start layout (first document only) ──
    try:
        from models.course import Course
        from services.block_decision.cold_start import compute_cold_start_layout

        course_result = await db.execute(
            select(Course).where(Course.id == job.course_id)
        )
        course = course_result.scalar_one_or_none()
        if course:
            existing_meta = course.metadata_ or {}
            if not existing_meta.get("spaceLayout"):
                # Count LOOM concepts if available
                loom_count = 0
                try:
                    from models.progress import LearningProgress
                    count_result = await db.execute(
                        sa.select(sa.func.count(LearningProgress.id)).where(
                            LearningProgress.course_id == job.course_id
                        )
                    )
                    loom_count = count_result.scalar() or 0
                except (sa.exc.SQLAlchemyError, ImportError) as exc:
                    logger.debug("Could not count LOOM nodes for layout: %s", exc)
                cold_layout = compute_cold_start_layout(category, loom_count)
                course.metadata_ = {**existing_meta, "spaceLayout": cold_layout}
                result["cold_start_layout"] = True
    except (sa.exc.SQLAlchemyError, ImportError, ValueError) as e:
        logger.debug("Cold-start layout skipped: %s", e)

    # ── Automatic deadline extraction (all categories) ──
    if job.course_id and job.extracted_markdown:
        try:
            from services.ingestion.deadline_extractor import extract_and_create_deadlines
            canvas_assignments = getattr(job, "_canvas_assignments_data", None)
            deadline_count = await extract_and_create_deadlines(
                db=db,
                course_id=job.course_id,
                content=job.extracted_markdown,
                source_ingestion_id=job.id,
                canvas_assignments=canvas_assignments,
            )
            if deadline_count:
                result["deadlines_extracted"] = deadline_count
        except (sa.exc.SQLAlchemyError, ValueError, KeyError) as e:
            logger.warning("Deadline extraction failed (non-blocking): %s", e)
        except (RuntimeError, ConnectionError, TimeoutError):
            logger.exception("Deadline extraction unexpected error (non-blocking)")

    return result
