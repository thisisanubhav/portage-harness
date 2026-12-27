"""Async engine + session factory."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from portage.db.models import Base


def make_engine(url: str = "sqlite+aiosqlite:///./portage.db", *, echo: bool = False) -> AsyncEngine:
    # The human-handoff demo runs two processes against one SQLite file: the
    # agent (writing executions/steps and polling for its approval) and the API
    # (writing the human's decision). WAL lets a reader and a writer coexist,
    # and a busy timeout makes the rare concurrent write wait instead of raising
    # "database is locked". Harmless for the single-process tests and benchmarks.
    connect_args = {"timeout": 30.0} if url.startswith("sqlite") else {}
    engine = create_async_engine(url, echo=echo, future=True, connect_args=connect_args)
    if url.startswith("sqlite"):
        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()
    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@asynccontextmanager
async def session_scope(
    sf: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with sf() as s:
        try:
            yield s
            await s.commit()
        except Exception:
            await s.rollback()
            raise
