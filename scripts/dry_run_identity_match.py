"""Dry-run the content-node identity matcher against real data.

Reads a *copy* of a database (never the live one), rebuilds the tree from the
stored Markdown with the same parser production uses, and reports how the
matcher behaves in five scenarios:

    A  re-push unchanged      (idempotent sync — must be 100% match)
    B  real historical update (the older stored Markdown -> the newest one)
    C  one heading renamed
    D  one section deleted
    E  one section moved to the end

Nothing is written to the database. Output is a Markdown report.

Usage (from the repository root):

    apps/api/.venv/Scripts/python.exe scripts/dry_run_identity_match.py \
        --db C:\\path\\to\\data-copy.db \
        --out docs/plans/identity-dry-run-2026-12-11.md
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
API = REPO / "apps" / "api"
if str(API) not in sys.path:
    sys.path.insert(0, str(API))

from services.ingestion.identity_match import (  # noqa: E402
    AUTO_APPLY_CONFIDENCE,
    MatchNode,
    MatchOutcome,
    match_nodes,
)
from services.parser.pdf import _markdown_to_tree  # noqa: E402


def load_nodes(connection: sqlite3.Connection, course_id: str) -> list[MatchNode]:
    rows = connection.execute(
        "SELECT id, parent_id, title, content, level, order_index "
        "FROM course_content_tree WHERE course_id = ? ORDER BY level, order_index",
        (course_id,),
    ).fetchall()
    return [
        MatchNode(
            key=f"db:{row[0]}",
            title=row[2] or "",
            content=row[3],
            level=row[4] or 0,
            order=row[5] or 0,
            parent_key=f"db:{row[1]}" if row[1] else None,
        )
        for row in rows
    ]


def parse_markdown(markdown: str, course_id: str, source_file: str) -> list[MatchNode]:
    nodes = _markdown_to_tree(
        markdown=markdown, course_id=uuid.UUID(course_id), source_file=source_file
    )
    return [
        MatchNode(
            key=str(node.id),
            title=node.title or "",
            content=node.content,
            level=node.level or 0,
            order=node.order_index or 0,
            parent_key=str(node.parent_id) if node.parent_id else None,
        )
        for node in nodes
    ]


def headings(markdown: str) -> list[re.Match]:
    return [
        match
        for match in re.finditer(r"^(#{1,6})\s+(.+)$", markdown, flags=re.MULTILINE)
    ]


def section_span(markdown: str, index: int) -> tuple[int, int] | None:
    """Character span of the section starting at the index-th heading."""
    found = headings(markdown)
    if index >= len(found):
        return None
    start = found[index].start()
    level = len(found[index].group(1))
    for later in found[index + 1 :]:
        if len(later.group(1)) <= level:
            return start, later.start()
    return start, len(markdown)


def rename_first_section(markdown: str) -> tuple[str, str]:
    found = headings(markdown)
    if not found:
        return markdown, "(no headings)"
    target = found[-1]
    old = target.group(0)
    new = re.sub(r"(#+\s+)(.+)", r"\1" + r"\2（已改名）", old)
    return markdown[: target.start()] + new + markdown[target.end() :], old


def delete_last_section(markdown: str) -> tuple[str, str]:
    found = headings(markdown)
    if not found:
        return markdown, "(no headings)"
    span = section_span(markdown, len(found) - 1)
    if span is None:
        return markdown, "(no headings)"
    start, end = span
    return markdown[:start] + markdown[end:], found[-1].group(0)


def move_last_section_to_top(markdown: str) -> tuple[str, str]:
    found = headings(markdown)
    if len(found) < 2:
        return markdown, "(not enough headings)"
    span = section_span(markdown, len(found) - 1)
    if span is None:
        return markdown, "(no headings)"
    start, end = span
    block = markdown[start:end]
    rest = markdown[:start] + markdown[end:]
    return block + "\n" + rest, found[-1].group(0)


def summarise(name: str, outcome: MatchOutcome, old_count: int, new_count: int) -> dict:
    low = outcome.low_confidence()
    auto = [c for c in outcome.confidence.values() if c >= AUTO_APPLY_CONFIDENCE]
    return {
        "scenario": name,
        "old_nodes": old_count,
        "new_nodes": new_count,
        "matched": outcome.matched_count,
        "matched_full": sum(1 for value in outcome.confidence.values() if value >= 0.999),
        "auto_apply": len(auto),
        "low_confidence": len(low),
        "unmatched_old": len(outcome.unmatched_old),
        "unmatched_new": len(outcome.unmatched_new),
        "needs_review": outcome.needs_review(),
        "min_confidence": min(outcome.confidence.values()) if outcome.confidence else None,
    }


def detail_rows(old: list[MatchNode], new: list[MatchNode], outcome: MatchOutcome) -> list[str]:
    by_key = {node.key: node for node in new}
    rows = [
        "| 旧标题 | 新标题 | 置信度 | 依据 |",
        "|---|---|---|---|",
    ]
    for old_key, new_key in outcome.mapping.items():
        confidence = outcome.confidence[old_key]
        if confidence >= 0.999:
            continue
        old_title = next((n.title for n in old if n.key == old_key), old_key)
        new_title = by_key[new_key].title if new_key in by_key else new_key
        rows.append(
            f"| {old_title} | {new_title} | {confidence:.2f} | {outcome.strategy[old_key]} |"
        )
    if len(rows) == 2:
        rows.append("| （全部 1.00，无低置信项） | | | |")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, help="path to a *copy* of the database")
    parser.add_argument("--course-id", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)

    course_id = args.course_id
    if not course_id:
        row = connection.execute(
            "SELECT course_id, count(*) AS n FROM course_content_tree "
            "GROUP BY course_id ORDER BY n DESC LIMIT 1"
        ).fetchone()
        if not row:
            print("no content nodes in this database", file=sys.stderr)
            return 2
        course_id = row[0]

    source_file = connection.execute(
        "SELECT coalesce(source_file, '') FROM course_content_tree "
        "WHERE course_id = ? AND source_file IS NOT NULL LIMIT 1",
        (course_id,),
    ).fetchone()
    source_file = source_file[0] if source_file else "unknown.md"

    old_nodes = load_nodes(connection, course_id)
    jobs = connection.execute(
        "SELECT id, original_filename, length(extracted_markdown), extracted_markdown "
        "FROM ingestion_jobs WHERE coalesce(extracted_markdown, '') <> '' "
        "AND course_id = ? ORDER BY created_at DESC",
        (course_id,),
    ).fetchall()
    connection.close()

    if not jobs:
        print("no stored Markdown for this course", file=sys.stderr)
        return 2

    newest = jobs[0]
    oldest = jobs[-1]
    v_new = newest[3]
    v_old = oldest[3]

    scenarios: list[tuple[str, list[MatchNode], list[MatchNode], MatchOutcome]] = []

    # A: re-push the newest Markdown unchanged — must match everything.
    new_a = parse_markdown(v_new, course_id, source_file)
    scenarios.append(("A 原样重推（幂等）", old_nodes, new_a, match_nodes(old_nodes, new_a)))

    # B: the real historical update, v_old -> v_new.
    old_b = parse_markdown(v_old, course_id, source_file)
    new_b = parse_markdown(v_new, course_id, source_file)
    scenarios.append((f"B 历史更新 v1→v2", old_b, new_b, match_nodes(old_b, new_b)))

    # C-E: perturbations of the newest Markdown against the current tree.
    for name, transform in (
        ("C 改一个标题", rename_first_section),
        ("D 删一个章节", delete_last_section),
        ("E 移一个章节", move_last_section_to_top),
    ):
        mutated, note = transform(v_new)
        new_nodes = parse_markdown(mutated, course_id, source_file)
        scenarios.append(
            (f"{name}（{note.strip()[:40]}）", old_nodes, new_nodes, match_nodes(old_nodes, new_nodes))
        )

    lines = [
        "# 身份匹配 dry-run 报告",
        "",
        f"- 数据库副本：`{db_path.name}`（只读）",
        f"- 课程：`{course_id}`　源文件：`{source_file}`",
        f"- 当前内容树节点：**{len(old_nodes)}**",
        f"- 存储的 Markdown：{len(jobs)} 份，最新 {newest[2]} 字符 / 最早 {oldest[2]} 字符",
        f"- 自动应用阈值：置信度 ≥ {AUTO_APPLY_CONFIDENCE}",
        "",
        "## 场景总览",
        "",
        "| 场景 | 旧节点 | 新节点 | 匹配 | 1.00 全置信 | ≥0.85 可自动应用 | <0.85 需人工 | 未匹配旧 | 未匹配新 | 需复核 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    payload = []
    for name, old_set, new_set, outcome in scenarios:
        summary = summarise(name, outcome, len(old_set), len(new_set))
        payload.append(summary)
        lines.append(
            f"| {name} | {summary['old_nodes']} | {summary['new_nodes']} | "
            f"{summary['matched']} | {summary['matched_full']} | {summary['auto_apply']} | "
            f"{summary['low_confidence']} | {summary['unmatched_old']} | "
            f"{summary['unmatched_new']} | {'是' if summary['needs_review'] else '否'} |"
        )

    lines += ["", "## 低置信明细（非 1.00 的匹配）", ""]
    for name, old_set, new_set, outcome in scenarios:
        lines += [f"### {name}", ""]
        lines += detail_rows(old_set, new_set, outcome)
        if outcome.unmatched_old:
            titles = [next((n.title for n in old_set if n.key == k), k) for k in outcome.unmatched_old]
            lines += ["", "未匹配旧节点：" + "、".join(f"`{t}`" for t in titles[:8])]
        if outcome.unmatched_new:
            by_key = {n.key: n for n in new_set}
            titles = [by_key[k].title for k in outcome.unmatched_new if k in by_key]
            lines += ["", "未匹配新节点：" + "、".join(f"`{t}`" for t in titles[:8])]
        lines.append("")

    report = "\n".join(lines)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report + "\n", encoding="utf-8")
        out_path.with_suffix(".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"report written: {out_path}")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
