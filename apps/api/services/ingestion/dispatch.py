"""Step 6: Dispatch extracted content to appropriate business tables.

Routes classified content into content_tree, assignments, or exam records,
then triggers deadline extraction and auto-generation of learning content.
"""

from datetime import datetime, timezone
import logging
import re
import uuid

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


class SyncGateBlockedError(Exception):
    """同步门禁拦截异常（未带 force 时存在高风险变更，携带完整评估结论供 409 返回）。"""

    def __init__(self, verdict) -> None:
        self.verdict = verdict
        super().__init__(f"Sync blocked by identity gate ({len(verdict.blockers)} blocker(s))")


async def apply_identity_upsert(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
    source_type: str,
    content_category: str | None,
    new_nodes: list,
    archive_old_problems: bool = False,
    dry_run: bool = False,
    force: bool = False,
    record_run: bool = True,
    exclude_run_id: uuid.UUID | None = None,
) -> dict:
    """基于确定性身份匹配执行内容树原地 Upsert、软退役与同步审计（M1a）。

    - 匹配到的旧节点原地更新，保留原 ``id`` 与 ``identity_key``，题目/闪卡/知识节点/进度绑定无损保持；
    - 标题或正文指纹变化时重置 ``embedding`` 与 ``search_vector``，避免向量索引陈旧；
    - 未匹配旧节点执行软退役（写 ``retired_at``），绝不硬删除以规避 SQLite ON DELETE CASCADE 销毁进度；
    - 采用两阶段写库（先插新节点并 flush，再统一回填 parent_id 与更新旧节点），兼容 ``PRAGMA foreign_keys=ON``。
    """
    from models.content import ContentSourceAlias, CourseContentTree
    from models.practice import PracticeProblem
    from services.ingestion.identity_match import (
        content_fingerprint,
        new_identity_key,
        stamp_node_identities,
    )
    from services.ingestion.sync_gate import evaluate_markdown_sync, record_sync_run

    verdict = await evaluate_markdown_sync(
        db,
        course_id=course_id,
        source_file=source_file,
        new_nodes=new_nodes,
    )

    if dry_run:
        run = (
            await record_sync_run(
                db,
                course_id=course_id,
                source_file=source_file,
                status="dry_run",
                force=force,
                verdict=verdict,
            )
            if record_run
            else None
        )
        return {
            "status": "dry_run",
            "verdict": verdict,
            "sync_run_id": str(run.id) if run is not None else None,
            "nodes": [],
            "nodes_created": 0,
            "nodes_inserted": 0,
            "nodes_updated": 0,
            "nodes_retired": 0,
            "nodes_replaced": len(verdict.old_rows_by_id),
            "archived_problems": 0,
            "relinked_problems": 0,
            "relinked_flashcards": 0,
            "relinked_progress": 0,
        }

    if verdict.blocked and not force:
        raise SyncGateBlockedError(verdict)

    new_by_key = {str(node.id): node for node in new_nodes}
    temp_parent_by_new_key = {
        str(node.id): (str(node.parent_id) if node.parent_id is not None else None)
        for node in new_nodes
    }
    new_key_to_old_key = {
        new_key: old_key for old_key, new_key in verdict.outcome.mapping.items()
    }
    new_key_to_final_id: dict[str, uuid.UUID] = {}
    for node in new_nodes:
        nk = str(node.id)
        if nk in new_key_to_old_key:
            new_key_to_final_id[nk] = verdict.old_rows_by_id[new_key_to_old_key[nk]].id
        else:
            new_key_to_final_id[nk] = node.id

    # 阶段 A：先插入全部新增节点（parent_id=None）并 flush，确保所有新父节点 ID 已入库
    inserted_nodes: list[tuple[str, CourseContentTree]] = []
    for node in new_nodes:
        nk = str(node.id)
        if nk in new_key_to_old_key:
            continue
        node.parent_id = None
        node.source_type = source_type
        node.source_file = source_file
        node.content_category = content_category
        node.retired_at = None
        stamp_node_identities([node])
        db.add(node)
        inserted_nodes.append((nk, node))
    await db.flush()

    # 阶段 B：回填新节点父指针、原地更新匹配旧节点、软退役未匹配旧节点
    for nk, node in inserted_nodes:
        tp = temp_parent_by_new_key.get(nk)
        node.parent_id = new_key_to_final_id.get(tp) if tp else None

    nodes_updated = 0
    for old_key, new_key in verdict.outcome.mapping.items():
        old_row = verdict.old_rows_by_id[old_key]
        new_node = new_by_key[new_key]
        new_sha = content_fingerprint(new_node.content)
        content_changed = (old_row.title != new_node.title) or (old_row.content_sha != new_sha)

        old_row.title = new_node.title
        old_row.content = new_node.content
        old_row.level = new_node.level
        old_row.order_index = new_node.order_index
        tp = temp_parent_by_new_key.get(new_key)
        old_row.parent_id = new_key_to_final_id.get(tp) if tp else None
        old_row.source_file = source_file
        old_row.source_type = source_type
        old_row.content_category = content_category
        old_row.content_sha = new_sha
        old_row.retired_at = None
        if not old_row.identity_key:
            old_row.identity_key = new_identity_key()
        if new_node.metadata_ is not None:
            old_row.metadata_ = {**(old_row.metadata_ or {}), **new_node.metadata_}
        if content_changed:
            old_row.embedding = None
            old_row.search_vector = None
        nodes_updated += 1

    now_utc = datetime.now(timezone.utc)
    nodes_retired = 0
    for old_key in verdict.outcome.unmatched_old:
        old_row = verdict.old_rows_by_id.get(old_key)
        if old_row is not None:
            old_row.retired_at = now_utc
            nodes_retired += 1

    # 若显式 force=True 放行了局部跨源父子分裂，将留守在旧源的孤儿子节点提升为根节点，防止跨源悬空指针
    orphan_child_ids: list[uuid.UUID] = []
    for blocker in verdict.blockers:
        if blocker.get("reason") == "cross-source-split-children":
            for cid_str in blocker.get("remaining_children") or []:
                try:
                    orphan_child_ids.append(uuid.UUID(cid_str))
                except ValueError:
                    continue
    if orphan_child_ids:
        await db.execute(
            CourseContentTree.__table__.update()
            .where(CourseContentTree.id.in_(orphan_child_ids))
            .values(parent_id=None)
        )

    # 显式归档旧题：严格保留 not locked and source != "imported" 原题保护铁律
    archived_problems = 0
    old_uuids = [row.id for row in verdict.old_rows_by_id.values()]
    if archive_old_problems and old_uuids:
        prob_rows = (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.content_node_id.in_(old_uuids),
                    PracticeProblem.is_archived.is_(False),
                )
            )
        ).scalars().all()
        for prob in prob_rows:
            if prob.locked or prob.source == "imported":
                continue
            prob.is_archived = True
            prob.content_node_id = None
            archived_problems += 1

    run = (
        await record_sync_run(
            db,
            course_id=course_id,
            source_file=source_file,
            status="applied",
            force=force,
            verdict=verdict,
            supersede_previous_blocked=True,
            exclude_run_id=exclude_run_id,
        )
        if record_run
        else None
    )

    # 跨源别名表 append-only 记录
    alias_pairs = sorted(
        {
            (move["old_source_file"], move["new_source_file"])
            for move in verdict.cross_source_moves
            if move.get("old_source_file") and move["old_source_file"] != move.get("new_source_file")
        }
    )
    for old_src, new_src in alias_pairs:
        db.add(
            ContentSourceAlias(
                id=uuid.uuid4(),
                course_id=course_id,
                old_source_file=old_src,
                new_source_file=new_src,
                run_id=run.id if run is not None else None,
            )
        )

    await db.flush()

    final_nodes = [
        verdict.old_rows_by_id[new_key_to_old_key[str(node.id)]]
        if str(node.id) in new_key_to_old_key
        else node
        for node in new_nodes
    ]
    return {
        "status": "ok",
        "verdict": verdict,
        "sync_run_id": str(run.id) if run is not None else None,
        "nodes": final_nodes,
        "nodes_created": len(final_nodes),
        "nodes_inserted": len(inserted_nodes),
        "nodes_updated": nodes_updated,
        "nodes_retired": nodes_retired,
        "nodes_replaced": len(verdict.old_rows_by_id),
        "archived_problems": archived_problems,
        "relinked_problems": 0,
        "relinked_flashcards": 0,
        "relinked_progress": 0,
    }


