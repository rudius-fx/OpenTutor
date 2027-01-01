"""Database engine and session management.

SQLite-only local mode.
"""

import logging
import time

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

from config import settings

_db_logger = logging.getLogger("opentutor.db")

_is_sqlite = settings.database_url.startswith("sqlite")

_engine_kwargs: dict = {"echo": False}
if _is_sqlite:
    _sqlite_url = make_url(settings.database_url)
    # Only in-memory databases need a shared connection. File databases use
    # SQLAlchemy's async queue pool so overlapping requests have isolated
    # transactions: one request's rollback must not erase another's writes.
    if _sqlite_url.database in (None, "", ":memory:") or _sqlite_url.query.get("mode") == "memory":
        _engine_kwargs["poolclass"] = StaticPool
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    _engine_kwargs["pool_size"] = 10
    _engine_kwargs["max_overflow"] = 20
    _engine_kwargs["pool_timeout"] = 30
    _engine_kwargs["pool_recycle"] = 1800
    _engine_kwargs["pool_pre_ping"] = True

engine = create_async_engine(settings.database_url, **_engine_kwargs)

# Enable WAL mode and performance pragmas for SQLite
if _is_sqlite:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.execute("PRAGMA cache_size=-64000")  # 64MB
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Slow query logging (>500ms) via sync engine events
_SLOW_QUERY_THRESHOLD_MS = 500


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    conn.info["query_start_time"] = time.monotonic()


@event.listens_for(engine.sync_engine, "after_cursor_execute")
def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    start = conn.info.pop("query_start_time", None)
    if start is None:
        return
    elapsed_ms = (time.monotonic() - start) * 1000
    if elapsed_ms > _SLOW_QUERY_THRESHOLD_MS:
        _db_logger.warning(
            "Slow query: %.0fms | %s",
            elapsed_ms,
            statement[:200],
        )


def is_sqlite() -> bool:
    """Return True if the database backend is SQLite."""
    return _is_sqlite


class Base(DeclarativeBase):
    pass


from datetime import datetime as _dt, timezone as _tz

_DATETIME_COLS: dict[type, tuple[str, ...]] = {}


def _datetime_cols_for_model(model_cls: type) -> tuple[str, ...]:
    cols = _DATETIME_COLS.get(model_cls)
    if cols is None:
        cols = tuple(
            attr.key
            for attr in model_cls.__table__.columns
            if str(attr.type) in ("DATETIME", "TIMESTAMP")
        )
        _DATETIME_COLS[model_cls] = cols
    return cols


# Ensure naive datetimes from SQLite are treated as UTC when loaded.
# This prevents ISO 8601 date-time schema violations in API responses.
@event.listens_for(Base, "load", propagate=True)
def _attach_utc_to_naive_datetimes(target, context):
    """Attach UTC timezone to any naive datetime attributes after ORM load."""
    for key in _datetime_cols_for_model(type(target)):
        val = getattr(target, key, None)
        if isinstance(val, _dt) and val.tzinfo is None:
            object.__setattr__(target, key, val.replace(tzinfo=_tz.utc))


from contextlib import asynccontextmanager


@asynccontextmanager
async def safe_nested_transaction(db: AsyncSession):
    """在真实 AsyncSession 且外层事务已开启时提供 SAVEPOINT 隔离；对 AsyncMock 等测试桩平滑直通。

    注意：调用方在 SQLite/aiosqlite 下须先完成主写操作并 `await db.flush()` 以确保外层事务已启动，
    避免空外层事务下 `RELEASE SAVEPOINT` 提前持久化脏数据。
    """
    if isinstance(db, AsyncSession) and db.in_transaction():
        async with db.begin_nested():
            yield
    else:
        yield


async def get_db() -> AsyncSession:
    async with async_session() as session:
        yield session
