"""Forward-path upgrades for stamped databases and nullable identity columns."""

import sqlite3

import pytest
import sqlalchemy as sa
from database import Base
from services import sqlite_migrations
from services.migrations import inspect_database_migrations
from services.sqlite_migrations import (
    KNOWN_REVISIONS,
    REVISION,
    REVISION_HISTORY,
    current_revision,
    upgrade_sqlite,
)
from sqlalchemy.ext.asyncio import create_async_engine


def _stamp(path, revision):
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS opentutor_schema_version "
            "(revision TEXT NOT NULL PRIMARY KEY)"
        )
        connection.execute("DELETE FROM opentutor_schema_version")
        connection.execute(
            "INSERT INTO opentutor_schema_version (revision) VALUES (?)", (revision,)
        )


def _legacy_schema(path, *, drop_identity_columns=True, drop_m1b_schema=True, drop_m1d_schema=True):
    """A populated database as it looked *before* the identity / M1b columns existed."""
    engine = sa.create_engine(f"sqlite:///{path}")
    metadata = sa.MetaData()
    for table in Base.metadata.tables.values():
        table.to_metadata(metadata)
    user_id, course_id = (
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
    )
    with engine.begin() as connection:
        metadata.create_all(connection)
        connection.execute(
            metadata.tables["users"].insert().values(id=user_id, name="Learner")
        )
        connection.execute(
            metadata.tables["courses"]
            .insert()
            .values(id=course_id, user_id=user_id, name="C 语言")
        )
        connection.execute(
            metadata.tables["course_content_tree"]
            .insert()
            .values(
                id="33333333-3333-3333-3333-333333333333",
                course_id=course_id,
                title="字符串",
                content="strcpy 会越界",
                source_file="C基础.md",
                identity_key=None if drop_identity_columns else "node_0000000000000001",
            )
        )
        if drop_identity_columns:
            connection.exec_driver_sql(
                "DROP INDEX IF EXISTS uq_content_tree_course_identity_key"
            )
            for column in ("identity_key", "content_sha", "retired_at"):
                connection.exec_driver_sql(
                    f"ALTER TABLE course_content_tree DROP COLUMN {column}"
                )
            for table_name in ("content_sync_run", "content_source_alias"):
                connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table_name}")
        if drop_m1b_schema:
            connection.exec_driver_sql(
                "DROP INDEX IF EXISTS uq_content_tree_course_identity_key"
            )
            connection.exec_driver_sql(
                "DROP INDEX IF EXISTS ix_knowledge_node_course_canonical"
            )
            connection.exec_driver_sql("DROP TABLE IF EXISTS concept_anchors")
            connection.exec_driver_sql(
                "ALTER TABLE knowledge_nodes DROP COLUMN canonical_name"
            )
        if drop_m1d_schema:
            connection.exec_driver_sql("DROP TABLE IF EXISTS quiz_round_items")
            connection.exec_driver_sql("DROP TABLE IF EXISTS quiz_rounds")
    engine.dispose()


