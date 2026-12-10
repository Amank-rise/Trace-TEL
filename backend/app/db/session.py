"""
TRACE-TEL — Async database session management.

Provides:
  - A module-level engine and session factory (initialised once at startup).
  - `get_db()`: FastAPI dependency yielding a per-request AsyncSession.
  - `init_db()`: called at application startup to create all tables that do
    not yet exist (idempotent — safe to call on every boot).
"""
from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.base import get_engine, get_session_factory

# ---------------------------------------------------------------------------
# Module-level singletons — initialised by init_db() at startup.
# ---------------------------------------------------------------------------
_engine: AsyncEngine | None = None
_session_factory = None


def _get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = get_engine()
    return _engine


def _get_factory():
    global _session_factory
    if _session_factory is None:
        _session_factory = get_session_factory(_get_engine())
    return _session_factory


async def init_db() -> None:
    """
    Verify database connectivity during application startup.
    Schema creation and changes are exclusively managed by Alembic migrations.
    """
    engine = _get_engine()
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency that yields a fresh AsyncSession per request.

    Usage::

        @router.get("/example")
        async def example(db: AsyncSession = Depends(get_db)):
            ...

    The session is committed automatically on clean exit and rolled back on
    any unhandled exception before being closed.
    """
    factory = _get_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
