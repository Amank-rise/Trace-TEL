"""
TRACE-TEL Forensic Analysis Platform — FastAPI Application Entry Point

Security note: CORS is intentionally restricted to localhost origins only.
Wildcard origins are explicitly forbidden to maintain forensic admissibility.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings


# ---------------------------------------------------------------------------
# Lifespan — startup/shutdown
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
    """
    Application lifespan context manager.

    Startup:
      1. Verify the database is reachable; Alembic owns all schema changes.
      2. Seed an initial ADMIN user if the users table is empty, using an
         explicitly configured INITIAL_ADMIN_PASSWORD.

    Shutdown:
      - Nothing special required; SQLAlchemy disposes connection pools cleanly.
    """
    from app.db.session import init_db

    from app.core.report_signing import initialize_report_signing_key

    initialize_report_signing_key()
    await init_db()
    await _seed_initial_admin()

    yield  # --- application is running ---


async def _seed_initial_admin() -> None:
    """
    Create an ADMIN user with username ``admin`` if no users exist yet.

    The password must be explicitly configured for a fresh database. There is
    intentionally no built-in bootstrap credential.
    """
    from sqlalchemy import func, select

    from app.core.security import hash_password
    from app.db.models import User
    from app.db.session import get_db

    async for db in get_db():
        result = await db.execute(select(func.count()).select_from(User))
        count: int = result.scalar_one()

        if count == 0:
            initial_password = settings.INITIAL_ADMIN_PASSWORD or ""
            if (
                len(initial_password) < 16
                or not any(char.islower() for char in initial_password)
                or not any(char.isupper() for char in initial_password)
                or not any(char.isdigit() for char in initial_password)
                or not any(not char.isalnum() for char in initial_password)
            ):
                raise RuntimeError(
                    "A unique INITIAL_ADMIN_PASSWORD of at least 16 characters, "
                    "including lowercase, uppercase, numeric, and special characters, "
                    "is required to initialise an empty database."
                )
            admin = User(
                username="admin",
                password_hash=hash_password(initial_password),
                full_name="System Administrator",
                role="ADMIN",
                is_active=True,
                failed_attempts=0,
            )
            db.add(admin)
            # get_db() commits on clean exit


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------
app = FastAPI(
    title="TRACE-TEL Forensic Analysis API",
    description=(
        "Air-gapped, offline-first CDR/IPDR/Tower Dump forensic analysis platform "
        "for law-enforcement investigators. 100% local — no external network calls."
    ),
    version=settings.APP_VERSION,
    debug=False,
    docs_url="/api/docs" if settings.EXPOSE_API_DOCS else None,
    redoc_url="/api/redoc" if settings.EXPOSE_API_DOCS else None,
    openapi_url="/api/openapi.json" if settings.EXPOSE_API_DOCS else None,
    license_info={"name": "Proprietary — Law Enforcement Use Only"},
    lifespan=lifespan,
)

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; base-uri 'self'; object-src 'none'; "
    "frame-ancestors 'none'; form-action 'self'; "
    "script-src 'self' blob:; worker-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'"
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        if origin not in settings.ALLOWED_ORIGINS:
            return JSONResponse(
                status_code=403,
                content={"detail": "Missing or untrusted Origin header."},
            )

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            request_size = int(content_length)
        except ValueError:
            return JSONResponse(
                status_code=400,
                content={"detail": "Invalid Content-Length header."},
            )
        content_type = request.headers.get("content-type", "").lower()
        max_request_bytes = (
            settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024 + 1024 * 1024
            if content_type.startswith("multipart/form-data")
            else 1024 * 1024
        )
        if request_size < 0 or request_size > max_request_bytes:
            return JSONResponse(
                status_code=413,
                content={"detail": "Request body exceeds the configured size limit."},
            )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
    )
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy", CONTENT_SECURITY_POLICY
    )
    if request.url.path.startswith("/api/"):
        response.headers.setdefault(
            "Cache-Control", "no-store, no-cache, must-revalidate"
        )
        response.headers.setdefault("Pragma", "no-cache")
    return response

# ---------------------------------------------------------------------------
# CORS — localhost only. Never use allow_origins=["*"] in this application.
# Forensic requirement: requests must originate from the analyst's own machine.
# ---------------------------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Accept", "X-CSRF-Token", "X-Requested-With"],
)

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------
from app.api.v1.auth import router as auth_router        # noqa: E402
from app.api.v1.users import router as users_router      # noqa: E402
from app.api.v1.cases import router as cases_router      # noqa: E402
from app.api.v1.audit import router as audit_router      # noqa: E402
from app.api.v1.demo import router as demo_router        # noqa: E402
from app.api.v1.evidence import router as evidence_router  # noqa: E402
from app.api.v1.analytics import router as analytics_router  # noqa: E402
from app.api.v1.reports import router as reports_router  # noqa: E402

app.include_router(auth_router)
app.include_router(users_router)
app.include_router(cases_router)
app.include_router(audit_router)
app.include_router(demo_router)
app.include_router(evidence_router)
app.include_router(analytics_router)
app.include_router(reports_router)


# ---------------------------------------------------------------------------
# Health endpoint — used by Docker healthcheck and integration tests
# ---------------------------------------------------------------------------
@app.get(
    "/api/v1/health",
    tags=["System"],
    summary="Health check",
    response_description="Application status and version",
)
async def health() -> dict:
    """
    Returns service status, version, and deployment mode.
    Always returns ``"mode": "AIR-GAPPED LOCAL"`` to confirm the application
    is running in isolated forensic mode.
    """
    return {
        "status": "ok",
        "version": settings.APP_VERSION,
        "mode": "AIR-GAPPED LOCAL",
    }
