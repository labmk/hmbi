"""Database connection and session management."""

import os
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import event, text
from typing import AsyncIterator
from hmbi.models import Base
from hmbi.config import settings


def _create_engine_and_session(database_url: str):
    """Create engine and session maker for a given database URL."""
    engine = create_async_engine(
        database_url,
        echo=settings.debug,
        pool_pre_ping=True,
        connect_args={"check_same_thread": False},
    )
    event.listen(engine.sync_engine, "connect", _on_connect)
    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, session_maker


def _on_connect(dbapi_conn, _record) -> None:
    """Per-connection pragmas. journal_mode=WAL is stored in the file (set in
    migrate step too); busy_timeout and synchronous are per connection.

    WAL lets the reminder engine, the Telegram poller and requests read while
    one of them writes; in the default rollback journal a reader waits on every
    writer. synchronous=NORMAL is the WAL-recommended level: a power cut can
    lose the last commits, never corrupt the file.
    """
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=5000")
    # Off by default in SQLite, per connection. Until 1.0.0 it was never
    # turned on, so every ON DELETE CASCADE / SET NULL in the schema was
    # decorative and deleting an event left its reminders pointing at nothing.
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()


engine, async_session_maker = _create_engine_and_session(settings.database_url)

db_session_factory = async_session_maker


def reconfigure_database(database_url: str):
    """Reconfigure database for testing."""
    global engine, async_session_maker, db_session_factory
    engine, async_session_maker = _create_engine_and_session(database_url)
    # The alias too: it was left on the old engine, so anything using it after
    # a reconfigure read the production DB path instead of the test one.
    db_session_factory = async_session_maker


def _sqlite_path(database_url: str) -> str | None:
    """Filesystem path of a sqlite URL, or None for anything else / in-memory."""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            path = database_url[len(prefix):]
            return path if path and path != ":memory:" else None
    return None


def restrict_db_mode(database_url: str) -> None:
    """chmod the SQLite file and its -wal/-shm siblings to 0600.

    The DB holds runtime secrets and the family's calendar; it was created 0644
    and so was readable by anyone on the host who could reach the data dir
    (hmbi#8, phase 0). Runs on every start, so an existing file is fixed too.
    """
    path = _sqlite_path(database_url)
    if not path:
        return
    for p in (path, path + "-wal", path + "-shm"):
        if os.path.exists(p):
            os.chmod(p, 0o600)


async def init_db():
    """Migrate the schema and seed the singleton app state.

    No create_all: it only ever creates missing tables, so a changed column
    never reached the live DB (hmbi#8, phase 2). migrations.py is the schema.
    An existing DB with a migration pending is snapshotted first, trigger
    `migration`, which is the rollback if the new version has to go.
    """
    import asyncio
    from hmbi import migrations

    path = _sqlite_path(str(engine.url))
    if path:
        if migrations.pending(path):
            from hmbi.snapshot import take_snapshot
            await asyncio.to_thread(take_snapshot, "migration")
        await asyncio.to_thread(migrations.migrate, path)
    else:
        # In-memory (tests only): no file for a second connection to share.
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    restrict_db_mode(str(engine.url))

    # The carried copy's triggers, and a first log row for every item made before them
    # (contract §16, hmbi/carried.py). At every start: they name today's columns.
    from hmbi import carried
    async with engine.begin() as conn:
        await carried.install(conn)

    # The singleton state row (id=1): the Telegram offset lives in it.
    from sqlalchemy import select
    from hmbi.models import AppState
    async with async_session_maker() as session:
        row = (await session.execute(select(AppState).where(AppState.id == 1))).scalar_one_or_none()
        if not row:
            session.add(AppState(id=1))
            await session.commit()


async def close_db():
    """Close database connections."""
    await engine.dispose()


@asynccontextmanager
async def get_session() -> AsyncSession:
    """Get a database session."""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def db_dependency() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency — wraps get_session as a plain async generator."""
    async with get_session() as session:
        yield session


async def health_check() -> bool:
    """Check database connectivity."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def get_db_version() -> int:
    """Current schema version (migrations.py)."""
    async with engine.connect() as conn:
        return (await conn.execute(text("PRAGMA user_version"))).scalar() or 0