async def replace_markdown_content_nodes(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_file: str,
    normalized_content: str,
    archive_old_problems: bool = False,
    dry_run: bool = False,
    force: bool = False,
    exclude_run_id: uuid.UUID | None = None,
) -> dict:
    """按 (course_id, source_file) 执行 Markdown 内容树身份稳定 Upsert（支持 dry_run 与 409 门禁）。"""
    from models.content import CourseContentTree
    from services.parser.pdf import _markdown_to_tree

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

    return await apply_identity_upsert(
        db,
        course_id=course_id,
        source_file=source_file,
        source_type="markdown",
        content_category="notes",
        new_nodes=nodes,
        archive_old_problems=archive_old_problems,
        dry_run=dry_run,
        force=force,
        record_run=True,
        exclude_run_id=exclude_run_id,
    )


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
            raw_nodes = [root]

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
                raw_nodes.append(child)
            logger.info("PPT split into %d slide nodes for %s", len(slide_chunks), source_label)
        else:
            raw_nodes = _markdown_to_tree(
                markdown=job.extracted_markdown,
                course_id=job.course_id,
                source_file=source_label,
            )

        upsert_res = await apply_identity_upsert(
            db,
            course_id=job.course_id,
            source_file=source_file,
            source_type=job.source_type,
            content_category=category,
            new_nodes=raw_nodes,
            archive_old_problems=False,
            dry_run=False,
            force=True,
            record_run=True,
        )
        nodes = upsert_res["nodes"]
        if upsert_res["nodes_retired"]:
            logger.info(
                "Identity upsert retired %d unmatched nodes for source %s",
                upsert_res["nodes_retired"],
                source_label,
            )

        result["content_tree"] = len(nodes)

        # Queue auto-generation of learning content (notes, practice, flashcards)
        # Uses its own DB session to avoid sharing the caller's session across tasks.
        if nodes and job.course_id:
            from services.ingestion.auto_generation import _auto_generate_learning_content
            from database import async_session as async_session_factory
            import asyncio as _asyncio_dispatch

            async def _safe_auto_generate(course_id, user_id, node_data):
                """Run auto-generation with an independent DB session and per-user LLM context."""
                from libs.exceptions import LLMUnavailableError
                from services.llm.context import bind_user_llm_context_by_id

                # Brief yield so the caller's transaction has time to commit
                # before we try to reference content_node_id FKs from a new session.
                await _asyncio_dispatch.sleep(1)
                try:
                    async with bind_user_llm_context_by_id(
                        async_session_factory,
                        user_id,
                        course_id=course_id,
                        call_source="ingestion_auto_generate",
                    ) as llm_ctx:
                        if llm_ctx.credential_source == "none":
                            logger.debug("Skipping ingestion auto-generation: user %s has no AI access", user_id)
                            return
                        async with async_session_factory() as bg_db:
                            await _auto_generate_learning_content(bg_db, course_id, user_id, node_data)
                            await bg_db.commit()
                except LLMUnavailableError:
                    logger.debug("Background auto-generation skipped: LLM unavailable for user %s", user_id)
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
        except Exception as e:
            from libs.exceptions import LLMUnavailableError

            if isinstance(e, LLMUnavailableError):
                logger.debug("Deadline extraction LLM tier skipped: %s", e.message)
            else:
                raise

    return result
