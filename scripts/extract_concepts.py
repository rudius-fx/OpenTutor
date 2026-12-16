#!/usr/bin/env python3
"""M1b 离线增量概念抽取 CLI（支持 --dry-run 预览，绝不阻塞线上摄取事务）。

用法：
    python scripts/extract_concepts.py --all --dry-run
    python scripts/extract_concepts.py --course-id <UUID> --dry-run
    python scripts/extract_concepts.py --course-id <UUID> --max-nodes 10
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_DIR = REPO_ROOT / "apps" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from sqlalchemy import select  # noqa: E402

from database import async_session  # noqa: E402
from models.course import Course  # noqa: E402
from services.knowledge.concept_extractor import extract_course_concepts_incremental  # noqa: E402


async def _run(args: argparse.Namespace) -> int:
    results: list[dict] = []
    async with async_session() as db:
        if args.all:
            course_rows = (await db.execute(select(Course.id, Course.name))).all()
            targets = [(cid, name) for cid, name in course_rows]
        else:
            cid = uuid.UUID(args.course_id)
            course = await db.get(Course, cid)
            if course is None:
                print(json.dumps({"error": f"Course not found: {args.course_id}"}, ensure_ascii=False))
                return 1
            targets = [(course.id, course.name)]

        for cid, cname in targets:
            res = await extract_course_concepts_incremental(
                db,
                course_id=cid,
                dry_run=args.dry_run,
                force=args.force,
                max_nodes=args.max_nodes,
                max_concepts_per_node=args.max_concepts_per_node,
                max_concepts_per_run=args.max_concepts_per_run,
            )
            res["course_name"] = cname
            results.append(res)

        if not args.dry_run:
            await db.commit()

    print(json.dumps({"dry_run": args.dry_run, "courses": results}, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline incremental concept extraction CLI (M1b).")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--course-id", help="Target course UUID")
    group.add_argument("--all", action="store_true", help="Run across all courses")
    parser.add_argument("--dry-run", action="store_true", help="Preview extraction without writing DB")
    parser.add_argument("--force", action="store_true", help="Re-extract even if content_sha unchanged")
    parser.add_argument("--max-nodes", type=int, default=10, help="Max content nodes per course")
    parser.add_argument("--max-concepts-per-node", type=int, default=5, help="Max concepts per node")
    parser.add_argument("--max-concepts-per-run", type=int, default=30, help="Max new concepts per course run")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