@pytest.mark.asyncio
async def test_stamped_older_revision_is_upgraded_instead_of_refused(tmp_path):
    """A database stamped with a known older revision must upgrade, not fail."""
    path = tmp_path / "stamped-old.db"
    _legacy_schema(path)
    _stamp(path, REVISION_HISTORY[0])

    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.connect() as connection:
            before = await connection.run_sync(inspect_database_migrations)
            assert not before.schema_ready

        backup = await upgrade_sqlite(engine)
        assert backup, "an upgrade of a populated database must back up first"

        async with engine.begin() as connection:
            assert await connection.run_sync(current_revision) == REVISION
            columns = {
                row[1]
                for row in await connection.exec_driver_sql(
                    "PRAGMA table_info(course_content_tree)"
                )
            }
            assert {"identity_key", "content_sha", "retired_at"} <= columns
            tables = {
                row[0]
                for row in await connection.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            assert {"content_sync_run", "content_source_alias", "concept_anchors"} <= tables
            kn_columns = {
                row[1]
                for row in await connection.exec_driver_sql(
                    "PRAGMA table_info(knowledge_nodes)"
                )
            }
            assert "canonical_name" in kn_columns
            # New columns are nullable, so existing rows survive with NULL.
            row = (
                await connection.exec_driver_sql(
                    "SELECT title, identity_key, content_sha, retired_at "
                    "FROM course_content_tree"
                )
            ).first()
            assert row[0] == "字符串"
            assert row[1:] == (None, None, None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_unknown_revision_still_fails_closed(tmp_path):
    """An unrecognised revision could be a newer build — never touch it."""
    path = tmp_path / "stamped-unknown.db"
    _legacy_schema(path)
    _stamp(path, "sqlite_29990101_99")

    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        with pytest.raises(RuntimeError, match="Unsupported SQLite schema revision"):
            await upgrade_sqlite(engine)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_upgrade_from_20261211_creates_unique_identity_index_and_concept_anchors(tmp_path):
    """Upgrading from sqlite_20261211_01 adds M1a unique index and M1b concept tables."""
    path = tmp_path / "stamped-20261211.db"
    _legacy_schema(path, drop_identity_columns=False, drop_m1b_schema=True)
    _stamp(path, "sqlite_20261211_01")

    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        backup = await upgrade_sqlite(engine)
        assert backup

        async with engine.begin() as connection:
            assert await connection.run_sync(current_revision) == REVISION
            indexes = {
                row[1]: row[2]
                for row in await connection.exec_driver_sql(
                    "PRAGMA index_list(course_content_tree)"
                )
            }
            assert indexes.get("uq_content_tree_course_identity_key") == 1
            # Inserting duplicate (course_id, identity_key) must now raise IntegrityError
            with pytest.raises(sa.exc.IntegrityError):
                await connection.exec_driver_sql(
                    "INSERT INTO course_content_tree (id, course_id, title, level, order_index, source_type, identity_key) "
                    "VALUES ('44444444-4444-4444-4444-444444444444', '22222222-2222-2222-2222-222222222222', "
                    "'重复键', 0, 1, 'markdown', 'node_0000000000000001')"
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_upgrade_from_20261216_01_creates_quiz_rounds_and_partial_unique_index(tmp_path):
    """Upgrading from sqlite_20261216_01 creates quiz_rounds/items and idempotent partial unique index."""
    path = tmp_path / "stamped-20261216-01.db"
    _legacy_schema(path, drop_identity_columns=False, drop_m1b_schema=False, drop_m1d_schema=True)
    _stamp(path, "sqlite_20261216_01")

    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        backup = await upgrade_sqlite(engine)
        assert backup

        async with engine.begin() as connection:
            assert await connection.run_sync(current_revision) == REVISION
            # 重复检查 schema_changes 必须为空（验证 sqlite_where 比对幂等，不会误报缺失索引）
            missing, rebuild, indexes = await connection.run_sync(sqlite_migrations.schema_changes)
            assert (missing, rebuild, indexes) == ([], [], [])

            # 插入第一条 in_progress 轮次成功
            await connection.exec_driver_sql(
                "INSERT INTO quiz_rounds (id, user_id, course_id, kind, status) "
                "VALUES ('55555555-5555-5555-5555-555555555551', '11111111-1111-1111-1111-111111111111', "
                "'22222222-2222-2222-2222-222222222222', 'quiz', 'in_progress')"
            )
            # 插入第二条同 (user, course, kind) 的 in_progress 轮次必须撞部分唯一索引
            with pytest.raises(sa.exc.IntegrityError):
                await connection.exec_driver_sql(
                    "INSERT INTO quiz_rounds (id, user_id, course_id, kind, status) "
                    "VALUES ('55555555-5555-5555-5555-555555555552', '11111111-1111-1111-1111-111111111111', "
                    "'22222222-2222-2222-2222-222222222222', 'quiz', 'in_progress')"
                )
            # abandoned 轮次不冲突
            await connection.exec_driver_sql(
                "INSERT INTO quiz_rounds (id, user_id, course_id, kind, status) "
                "VALUES ('55555555-5555-5555-5555-555555555553', '11111111-1111-1111-1111-111111111111', "
                "'22222222-2222-2222-2222-222222222222', 'quiz', 'abandoned')"
            )
    finally:
        await engine.dispose()


def test_known_revisions_are_ordered_and_end_with_the_head():
    assert REVISION == KNOWN_REVISIONS[-1]
    assert REVISION_HISTORY == KNOWN_REVISIONS[:-1]
    assert sqlite_migrations.is_supported_revision(None)
    for revision in KNOWN_REVISIONS:
        assert sqlite_migrations.is_supported_revision(revision)
    assert not sqlite_migrations.is_supported_revision("something-else")


@pytest.mark.asyncio
async def test_upgrade_from_20261217_01_preserves_existing_concept_mastery_rows(tmp_path):
    """Upgrading from sqlite_20261217_01 -> sqlite_20261217_02 adds M1c columns without losing rows."""
    path = tmp_path / "stamped-20261217-01.db"
    _legacy_schema(path, drop_identity_columns=False, drop_m1b_schema=False, drop_m1d_schema=False)

    # 插入一条存量 KnowledgeNode + ConceptMastery，并删除 M1c 新增 8 列模拟 sqlite_20261217_01
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO knowledge_nodes (id, course_id, name, canonical_name) "
            "VALUES ('66666666-6666-6666-6666-666666666661', '22222222-2222-2222-2222-222222222222', "
            "'指针', '指针')"
        )
        conn.execute(
            "INSERT INTO concept_mastery (id, user_id, knowledge_node_id, mastery_score, practice_count, correct_count, wrong_count, stability_days) "
            "VALUES ('77777777-7777-7777-7777-777777777771', '11111111-1111-1111-1111-111111111111', "
            "'66666666-6666-6666-6666-666666666661', 0.65, 3, 2, 1, 2.5)"
        )
        for col in (
            "due_date",
            "learning_step",
            "retry_at",
            "fsrs_difficulty",
            "degraded_evidence_streak",
            "needs_variant",
            "review_suspended",
            "suspended_at",
        ):
            conn.execute(f"ALTER TABLE concept_mastery DROP COLUMN {col}")
    _stamp(path, "sqlite_20261217_01")

    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        backup = await upgrade_sqlite(engine)
        assert backup

        async with engine.begin() as connection:
            assert await connection.run_sync(current_revision) == REVISION
            missing, rebuild, indexes = await connection.run_sync(sqlite_migrations.schema_changes)
            assert (missing, rebuild, indexes) == ([], [], [])

            row = (
                await connection.exec_driver_sql(
                    "SELECT mastery_score, practice_count, stability_days, due_date, "
                    "learning_step, fsrs_difficulty, degraded_evidence_streak, needs_variant, review_suspended "
                    "FROM concept_mastery WHERE id = '77777777-7777-7777-7777-777777777771'"
                )
            ).first()
            assert row is not None
            assert row[0] == pytest.approx(0.65)
            assert row[1] == 3
            assert row[2] == pytest.approx(2.5)
            assert row[3] is None
            assert row[4] == 0
            assert row[5] == pytest.approx(5.0)
            assert row[6] == 0
            assert bool(row[7]) is False
            assert bool(row[8]) is False
    finally:
        await engine.dispose()
