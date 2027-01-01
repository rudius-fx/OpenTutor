"""Transactional local-schema upgrades with a pre-upgrade SQLite backup.

Only known model tables are upgraded. Unsupported/custom table shapes fail
closed instead of discarding columns or inventing values for required fields.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.schema import CreateTable

from database import Base
import models  # noqa: F401  # 确保所有 ORM 模型已注册到 Base.metadata

# Schema revisions, oldest first. A database stamped with any *known* revision is
# still upgradeable — that is the whole point of a forward path. Only a revision
# we have never heard of fails closed, because that could be a newer build's
# schema and silently "upgrading" it would corrupt data.
REVISION_HISTORY = (
    "sqlite_20261029_01",
    "sqlite_20261211_01",
    "sqlite_20261216_01",
    "sqlite_20261216_02",
    "sqlite_20261217_01",
    "sqlite_20261217_02",
    "sqlite_20261219_01",
    "sqlite_20261222_01",
    "sqlite_20261222_02",
    "sqlite_20261222_03",
    "sqlite_20261222_04",
    "sqlite_20261222_05",
)
REVISION = "sqlite_20270101_01"
KNOWN_REVISIONS = (*REVISION_HISTORY, REVISION)
VERSION_TABLE = "opentutor_schema_version"


def is_supported_revision(revision: str | None) -> bool:
    """An unversioned (None) or known revision may be upgraded."""
    return revision is None or revision in KNOWN_REVISIONS


def _fk_key(columns, table, referred, ondelete):
    return (tuple(columns), table, tuple(referred), (ondelete or "NO ACTION").upper())


def _expected_fks(table):
    return {
        _fk_key(
            [e.parent.name for e in fk.elements],
            fk.referred_table.name,
            [e.column.name for e in fk.elements],
            fk.ondelete,
        )
        for fk in table.foreign_key_constraints
    }


def _actual_fks(inspector, name):
    return {
        _fk_key(
            fk["constrained_columns"],
            fk["referred_table"],
            fk["referred_columns"],
            fk.get("options", {}).get("ondelete"),
        )
        for fk in inspector.get_foreign_keys(name)
    }


def _normalise_where(where_expr) -> str | None:
    if where_expr is None:
        return None
    text = " ".join(str(where_expr).strip().split())
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return text.lower() or None


def schema_changes(connection):
    """Find missing tables/columns/indexes and outdated foreign-key rules."""
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    rebuild, indexes = [], []
    missing = set(Base.metadata.tables) - tables
    for table in Base.metadata.sorted_tables:
        if table.name in missing:
            continue
        columns = {c["name"] for c in inspector.get_columns(table.name)}
        expected_unique = {
            tuple(c.name for c in constraint.columns)
            for constraint in table.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        }
        actual_unique = {
            tuple(c["column_names"])
            for c in inspector.get_unique_constraints(table.name)
        }
        if (
            set(table.c.keys()) - columns
            or _expected_fks(table) != _actual_fks(inspector, table.name)
            or not expected_unique <= actual_unique
        ):
            rebuild.append(table.name)
        actual_indexes = {
            i["name"]: (
                tuple(i["column_names"]),
                bool(i["unique"]),
                _normalise_where((i.get("dialect_options") or {}).get("sqlite_where")),
            )
            for i in inspector.get_indexes(table.name)
        }
        for index in table.indexes:
            expected_where = _normalise_where(index.dialect_options.get("sqlite", {}).get("where"))
            expected = (tuple(c.name for c in index.columns), bool(index.unique), expected_where)
            if actual_indexes.get(index.name) != expected:
                indexes.append(index)
    return sorted(missing), rebuild, indexes


def current_revision(connection):
    exists_row = connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (VERSION_TABLE,),
    ).first()
    if exists_row is None:
        return None
    return connection.exec_driver_sql(f"SELECT revision FROM {VERSION_TABLE}").scalar()


def _backup(connection):
    database = connection.engine.url.database
    if (
        not database
        or database == ":memory:"
        or connection.engine.url.query.get("mode") == "memory"
    ):
        return None
    source = Path(database).resolve()
    directory = source.parent / "backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = (
        directory / f"{source.name}.pre-{REVISION}-{stamp}-{uuid.uuid4().hex[:8]}.db"
    )
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        # A separate reader can back up WAL state while our BEGIN IMMEDIATE
        # prevents concurrent writers. Backing up the writer itself deadlocks.
        with (
            closing(sqlite3.connect(source)) as reader,
            closing(sqlite3.connect(destination)) as target,
        ):
            reader.backup(target)
    except BaseException:
        # Drop a partial backup on every failure, including cancellation and
        # KeyboardInterrupt, then re-raise the original error.
        destination.unlink(missing_ok=True)
        raise
    return str(destination)


def _rebuild(connection, table):
    inspector = sa.inspect(connection)
    columns = {c["name"] for c in inspector.get_columns(table.name)}
    extra = columns - set(table.c.keys())
    if extra:
        raise RuntimeError(
            f"Cannot automatically upgrade {table.name}: custom columns {sorted(extra)}"
        )
    expected_unique = {
        tuple(c.name for c in x.columns)
        for x in table.constraints
        if isinstance(x, sa.UniqueConstraint)
    }
    if any(
        tuple(x["column_names"]) not in expected_unique
        for x in inspector.get_unique_constraints(table.name)
    ):
        raise RuntimeError(
            f"Cannot automatically upgrade custom unique constraints on {table.name}"
        )
    expected_checks = {
        str(x.sqltext) for x in table.constraints if isinstance(x, sa.CheckConstraint)
    }
    if any(
        x["sqltext"] not in expected_checks
        for x in inspector.get_check_constraints(table.name)
    ):
        raise RuntimeError(
            f"Cannot automatically upgrade custom check constraints on {table.name}"
        )
    expected_fk_columns = {x[:3] for x in _expected_fks(table)}
    if any(
        x[:3] not in expected_fk_columns for x in _actual_fks(inspector, table.name)
    ):
        raise RuntimeError(
            f"Cannot automatically upgrade custom foreign keys on {table.name}"
        )

    quote = connection.dialect.identifier_preparer.quote
    if table.name == "user_preferences" and "updated_at" in columns:
        # Keep the newest row for each identity before the generated-column
        # unique key is applied. SQLite UNIQUE treats NULLs as distinct, so
        # the old FOR UPDATE path could already have stored duplicates.
        connection.exec_driver_sql(
            "DELETE FROM user_preferences WHERE rowid IN ("
            "SELECT rowid FROM ("
            "SELECT rowid, ROW_NUMBER() OVER ("
            "PARTITION BY user_id, dimension, scope, "
            "COALESCE(course_id, ''), COALESCE(scene_type, '') "
            "ORDER BY updated_at DESC, rowid DESC) AS rn "
            "FROM user_preferences) WHERE rn > 1)"
        )
    has_rows = (
        connection.exec_driver_sql(f"SELECT 1 FROM {quote(table.name)} LIMIT 1").first()
        is not None
    )
    names, values = [], []
    for column in table.c:
        if column.computed is not None:
            # SQLite fills GENERATED ALWAYS columns. Copying a value into
            # them is rejected, and a scalar default would collapse course ids.
            continue
        if column.name in columns:
            names.append(quote(column.name))
            values.append(quote(column.name))
        elif column.default is not None and column.default.is_scalar:
            names.append(quote(column.name))
            values.append(
                str(
                    sa.literal(column.default.arg, type_=column.type).compile(
                        dialect=connection.dialect,
                        compile_kwargs={"literal_binds": True},
                    )
                )
            )
        elif has_rows and not column.nullable and column.server_default is None:
            raise RuntimeError(
                f"Cannot backfill required column {table.name}.{column.name}; "
                "original data retained"
            )

    # Preserve user-defined indexes and triggers when copying known tables.
    extras = connection.execute(
        sa.text(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE tbl_name=:table AND type IN ('index','trigger') AND sql IS NOT NULL"
        ),
        {"table": table.name},
    ).all()
    metadata = sa.MetaData()
    for source in Base.metadata.tables.values():
        source.to_metadata(metadata)
    temporary = table.to_metadata(
        metadata, name=f"_opentutor_upgrade_{uuid.uuid4().hex}"
    )
    connection.execute(CreateTable(temporary))
    if has_rows:
        connection.exec_driver_sql(
            f"INSERT INTO {quote(temporary.name)} ({', '.join(names)}) "
            f"SELECT {', '.join(values)} FROM {quote(table.name)}"
        )
    connection.exec_driver_sql(f"DROP TABLE {quote(table.name)}")
    connection.exec_driver_sql(
        f"ALTER TABLE {quote(temporary.name)} RENAME TO {quote(table.name)}"
    )
    expected_index_names = {index.name for index in table.indexes}
    for kind, name, sql in extras:
        if kind == "trigger" or name not in expected_index_names:
            connection.exec_driver_sql(sql)
    for index in table.indexes:
        index.create(connection, checkfirst=True)


def _dedupe_learning_progress(connection):
    """Drop duplicate progress rows before the per-node unique constraint.

    SQLite rebuilds the table by copying every row. Two rows with the same
    (user, course, content node) would abort that copy and roll the upgrade
    back. NULL content_node_id values compare equal in GROUP BY, so course-level
    duplicates collapse too.
    """
    inspector = sa.inspect(connection)
    if "learning_progress" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("learning_progress")}
    if not {"user_id", "course_id", "content_node_id"} <= columns:
        return
    connection.exec_driver_sql(
        """
        DELETE FROM learning_progress
        WHERE rowid NOT IN (
            SELECT keep_rowid FROM (
                SELECT MIN(rowid) AS keep_rowid
                FROM learning_progress
                GROUP BY user_id, course_id, content_node_id
            )
        )
        """
    )


_INGESTION_HASH_DEDUPE = sa.text(
    """
    UPDATE ingestion_jobs
    SET content_hash = NULL
    WHERE id IN (
        SELECT id FROM (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY user_id, course_id, content_hash
                       ORDER BY CASE
                           WHEN status IN ('completed', 'embedding') THEN 0
                           ELSE 1
                       END,
                       created_at ASC,
                       id ASC
                   ) AS rn
            FROM ingestion_jobs
            WHERE content_hash IS NOT NULL
              AND course_id IS NOT NULL
        ) ranked
        WHERE rn > 1
    )
    """
)


def release_duplicate_ingestion_hashes(connection) -> None:
    """Keep one hash per (user, course) before the unique constraint is applied.

    Completed and embedding rows win over failed ones. Extra hashes are
    cleared rather than deleting jobs, which other tables still reference.
    NULL course_id and NULL content_hash are left alone: the unique constraint
    treats those NULLs as distinct.
    """
    inspector = sa.inspect(connection)
    if "ingestion_jobs" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("ingestion_jobs")}
    needed = {"id", "user_id", "course_id", "content_hash", "status", "created_at"}
    if not needed <= columns:
        return
    connection.execute(_INGESTION_HASH_DEDUPE)


def _norm_uuid(raw) -> str | None:
    if raw is None:
        return None
    try:
        return str(uuid.UUID(str(raw).strip()))
    except (ValueError, TypeError, AttributeError):
        return None


def _format_sqlite_utc(raw: str | datetime | None) -> str | None:
    """将 ISO 字符串或 datetime 统一为 SQLAlchemy SQLite DateTime(timezone=True) 的空格 UTC 格式。"""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        # 避免 naive datetime 按宿主时区偏移
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _parse_json_dict(raw) -> dict | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            return None
    return None


def _backfill_v0420_multi_user(connection) -> None:
    """幂等回填 v0.42.0 多用户角色、课程可见性、闪卡 FSRS 与题目暂停复习状态。"""
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    now_str = _format_sqlite_utc(datetime.now(timezone.utc))

    # 1. users.role 回填：访客标 guest；若尚无 admin，将已有带密码非访客（或唯一本地非访客）升为 admin
    if "users" in tables:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if {"id", "email", "hashed_password", "role"} <= user_cols:
            connection.execute(
                sa.text(
                    "UPDATE users SET role = 'guest' "
                    "WHERE LOWER(COALESCE(email, '')) = 'guest@opentutor.local' AND role != 'guest'"
                )
            )
            admin_count = int(
                connection.execute(
                    sa.text(
                        "SELECT COUNT(*) FROM users "
                        "WHERE role = 'admin' AND LOWER(COALESCE(email, '')) != 'guest@opentutor.local'"
                    )
                ).scalar_one()
            )
            if admin_count == 0:
                pw_users = connection.execute(
                    sa.text(
                        "SELECT id FROM users "
                        "WHERE hashed_password IS NOT NULL "
                        "AND LOWER(COALESCE(email, '')) != 'guest@opentutor.local'"
                    )
                ).fetchall()
                if pw_users:
                    connection.execute(
                        sa.text(
                            "UPDATE users SET role = 'admin' "
                            "WHERE hashed_password IS NOT NULL "
                            "AND LOWER(COALESCE(email, '')) != 'guest@opentutor.local'"
                        )
                    )
                else:
                    local_users = connection.execute(
                        sa.text(
                            "SELECT id FROM users "
                            "WHERE LOWER(COALESCE(email, '')) != 'guest@opentutor.local'"
                        )
                    ).fetchall()
                    if len(local_users) == 1:
                        connection.execute(
                            sa.text("UPDATE users SET role = 'admin' WHERE id = :uid"),
                            {"uid": local_users[0][0]},
                        )

    # 2. courses.visibility 回填：旧 guest_accessible=true → guest_public
    if "courses" in tables:
        course_cols = {c["name"] for c in inspector.get_columns("courses")}
        if {"id", "visibility", "metadata"} <= course_cols:
            rows = connection.execute(
                sa.text("SELECT id, visibility, metadata FROM courses WHERE visibility = 'private'")
            ).fetchall()
            for cid, _vis, raw_meta in rows:
                meta = _parse_json_dict(raw_meta)
                if meta and meta.get("guest_accessible") is True:
                    connection.execute(
                        sa.text("UPDATE courses SET visibility = 'guest_public' WHERE id = :cid"),
                        {"cid": cid},
                    )

    # 3. 闪卡 FSRS 幂等回填至 user_flashcard_srs（按 version DESC, updated_at DESC 防止旧版抢占）
    if {"generated_assets", "user_flashcard_srs", "users", "courses"} <= tables:
        asset_rows = connection.execute(
            sa.text(
                "SELECT a.user_id, a.course_id, a.batch_id, a.content "
                "FROM generated_assets a "
                "INNER JOIN users u ON u.id = a.user_id "
                "INNER JOIN courses c ON c.id = a.course_id "
                "WHERE a.asset_type IN ('flashcards', 'flashcard') "
                "AND a.is_archived = 0 AND a.course_id IS NOT NULL "
                "ORDER BY a.version DESC, a.updated_at DESC"
            )
        ).fetchall()
        for raw_uid, raw_cid, raw_bid, raw_content in asset_rows:
            uid = _norm_uuid(raw_uid)
            cid = _norm_uuid(raw_cid)
            bid = _norm_uuid(raw_bid)
            if not (uid and cid and bid):
                continue
            content = _parse_json_dict(raw_content)
            cards = content.get("cards") if content else None
            if not isinstance(cards, list):
                continue
            for idx, card in enumerate(cards):
                if not isinstance(card, dict) or card.get("is_archived") is True:
                    continue
                fsrs = card.get("fsrs")
                if not isinstance(fsrs, dict):
                    continue
                try:
                    reps = int(fsrs.get("reps") or 0)
                except (ValueError, TypeError):
                    reps = 0
                try:
                    lapses = int(fsrs.get("lapses") or 0)
                except (ValueError, TypeError):
                    lapses = 0
                try:
                    difficulty = float(fsrs.get("difficulty") if fsrs.get("difficulty") is not None else 5.0)
                except (ValueError, TypeError):
                    difficulty = 5.0
                try:
                    stability = float(fsrs.get("stability") if fsrs.get("stability") is not None else 0.0)
                except (ValueError, TypeError):
                    stability = 0.0
                state = str(fsrs.get("state") or "new")[:20]
                due_str = _format_sqlite_utc(fsrs.get("due"))
                last_rev_str = _format_sqlite_utc(fsrs.get("last_review"))
                if reps <= 0 and due_str is None and last_rev_str is None:
                    continue
                total_reviews = max(reps, 1 if last_rev_str else 0)
                connection.execute(
                    sa.text(
                        "INSERT OR IGNORE INTO user_flashcard_srs ("
                        "id, user_id, course_id, batch_id, card_index, "
                        "fsrs_difficulty, fsrs_stability, fsrs_reps, fsrs_lapses, fsrs_state, "
                        "due_at, last_reviewed_at, last_rating, total_reviews, created_at, updated_at"
                        ") VALUES ("
                        ":id, :user_id, :course_id, :batch_id, :card_index, "
                        ":diff, :stab, :reps, :lapses, :state, "
                        ":due_at, :last_rev, NULL, :total_reviews, :now, :now"
                        ")"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "user_id": uid,
                        "course_id": cid,
                        "batch_id": bid,
                        "card_index": idx,
                        "diff": difficulty,
                        "stab": stability,
                        "reps": reps,
                        "lapses": lapses,
                        "state": state,
                        "due_at": due_str,
                        "last_rev": last_rev_str,
                        "total_reviews": total_reviews,
                        "now": now_str,
                    },
                )

    # 4. 题目暂停复习状态回填至 problem_srs.review_suspended，并清理旧 problem_metadata 残留键
    if {"practice_problems", "problem_srs", "courses", "users"} <= tables:
        prob_rows = connection.execute(
            sa.text(
                "SELECT p.id, p.course_id, c.user_id, p.problem_metadata "
                "FROM practice_problems p "
                "INNER JOIN courses c ON c.id = p.course_id "
                "INNER JOIN users u ON u.id = c.user_id "
                "WHERE p.is_archived = 0 AND p.problem_metadata IS NOT NULL"
            )
        ).fetchall()
        for raw_pid, raw_cid, raw_uid, raw_meta in prob_rows:
            meta = _parse_json_dict(raw_meta)
            if not meta or ("review_suspended" not in meta and "suspended_at" not in meta):
                continue
            pid = _norm_uuid(raw_pid)
            cid = _norm_uuid(raw_cid)
            uid = _norm_uuid(raw_uid)
            if meta.get("review_suspended") is True and pid and cid and uid:
                upd = connection.execute(
                    sa.text(
                        "UPDATE problem_srs SET review_suspended = 1, updated_at = :now "
                        "WHERE user_id = :uid AND problem_id = :pid"
                    ),
                    {"now": now_str, "uid": uid, "pid": pid},
                )
                if upd.rowcount == 0:
                    connection.execute(
                        sa.text(
                            "INSERT OR IGNORE INTO problem_srs ("
                            "id, user_id, problem_id, course_id, "
                            "fsrs_difficulty, fsrs_stability, fsrs_reps, fsrs_lapses, fsrs_state, "
                            "next_review_at, last_reviewed_at, last_rating, "
                            "total_reviews, total_correct, review_suspended, created_at, updated_at"
                            ") VALUES ("
                            ":id, :uid, :pid, :cid, "
                            "5.0, 0.0, 0, 0, 'new', "
                            "NULL, NULL, NULL, "
                            "0, 0, 1, :now, :now"
                            ")"
                        ),
                        {"id": str(uuid.uuid4()), "uid": uid, "pid": pid, "cid": cid, "now": now_str},
                    )
            cleaned_meta = dict(meta)
            cleaned_meta.pop("review_suspended", None)
            cleaned_meta.pop("suspended_at", None)
            connection.execute(
                sa.text("UPDATE practice_problems SET problem_metadata = :meta WHERE id = :pid"),
                {"meta": json.dumps(cleaned_meta, ensure_ascii=False), "pid": raw_pid},
            )


def _backfill_v0430_byok(connection) -> None:
    """v0.43.0 幂等数据回填：为既有管理员开启 allow_shared_ai，普通用户与访客保持关闭。"""
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    if "users" not in tables:
        return
    cols = {c["name"] for c in inspector.get_columns("users")}
    if {"role", "allow_shared_ai"} <= cols:
        connection.execute(
            sa.text(
                "UPDATE users SET allow_shared_ai = 1 "
                "WHERE role = 'admin' "
                "AND LOWER(COALESCE(email, '')) != 'guest@opentutor.local'"
            )
        )


def _compute_exam_paper_total_points(sections: list) -> float:
    total = 0.0
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        pids = sec.get("problem_ids")
        q_cnt = len(pids) if isinstance(pids, list) else 0
        try:
            pts = float(sec.get("points_per_question", 1.0) or 1.0)
        except (ValueError, TypeError):
            pts = 1.0
        total += q_cnt * pts
    return round(total, 2)


def _backfill_v0440_problem_sets(connection) -> None:
    """v0.44.0 幂等无损回填：将存量课程题库与作者试卷镜像迁入 ProblemSet 底座。

    语义铁律：
    1. 每门既有课程生成或复用 1 个默认 ProblemSet + CourseProblemSet(is_default=1)，
       原公开课（guest_public / internal_public）自动沿用可见性且 guest_public 默认精选；
    2. 100% 回填 practice_problems / problem_srs / wrong_answers 的 problem_set_id；
    3. 显式不回填课程级 quiz_rounds.problem_set_id，避免删课 ON DELETE SET NULL 时与工坊唯一索引冲突；
    4. 既有作者 GeneratedAsset(asset_type='exam_paper') 镜像迁入 problem_set_sections(section_type='paper')
       并保留原资产行确保 /api/exams/* 100% 向后兼容。
    """
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    if not ({"courses", "users", "problem_sets", "course_problem_sets"} <= tables):
        return

    now_str = _format_sqlite_utc(datetime.now(timezone.utc))
    default_set_by_course: dict[str, str] = {}

    # 1. 为每门既有课程幂等创建或复用默认 ProblemSet + CourseProblemSet(is_default=1)
    existing_defaults = connection.execute(
        sa.text(
            "SELECT course_id, problem_set_id FROM course_problem_sets "
            "WHERE is_default = 1"
        )
    ).fetchall()
    for raw_cid, raw_psid in existing_defaults:
        cid = _norm_uuid(raw_cid) or (str(raw_cid) if raw_cid else None)
        psid = _norm_uuid(raw_psid) or (str(raw_psid) if raw_psid else None)
        if cid and psid:
            default_set_by_course[cid] = psid

    course_rows = connection.execute(
        sa.text(
            "SELECT c.id, c.user_id, c.name, c.description, c.visibility, c.metadata "
            "FROM courses c "
            "INNER JOIN users u ON u.id = c.user_id"
        )
    ).fetchall()

    for raw_cid, raw_uid, name, desc, raw_vis, raw_meta in course_rows:
        cid = _norm_uuid(raw_cid) or (str(raw_cid) if raw_cid else None)
        uid = _norm_uuid(raw_uid) or (str(raw_uid) if raw_uid else None)
        if not (cid and uid):
            continue
        if cid in default_set_by_course:
            continue

        meta = _parse_json_dict(raw_meta) or {}
        vis = str(raw_vis or "private").strip().lower()
        if vis not in ("private", "internal_public", "guest_public"):
            vis = "private"
        if vis == "private" and meta.get("guest_accessible") is True:
            vis = "guest_public"

        ps_id = str(uuid.uuid4())
        is_featured = 1 if vis == "guest_public" else 0
        ps_meta = json.dumps({"migrated_from_course_id": cid}, ensure_ascii=False)
        title = (str(name).strip() if name else "") or "Untitled Problem Set"
        connection.execute(
            sa.text(
                "INSERT INTO problem_sets ("
                "id, owner_id, title, description, organization_mode, visibility, "
                "is_featured, is_course_default, tags, metadata, is_archived, created_at, updated_at"
                ") VALUES ("
                ":id, :owner_id, :title, :description, 'flat', :visibility, "
                ":is_featured, 1, NULL, :metadata, 0, :now, :now"
                ")"
            ),
            {
                "id": ps_id,
                "owner_id": uid,
                "title": title[:200],
                "description": desc,
                "visibility": vis,
                "is_featured": is_featured,
                "metadata": ps_meta,
                "now": now_str,
            },
        )
        connection.execute(
            sa.text(
                "INSERT OR IGNORE INTO course_problem_sets ("
                "id, course_id, problem_set_id, sort_order, is_default, created_at"
                ") VALUES (:id, :cid, :ps_id, 0, 1, :now)"
            ),
            {"id": str(uuid.uuid4()), "cid": cid, "ps_id": ps_id, "now": now_str},
        )
        default_set_by_course[cid] = ps_id

    # 2. 回填 practice_problems.problem_set_id（含极端孤立题兜底）
    if "practice_problems" in tables:
        for cid, ps_id in default_set_by_course.items():
            connection.execute(
                sa.text(
                    "UPDATE practice_problems SET problem_set_id = :ps_id "
                    "WHERE problem_set_id IS NULL AND course_id = :cid"
                ),
                {"ps_id": ps_id, "cid": cid},
            )
        orphan_count = int(
            connection.execute(
                sa.text("SELECT COUNT(*) FROM practice_problems WHERE problem_set_id IS NULL")
            ).scalar_one()
        )
        if orphan_count > 0:
            fallback_user = connection.execute(
                sa.text(
                    "SELECT id FROM users "
                    "WHERE LOWER(COALESCE(email, '')) != 'guest@opentutor.local' "
                    "ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, created_at ASC "
                    "LIMIT 1"
                )
            ).scalar_one_or_none()
            if fallback_user is None:
                fallback_user = connection.execute(
                    sa.text("SELECT id FROM users ORDER BY created_at ASC LIMIT 1")
                ).scalar_one_or_none()
            if fallback_user is not None:
                fb_uid = _norm_uuid(fallback_user) or str(fallback_user)
                fb_ps_id = str(uuid.uuid4())
                connection.execute(
                    sa.text(
                        "INSERT INTO problem_sets ("
                        "id, owner_id, title, description, organization_mode, visibility, "
                        "is_featured, is_course_default, tags, metadata, is_archived, created_at, updated_at"
                        ") VALUES ("
                        ":id, :owner_id, :title, NULL, 'flat', 'private', "
                        "0, 0, NULL, :metadata, 0, :now, :now"
                        ")"
                    ),
                    {
                        "id": fb_ps_id,
                        "owner_id": fb_uid,
                        "title": "未归属历史题集",
                        "metadata": json.dumps({"fallback_orphan_set": True}, ensure_ascii=False),
                        "now": now_str,
                    },
                )
                connection.execute(
                    sa.text(
                        "UPDATE practice_problems SET problem_set_id = :ps_id "
                        "WHERE problem_set_id IS NULL"
                    ),
                    {"ps_id": fb_ps_id},
                )

    # 3. 回填 problem_srs.problem_set_id 与 wrong_answers.problem_set_id（显式不回填课程级 quiz_rounds）
    if {"problem_srs", "practice_problems"} <= tables:
        connection.execute(
            sa.text(
                "UPDATE problem_srs "
                "SET problem_set_id = ("
                "  SELECT p.problem_set_id FROM practice_problems p WHERE p.id = problem_srs.problem_id"
                ") "
                "WHERE problem_set_id IS NULL"
            )
        )
        for cid, ps_id in default_set_by_course.items():
            connection.execute(
                sa.text(
                    "UPDATE problem_srs SET problem_set_id = :ps_id "
                    "WHERE problem_set_id IS NULL AND course_id = :cid"
                ),
                {"ps_id": ps_id, "cid": cid},
            )

    if {"wrong_answers", "practice_problems"} <= tables:
        connection.execute(
            sa.text(
                "UPDATE wrong_answers "
                "SET problem_set_id = ("
                "  SELECT p.problem_set_id FROM practice_problems p WHERE p.id = wrong_answers.problem_id"
                ") "
                "WHERE problem_set_id IS NULL"
            )
        )
        for cid, ps_id in default_set_by_course.items():
            connection.execute(
                sa.text(
                    "UPDATE wrong_answers SET problem_set_id = :ps_id "
                    "WHERE problem_set_id IS NULL AND course_id = :cid"
                ),
                {"ps_id": ps_id, "cid": cid},
            )

    # 4. 镜像迁移既有作者 GeneratedAsset(asset_type='exam_paper') 至 problem_set_sections(section_type='paper')
    if {"generated_assets", "problem_set_sections"} <= tables:
        existing_paper_rows = connection.execute(
            sa.text(
                "SELECT problem_set_id, order_index, paper_config "
                "FROM problem_set_sections WHERE section_type = 'paper'"
            )
        ).fetchall()
        migrated_legacy_ids_by_set: dict[str, set[str]] = {}
        max_order_by_set: dict[str, int] = {}
        for raw_psid, ord_idx, raw_cfg in existing_paper_rows:
            psid = _norm_uuid(raw_psid) or (str(raw_psid) if raw_psid else None)
            if not psid:
                continue
            max_order_by_set[psid] = max(max_order_by_set.get(psid, -1), int(ord_idx or 0))
            cfg = _parse_json_dict(raw_cfg) or {}
            legacy_id = cfg.get("legacy_asset_id")
            if legacy_id:
                migrated_legacy_ids_by_set.setdefault(psid, set()).add(str(legacy_id))

        paper_assets = connection.execute(
            sa.text(
                "SELECT a.id, a.course_id, a.title, a.content, a.metadata "
                "FROM generated_assets a "
                "INNER JOIN courses c ON c.id = a.course_id AND a.user_id = c.user_id "
                "WHERE a.asset_type = 'exam_paper' AND a.is_archived = 0 "
                "ORDER BY a.created_at ASC, a.id ASC"
            )
        ).fetchall()
        for raw_aid, raw_cid, title, raw_content, raw_meta in paper_assets:
            aid = _norm_uuid(raw_aid) or (str(raw_aid) if raw_aid else None)
            cid = _norm_uuid(raw_cid) or (str(raw_cid) if raw_cid else None)
            if not (aid and cid):
                continue
            ps_id = default_set_by_course.get(cid)
            if not ps_id:
                continue
            existing_ids = migrated_legacy_ids_by_set.setdefault(ps_id, set())
            if aid in existing_ids:
                continue

            content = _parse_json_dict(raw_content) or {}
            meta = _parse_json_dict(raw_meta) or {}
            sections = content.get("sections") if isinstance(content.get("sections"), list) else []
            raw_total_pts = meta.get("total_points")
            if raw_total_pts is None:
                total_points = _compute_exam_paper_total_points(sections)
            else:
                try:
                    total_points = round(float(raw_total_pts), 2)
                except (ValueError, TypeError):
                    total_points = _compute_exam_paper_total_points(sections)

            paper_cfg = {
                "duration_minutes": content.get("duration_minutes"),
                "total_points": total_points,
                "source_label": meta.get("source_label"),
                "origin": meta.get("origin") or "manual",
                "legacy_asset_id": aid,
                "sections": sections,
            }
            next_order = max_order_by_set.get(ps_id, -1) + 1
            max_order_by_set[ps_id] = next_order
            sec_title = (str(title).strip() if title else "") or "Exam Paper"
            connection.execute(
                sa.text(
                    "INSERT INTO problem_set_sections ("
                    "id, problem_set_id, parent_id, section_type, title, description, "
                    "order_index, paper_config, created_at, updated_at"
                    ") VALUES ("
                    ":id, :ps_id, NULL, 'paper', :title, NULL, :ord, :cfg, :now, :now"
                    ")"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "ps_id": ps_id,
                    "title": sec_title[:200],
                    "ord": next_order,
                    "cfg": json.dumps(paper_cfg, ensure_ascii=False),
                    "now": now_str,
                },
            )
            existing_ids.add(aid)


def _retire_public_courses_v0450(connection) -> None:
    """v0.45.0 幂等退役公开课程：所有课程收敛为 private 并清理 metadata.guest_accessible。

    必须在 `_backfill_v0440_problem_sets` 之后执行，确保历史公开课的题库已先升格为公开题目集；
    对已有未归档默认题集的课程绝不覆写其 problem_sets.visibility / is_featured。
    """
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    if "courses" not in tables:
        return

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    # 1. 兜底检查：若某课程的 is_default=1 指向已归档的 problem_set，先撤销旧默认标记再补建未归档私有默认题集
    if {"problem_sets", "course_problem_sets"} <= tables:
        courses = connection.execute(
            sa.text("SELECT id, user_id, name, description FROM courses")
        ).fetchall()
        for cid, uid, cname, cdesc in courses:
            active_default = connection.execute(
                sa.text(
                    "SELECT cps.id FROM course_problem_sets cps "
                    "JOIN problem_sets ps ON ps.id = cps.problem_set_id "
                    "WHERE cps.course_id = :cid AND cps.is_default = 1 AND ps.is_archived = 0 "
                    "LIMIT 1"
                ),
                {"cid": cid},
            ).fetchone()
            if active_default is not None:
                continue
            # 清除指向已归档题集的旧 is_default 标记，防止同课出现双 is_default=1
            connection.execute(
                sa.text(
                    "UPDATE course_problem_sets SET is_default = 0 "
                    "WHERE course_id = :cid AND is_default = 1"
                ),
                {"cid": cid},
            )
            new_ps_id = str(uuid.uuid4())
            title = (str(cname).strip() if cname else "") or "Untitled Problem Set"
            connection.execute(
                sa.text(
                    "INSERT INTO problem_sets ("
                    "id, owner_id, title, description, organization_mode, visibility, "
                    "is_featured, is_course_default, is_archived, metadata, created_at, updated_at"
                    ") VALUES ("
                    ":id, :uid, :title, :desc, 'flat', 'private', 0, 1, 0, :meta, :now, :now"
                    ")"
                ),
                {
                    "id": new_ps_id,
                    "uid": uid,
                    "title": title[:200],
                    "desc": cdesc,
                    "meta": json.dumps({"default_for_course_id": str(cid)}, ensure_ascii=False),
                    "now": now_str,
                },
            )
            connection.execute(
                sa.text(
                    "INSERT INTO course_problem_sets ("
                    "id, course_id, problem_set_id, sort_order, is_default, created_at"
                    ") VALUES (:id, :cid, :ps_id, 0, 1, :now)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "cid": cid,
                    "ps_id": new_ps_id,
                    "now": now_str,
                },
            )

    # 2. 全部课程 visibility 收敛为 private
    cols = {c["name"] for c in inspector.get_columns("courses")}
    if "visibility" in cols:
        connection.execute(
            sa.text(
                "UPDATE courses SET visibility = 'private' "
                "WHERE visibility IS NULL OR visibility != 'private'"
            )
        )

    # 3. 清理 courses.metadata 中的 guest_accessible 历史字段
    if "metadata" in cols:
        rows = connection.execute(
            sa.text("SELECT id, metadata FROM courses WHERE metadata IS NOT NULL")
        ).fetchall()
        for cid, raw_meta in rows:
            if not raw_meta:
                continue
            try:
                parsed = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict) and "guest_accessible" in parsed:
                parsed.pop("guest_accessible", None)
                connection.execute(
                    sa.text("UPDATE courses SET metadata = :meta WHERE id = :cid"),
                    {
                        "meta": json.dumps(parsed, ensure_ascii=False) if parsed else None,
                        "cid": cid,
                    },
                )


def upgrade_schema(connection):
    """Upgrade inside a caller-owned write transaction with FK checks disabled."""
    missing, rebuild, indexes = schema_changes(connection)
    revision = current_revision(connection)
    if not is_supported_revision(revision):
        raise RuntimeError(
            f"Unsupported SQLite schema revision {revision}; refusing a downgrade "
            f"(this build knows {', '.join(KNOWN_REVISIONS)})"
        )
    if not (missing or rebuild or indexes) and revision == REVISION:
        return None
    tables = sa.inspect(connection).get_table_names()
    backup = _backup(connection) if tables else None
    if "learning_progress" in rebuild:
        _dedupe_learning_progress(connection)
    Base.metadata.create_all(connection)
    # Clear duplicate hashes before rebuilding ingestion_jobs onto the
    # (user_id, course_id, content_hash) unique constraint.
    release_duplicate_ingestion_hashes(connection)
    for name in rebuild:
        _rebuild(connection, Base.metadata.tables[name])
    for index in indexes:
        if index.table.name not in rebuild:
            index.drop(connection, checkfirst=True)
            index.create(connection)
    _backfill_v0420_multi_user(connection)
    _backfill_v0430_byok(connection)
    _backfill_v0440_problem_sets(connection)
    _retire_public_courses_v0450(connection)
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError(
            "SQLite upgrade found orphaned references; "
            "all changes rolled back; inspect the backup"
        )
    connection.exec_driver_sql(
        f"CREATE TABLE IF NOT EXISTS {VERSION_TABLE} "
        "(revision TEXT NOT NULL PRIMARY KEY)"
    )
    connection.exec_driver_sql(f"DELETE FROM {VERSION_TABLE}")
    connection.execute(
        sa.text(f"INSERT INTO {VERSION_TABLE} (revision) VALUES (:revision)"),
        {"revision": REVISION},
    )
    return backup


async def upgrade_sqlite(engine):
    """Serialize startup upgrades, commit atomically and restore FK enforcement."""
    async with engine.connect() as connection:
        await connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        await connection.commit()
        try:
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
            backup = await connection.run_sync(upgrade_schema)
            await connection.commit()
            return backup
        except BaseException:
            # Roll back even when the task is cancelled, then re-raise.
            await connection.rollback()
            raise
        finally:
            await connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            await connection.commit()
