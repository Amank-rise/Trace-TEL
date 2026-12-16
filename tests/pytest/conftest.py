"""
Pytest configuration and shared fixtures for TRACE-TEL backend tests.

Fixtures provided:
- anyio_backend: sets asyncio as the backend for pytest-asyncio
- test_app:      the FastAPI application instance (no lifespan run)
- test_client:   an async httpx.AsyncClient bound to the app (no live server needed)
- test_db:       placeholder for a database session (SQLite in-memory)
"""
import os
from typing import AsyncGenerator, Generator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Point pydantic-settings at minimal test env — MUST be set before any
# app imports so that pydantic-settings reads the right values.
# ---------------------------------------------------------------------------
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault(
    "JWT_SECRET",
    "9f3c2a8b7d1e4f605a6c8b2d3e7f1904a5b6c7d8e9f01234ab56cd78ef9012ab",
)
os.environ.setdefault("APP_VERSION", "1.0.0-test")
os.environ.setdefault("ENCRYPT_AT_REST", "false")

# Import app AFTER env vars are set
from app.main import app  # noqa: E402


# ---------------------------------------------------------------------------
# Async backend
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def test_app():
    """Return the FastAPI application instance."""
    return app


# ---------------------------------------------------------------------------
# Async HTTP client — no live server, uses ASGI transport
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(scope="session")
async def test_client(test_app) -> AsyncGenerator[AsyncClient, None]:
    """
    Provides an httpx.AsyncClient that talks directly to the FastAPI app via
    ASGI transport.  No network port is opened — safe for air-gapped CI.
    """
    async with AsyncClient(
        transport=ASGITransport(app=test_app),
        base_url="http://testserver",
        headers={"Origin": "http://localhost:3000"},
    ) as client:
        yield client


# ---------------------------------------------------------------------------
# Database fixture — full async SQLite in-memory session
# ---------------------------------------------------------------------------
@pytest.fixture(scope="function")
def test_db() -> Generator[None, None, None]:
    """
    Placeholder fixture for compatibility with existing test_health.py.
    Full async database fixtures are provided directly in test_auth.py.
    """
    yield None
