"""
TRACE-TEL — Authentication routes.

POST /api/v1/auth/login    — Argon2id credential check, JWT cookie issue
POST /api/v1/auth/refresh  — Refresh token rotation
POST /api/v1/auth/logout   — Cookie clear + audit log
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import log_event
from app.core.rbac import get_current_user
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.config import settings
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import LoginRequest, RefreshResponse, TokenResponse

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])

# ---------------------------------------------------------------------------
# Cookie configuration helpers
# ---------------------------------------------------------------------------
_COOKIE_KWARGS = dict(
    httponly=True,
    samesite="strict",
    secure=settings.AUTH_COOKIE_SECURE,
)


def _set_auth_cookies(
    response: Response, access_token: str, refresh_token: str
) -> None:
    response.set_cookie(
        key="access_token",
        value=access_token,
        max_age=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        **_COOKIE_KWARGS,
    )
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        max_age=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600,
        **_COOKIE_KWARGS,
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie("access_token", httponly=True, samesite="strict")
    response.delete_cookie("refresh_token", httponly=True, samesite="strict")


def _get_client_ip(request: Request) -> str | None:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    if request.client:
        return request.client.host
    return None


# ---------------------------------------------------------------------------
# POST /api/v1/auth/login
# ---------------------------------------------------------------------------
@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Authenticate and issue JWT tokens",
    status_code=status.HTTP_200_OK,
)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Validate username/password, enforce account lockout, issue tokens.

    - Credentials verified with Argon2id.
    - After ``ACCOUNT_LOCKOUT_ATTEMPTS`` consecutive failures the account is
      locked for 15 minutes.
    - On success: ``failed_attempts`` reset to 0, tokens set as HttpOnly cookies.
    - Every attempt is recorded in ``audit_logs``.
    """
    client_ip = _get_client_ip(request)

    # ------------------------------------------------------------------
    # Fetch user
    # ------------------------------------------------------------------
    result = await db.execute(select(User).where(User.username == body.username))
    user: User | None = result.scalar_one_or_none()

    async def _fail(detail: str, outcome: str = "DENIED") -> None:
        """Increment failed attempts, optionally lock, then log and raise 401."""
        if user is not None:
            user.failed_attempts += 1
            if user.failed_attempts >= settings.ACCOUNT_LOCKOUT_ATTEMPTS:
                user.locked_until = datetime.now(tz=timezone.utc) + timedelta(minutes=15)
            # Flush so the audit event sees the incremented counter
            await db.flush()

        await log_event(
            db=db,
            action_type="LOGIN_FAIL",
            outcome=outcome,
            actor_username=body.username,
            client_ip=client_ip,
            target_resource="/api/v1/auth/login",
            context={"reason": detail, "username": body.username},
        )
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)

    if user is None:
        await _fail("Invalid username or password.")

    # ------------------------------------------------------------------
    # Check lockout (before verifying password to avoid timing oracle)
    # ------------------------------------------------------------------
    if user.locked_until is not None:
        now = datetime.now(tz=timezone.utc)
        locked_until = user.locked_until
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(tzinfo=timezone.utc)
        if now < locked_until:
            await log_event(
                db=db,
                action_type="LOGIN_FAIL",
                outcome="DENIED",
                actor_id=user.user_id,
                actor_username=user.username,
                actor_role=user.role,
                client_ip=client_ip,
                target_resource="/api/v1/auth/login",
                context={"reason": "account_locked", "locked_until": locked_until.isoformat()},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail=(
                    f"Account locked until {locked_until.isoformat()}. "
                    "Contact your administrator."
                ),
            )

    if not user.is_active:
        await _fail("User account is disabled.")

    # ------------------------------------------------------------------
    # Verify password
    # ------------------------------------------------------------------
    if not verify_password(user.password_hash, body.password):
        await _fail("Invalid username or password.")

    # ------------------------------------------------------------------
    # Success — reset lockout state, issue tokens
    # ------------------------------------------------------------------
    user.failed_attempts = 0
    user.locked_until = None
    await db.flush()

    token_data = {
        "sub": str(user.user_id),
        "username": user.username,
        "role": user.role,
    }
    access_token = create_access_token(token_data)
    refresh_token = create_refresh_token(token_data)

    _set_auth_cookies(response, access_token, refresh_token)

    await log_event(
        db=db,
        action_type="LOGIN_SUCCESS",
        outcome="SUCCESS",
        actor_id=user.user_id,
        actor_username=user.username,
        actor_role=user.role,
        client_ip=client_ip,
        target_resource="/api/v1/auth/login",
        context={},
    )
    # db.commit() is handled by the get_db() dependency context manager

    return TokenResponse(
        user_id=user.user_id,
        username=user.username,
        role=user.role,
    )


# ---------------------------------------------------------------------------
# POST /api/v1/auth/refresh
# ---------------------------------------------------------------------------
@router.post(
    "/refresh",
    response_model=RefreshResponse,
    summary="Rotate tokens using the refresh token cookie",
    status_code=status.HTTP_200_OK,
)
async def refresh_tokens(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> RefreshResponse:
    """
    Validate the ``refresh_token`` HttpOnly cookie and issue a new access token
    plus a rotated refresh token (new cookie replaces old one).
    """
    refresh_token: str | None = request.cookies.get("refresh_token")

    if not refresh_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No refresh token provided.",
        )

    payload = decode_token(refresh_token)  # raises 401 if invalid/expired

    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type. Expected refresh token.",
        )

    token_data = {
        "sub": payload["sub"],
        "username": payload.get("username"),
        "role": payload.get("role"),
    }
    new_access = create_access_token(token_data)
    new_refresh = create_refresh_token(token_data)

    _set_auth_cookies(response, new_access, new_refresh)

    client_ip = _get_client_ip(request)
    await log_event(
        db=db,
        action_type="TOKEN_REFRESH",
        outcome="SUCCESS",
        actor_id=payload.get("sub"),
        actor_username=payload.get("username"),
        actor_role=payload.get("role"),
        client_ip=client_ip,
        target_resource="/api/v1/auth/refresh",
        context={},
    )

    return RefreshResponse()


# ---------------------------------------------------------------------------
# POST /api/v1/auth/logout
# ---------------------------------------------------------------------------
@router.post(
    "/logout",
    summary="Invalidate session by clearing auth cookies",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """
    Clear both HttpOnly auth cookies and write a LOGOUT event to the audit log.
    """
    _clear_auth_cookies(response)

    client_ip = _get_client_ip(request)
    await log_event(
        db=db,
        action_type="LOGOUT",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=client_ip,
        target_resource="/api/v1/auth/logout",
        context={},
    )
