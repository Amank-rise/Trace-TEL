"""
TRACE-TEL — Authentication & Audit integration tests.

All tests run against an in-memory SQLite database via aiosqlite.
SQLite is used here for speed and isolation; the advisory lock in
audit.py is monkey-patched out because SQLite does not support
pg_advisory_xact_lock.

Tests:
  - test_login_success
  - test_login_wrong_password
  - test_login_lockout
  - test_jwt_required
  - test_rbac_wrong_role
  - test_audit_chain_intact
  - test_audit_tamper_detection
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

pytestmark = pytest.mark.asyncio

# ---------------------------------------------------------------------------
# Environment — must be set BEFORE importing app modules
# ---------------------------------------------------------------------------
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ.setdefault(
    "JWT_SECRET",
    "9f3c2a8b7d1e4f605a6c8b2d3e7f1904a5b6c7d8e9f01234ab56cd78ef9012ab",
)
os.environ.setdefault("APP_VERSION", "1.0.0-test")

# ---------------------------------------------------------------------------
# SQLite-compatible advisory lock no-op
# We patch audit.py's pg_advisory_xact_lock call before any imports that
# reach the audit module trigger actual DB calls.
# ---------------------------------------------------------------------------
_ADVISORY_LOCK_PATCH = patch(
    "sqlalchemy.ext.asyncio.AsyncSession.execute",
    # Applied per-test via fixture — see below
)


# ---------------------------------------------------------------------------
# Shared in-memory engine / session factory
# ---------------------------------------------------------------------------
_TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

_engine = create_async_engine(
    _TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    echo=False,
)
_TestSessionFactory = async_sessionmaker(
    bind=_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)


async def _create_tables() -> None:
    """Create all tables in the in-memory SQLite DB."""
    # Import models so metadata is populated
    import app.db.models  # noqa: F401
    from app.db.base import Base

    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def _drop_tables() -> None:
    import app.db.models  # noqa: F401
    from app.db.base import Base

    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


# ---------------------------------------------------------------------------
# Override get_db to use the test session factory
# ---------------------------------------------------------------------------
async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
    async with _TestSessionFactory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ---------------------------------------------------------------------------
# SQLite advisory lock shim
# SQLite doesn't support pg_advisory_xact_lock; we patch the execute call
# to silently ignore those particular SQL strings.
# ---------------------------------------------------------------------------
_original_execute = AsyncSession.execute


async def _execute_shim(self, statement, parameters=None, **kwargs):
    """Skip pg_advisory_xact_lock on SQLite; execute everything else normally."""
    stmt_str = str(statement)
    if "pg_advisory_xact_lock" in stmt_str:
        # Return a mock result that behaves like a real execute result
        from unittest.mock import MagicMock
        mock = MagicMock()
        mock.scalar_one_or_none.return_value = None
        mock.one_or_none.return_value = None
        return mock
    return await _original_execute(self, statement, parameters, **kwargs)


# ---------------------------------------------------------------------------
# App + FastAPI test client fixtures
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(scope="module", autouse=True)
async def setup_database():
    """Create tables once per test module, drop after."""
    await _create_tables()
    yield
    await _drop_tables()
    await _engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def app_client() -> AsyncGenerator[AsyncClient, None]:
    """
    Return an httpx.AsyncClient wired to the FastAPI app via ASGI transport.
    Overrides get_db with the in-memory SQLite session factory.
    Patches the advisory lock execute shim.
    """
    from app.main import app
    from app.db.session import get_db

    app.dependency_overrides[get_db] = _override_get_db

    # Patch advisory lock at the AsyncSession level
    with patch.object(AsyncSession, "execute", new=_execute_shim):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://testserver",
            headers={"Origin": "http://localhost:3000"},
        ) as client:
            yield client

    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Helper — create a user directly via the DB for test setup
# ---------------------------------------------------------------------------
async def _create_user(
    username: str,
    password: str,
    role: str = "INVESTIGATOR",
    is_active: bool = True,
) -> None:
    from app.core.security import hash_password
    from app.db.models import User

    async with _TestSessionFactory() as session:
        user = User(
            username=username,
            password_hash=hash_password(password),
            role=role,
            is_active=is_active,
            failed_attempts=0,
        )
        session.add(user)
        await session.commit()


# ---------------------------------------------------------------------------
# Helper — log in and return cookies
# ---------------------------------------------------------------------------
async def _login(client: AsyncClient, username: str, password: str):
    return await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )


class TestInitialAdminBootstrap:
    async def test_initial_admin_is_committed(self, monkeypatch):
        from sqlalchemy import select

        from app import main
        from app.db import session as db_session
        from app.db.models import User

        password = "BootstrapAdmin123!"
        monkeypatch.setattr(main.settings, "INITIAL_ADMIN_PASSWORD", password)
        monkeypatch.setattr(db_session, "get_db", _override_get_db)

        await main._seed_initial_admin()

        async with _TestSessionFactory() as session:
            result = await session.execute(
                select(User).where(User.username == "admin")
            )
            admin = result.scalar_one()
            assert admin.role == "ADMIN"
            await session.delete(admin)
            await session.commit()


# ===========================================================================
# Tests
# ===========================================================================

class TestLoginSuccess:
    """POST /auth/login with valid credentials."""

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_test_user(self):
        await _create_user("test_login_ok", "Password1234!", role="INVESTIGATOR")

    async def test_login_success(self, app_client: AsyncClient):
        """200 OK + tokens in cookies + TokenResponse body."""
        resp = await _login(app_client, "test_login_ok", "Password1234!")
        assert resp.status_code == 200, resp.text

        body = resp.json()
        assert body["username"] == "test_login_ok"
        assert body["role"] == "INVESTIGATOR"
        assert "access_token" not in body
        assert body["token_type"] == "bearer"

        # Cookies must be set
        assert "access_token" in resp.cookies
        assert "refresh_token" in resp.cookies


class TestLoginWrongPassword:
    """POST /auth/login with wrong password returns 401."""

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_test_user(self):
        await _create_user("test_bad_pass", "GoodPassword1!", role="AUDITOR")

    async def test_login_wrong_password(self, app_client: AsyncClient):
        resp = await _login(app_client, "test_bad_pass", "WrongPassword999!")
        assert resp.status_code == 401


class TestLoginLockout:
    """5 consecutive failures should lock the account; 6th returns 423."""

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_test_user(self):
        await _create_user("test_lockout", "LockMeOut1!", role="INVESTIGATOR")

    async def test_login_lockout(self, app_client: AsyncClient):
        # 5 consecutive failures
        for _ in range(5):
            resp = await _login(app_client, "test_lockout", "WrongPassword!")
            assert resp.status_code == 401

        # 6th attempt — account is locked
        resp = await _login(app_client, "test_lockout", "LockMeOut1!")
        assert resp.status_code == 423, (
            f"Expected 423 Locked after lockout, got {resp.status_code}: {resp.text}"
        )


class TestJwtRequired:
    """Accessing a protected route without a token returns 401."""

    async def test_jwt_required(self, app_client: AsyncClient):
        resp = await app_client.get("/api/v1/users/me")
        assert resp.status_code == 401


class TestRbacWrongRole:
    """INVESTIGATOR accessing ADMIN-only route returns 403."""

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_investigator(self):
        await _create_user("test_rbac_inv", "RbacPass123!", role="INVESTIGATOR")

    async def test_rbac_wrong_role(self, app_client: AsyncClient):
        # Login as INVESTIGATOR
        resp = await _login(app_client, "test_rbac_inv", "RbacPass123!")
        assert resp.status_code == 200

        # Try to list all users (ADMIN only)
        resp = await app_client.get(
            "/api/v1/users",
            cookies=resp.cookies,
        )
        assert resp.status_code == 403


class TestAuditChainIntact:
    """After login events, GET /audit/verify returns chain_intact=true."""

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_auditor(self):
        await _create_user("test_auditor", "AuditorPass1!", role="AUDITOR")

    async def test_audit_chain_intact(self, app_client: AsyncClient, tmp_path, monkeypatch):
        from app.config import settings
        from app.core.report_signing import canonical_json, verify_signature

        monkeypatch.setattr(
            settings,
            "REPORT_SIGNING_KEY_PATH",
            str(tmp_path / "audit-signing.pem"),
        )
        # Generate some audit events via login
        login_resp = await _login(app_client, "test_auditor", "AuditorPass1!")
        assert login_resp.status_code == 200

        cookies = login_resp.cookies

        resp = await app_client.get("/api/v1/audit/verify", cookies=cookies)
        assert resp.status_code == 200

        body = resp.json()
        assert body["chain_intact"] is True
        assert body["total_entries"] >= 1

        checkpoint_response = await app_client.post(
            "/api/v1/audit/signed-checkpoint",
            cookies=cookies,
        )
        assert checkpoint_response.status_code == 200
        checkpoint = checkpoint_response.json()
        assert checkpoint["checkpoint"]["chain_intact"] is True
        assert verify_signature(
            canonical_json(checkpoint["checkpoint"]),
            checkpoint["signature"],
            checkpoint["trusted_key_fingerprint_sha256"],
        )


class TestAuditTamperDetection:
    """
    Directly UPDATE audit_logs SET entry_hash='tampered...' — verify endpoint
    should return broken_at_seq_id.

    Note: SQLite does not enforce the PL/pgSQL immutability trigger.
    The trigger only runs on PostgreSQL.  This test verifies the Python-level
    hash recomputation logic by directly manipulating the ORM object in a
    test-only bypass.
    """

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_auditor_tamper(self):
        await _create_user("test_auditor_tamper", "TamperPass1!", role="AUDITOR")

    async def test_audit_tamper_detection(self, app_client: AsyncClient):
        from app.db.models import AuditLog
        from sqlalchemy import select, update

        # Login to generate at least one audit row
        login_resp = await _login(app_client, "test_auditor_tamper", "TamperPass1!")
        assert login_resp.status_code == 200
        cookies = login_resp.cookies

        # Tamper: directly UPDATE the first audit_log row's entry_hash in the DB.
        # On SQLite the trigger doesn't block this, which lets us test the Python
        # chain verification logic.
        async with _TestSessionFactory() as session:
            result = await session.execute(
                select(AuditLog).order_by(AuditLog.seq_id.asc()).limit(1)
            )
            first_entry: AuditLog | None = result.scalar_one_or_none()
            assert first_entry is not None

            tampered_seq_id = first_entry.seq_id

            # Use raw UPDATE to bypass SQLAlchemy's ORM immutability layer
            await session.execute(
                update(AuditLog)
                .where(AuditLog.seq_id == tampered_seq_id)
                .values(entry_hash="a" * 64)
            )
            await session.commit()

        # Now verify — should detect the tamper
        resp = await app_client.get("/api/v1/audit/verify", cookies=cookies)
        assert resp.status_code == 200

        body = resp.json()
        assert body["chain_intact"] is False
        assert body["broken_at_seq_id"] == tampered_seq_id


class TestRefreshLogout:
    """Token refresh and logout happy paths."""

    @pytest_asyncio.fixture(autouse=True, scope="class")
    async def create_refresh_user(self):
        await _create_user("test_refresh", "RefreshPass1!", role="INVESTIGATOR")

    async def test_refresh_token(self, app_client: AsyncClient):
        login_resp = await _login(app_client, "test_refresh", "RefreshPass1!")
        assert login_resp.status_code == 200

        refresh_resp = await app_client.post(
            "/api/v1/auth/refresh",
            cookies=login_resp.cookies,
        )
        assert refresh_resp.status_code == 200
        body = refresh_resp.json()
        assert "access_token" not in body
        assert body["token_type"] == "bearer"
        # New cookies must be set
        assert "access_token" in refresh_resp.cookies

    async def test_logout(self, app_client: AsyncClient):
        login_resp = await _login(app_client, "test_refresh", "RefreshPass1!")
        assert login_resp.status_code == 200

        logout_resp = await app_client.post(
            "/api/v1/auth/logout",
            cookies=login_resp.cookies,
        )
        assert logout_resp.status_code == 204

        # After logout the cookies should be cleared (max-age=0 or deleted)
        # httpx stores Set-Cookie deletions as empty strings or missing
        access_cookie = logout_resp.cookies.get("access_token", "CLEARED")
        assert access_cookie in ("", "CLEARED", None)
