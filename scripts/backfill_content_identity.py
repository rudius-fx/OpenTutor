#!/usr/bin/env python3
"""幂等回填 course_content_tree 的 identity_key 与 content_sha，并提供 0-NULL 发布门禁校验（M1a §8.5）。

用法：
    python scripts/backfill_content_identity.py --db /path/to/data.db --dry-run
    python scripts/backfill_content_identity.py --db /path/to/data.db
    python scripts/backfill_content_identity.py --db /path/to/data.db --verify-only
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_DIR = REPO_ROOT / "apps" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from services.ingestion.identity_match import content_fingerprint, new_identity_key  # noqa: E402


def inspect_identity_state(conn: sqlite3.Connection) -> dict:
    """只读统计当前数据库的身份列状态。"""
    total_rows = conn.execute("SELECT COUNT(*) FROM course_content_tree").fetchone()[0]
    active_rows = conn.execute(
        "SELECT COUNT(*) FROM course_content_tree WHERE retired_at IS NULL"
    ).fetchone()[0]
    retired_rows = total_rows - active_rows
    null_identity_key = conn.execute(
        "SELECT COUNT(*) FROM course_content_tree WHERE identity_key IS NULL OR identity_key = ''"
    ).fetchone()[0]
    null_content_sha = conn.execute(
        "SELECT COUNT(*) FROM course_content_tree WHERE content_sha IS NULL"
    ).fetchone()[0]
    duplicate_identity_keys = conn.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT course_id, identity_key
            FROM course_content_tree
            WHERE identity_key IS NOT NULL AND identity_key != ''
            GROUP BY course_id, identity_key
            HAVING COUNT(*) > 1
        )
        """
    ).fetchone()[0]
    duplicate_active_titles = conn.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT course_id, title
            FROM course_content_tree
            WHERE retired_at IS NULL
            GROUP BY course_id, title
            HAVING COUNT(*) > 1
        )
        """
    ).fetchone()[0]

    return {
        "total_rows": int(total_rows),
        "active_rows": int(active_rows),
        "retired_rows": int(retired_rows),
        "null_identity_key": int(null_identity_key),
        "null_content_sha": int(null_content_sha),
        "duplicate_identity_keys": int(duplicate_identity_keys),
        "duplicate_active_titles": int(duplicate_active_titles),
    }


def backfill_database(db_path: Path, *, dry_run: bool = False, verify_only: bool = False) -> tuple[dict, int]:
    """执行只读预检、幂等回填或 0-NULL 校验，返回 ``(summary, exit_code)``。"""
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")

    conn = sqlite3.connect(str(db_path))
    try:
        before = inspect_identity_state(conn)
        updated_keys = 0
        updated_shas = 0

        if not dry_run and not verify_only:
            rows = conn.execute(
                "SELECT id, content, identity_key, content_sha FROM course_content_tree"
            ).fetchall()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for row_id, content, identity_key, content_sha in rows:
                    next_key = identity_key
                    next_sha = content_sha
                    changed = False
                    if not identity_key:
                        next_key = new_identity_key()
                        updated_keys += 1
                        changed = True
                    if content_sha is None:
                        next_sha = content_fingerprint(content)
                        updated_shas += 1
                        changed = True
                    if changed:
                        conn.execute(
                            "UPDATE course_content_tree SET identity_key = ?, content_sha = ? WHERE id = ?",
                            (next_key, next_sha, row_id),
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        after = inspect_identity_state(conn)
        passed = (
            after["null_identity_key"] == 0
            and after["null_content_sha"] == 0
            and after["duplicate_identity_keys"] == 0
        )
        summary = {
            "db": str(db_path),
            "mode": "verify_only" if verify_only else ("dry_run" if dry_run else "backfill"),
            "before": before,
            "updated_identity_keys": updated_keys,
            "updated_content_shas": updated_shas,
            "after": after,
            "zero_null_gate_passed": passed,
        }
        if verify_only:
            return summary, 0 if passed else 1
        if dry_run:
            return summary, 0
        return summary, 0 if passed else 1
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill and verify course_content_tree identity columns.")
    parser.add_argument("--db", required=True, type=Path, help="Path to SQLite database file.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect without writing.")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Exit non-zero if any identity_key/content_sha is NULL or duplicated.",
    )
    args = parser.parse_args(argv)
    summary, code = backfill_database(args.db, dry_run=args.dry_run, verify_only=args.verify_only)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
