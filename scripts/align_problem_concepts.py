"""历史题目 → 课程规范概念名一次性对齐 CLI 脚本。

用法：
  python scripts/align_problem_concepts.py --course-id <uuid> --dry-run
  python scripts/align_problem_concepts.py --course-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
API_DIR = REPO_ROOT / "apps" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from database import async_session
from services.knowledge.problem_concept_aligner import align_course_problems_to_concepts


async def _main() -> int:
    parser = argparse.ArgumentParser(description="Align course practice problems to canonical KnowledgeNode names.")
    parser.add_argument("--course-id", required=True, type=str, help="Course UUID to align.")
    parser.add_argument("--dry-run", action="store_true", help="Preview mappings without committing.")
    parser.add_argument("--batch-size", type=int, default=20, help="Questions per LLM alignment batch.")
    args = parser.parse_args()

    cid = uuid.UUID(args.course_id)
    async with async_session() as db:
        report = await align_course_problems_to_concepts(
            db,
            course_id=cid,
            dry_run=args.dry_run,
            batch_size=args.batch_size,
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
