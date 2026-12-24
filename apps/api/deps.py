"""FastAPI dependencies: shared engine + store across requests."""
from __future__ import annotations

from collections.abc import AsyncIterator

from portage.config import settings
from portage.db import init_db, make_engine, make_sessionmaker
from portage.memory import MemoryStore

_engine = None
_sf = None


async def startup() -> None:
    global _engine, _sf
    _engine = make_engine(settings.portage_db_url)
    await init_db(_engine)
    _sf = make_sessionmaker(_engine)


async def shutdown() -> None:
    if _engine is not None:
        await _engine.dispose()


async def get_store() -> AsyncIterator[MemoryStore]:
    if _sf is None:
        raise RuntimeError("DB not initialized; call startup() first")
    yield MemoryStore(_sf)
