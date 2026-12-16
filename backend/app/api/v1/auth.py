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
from app.core.mfa import (
    build_otpauth_uri,
    delete_mfa_record,
    generate_totp_secret,
    get_mfa_record,
    save_mfa_record,
    verify_totp_code,
)
from app.core.rbac import get_current_user
from app.core.security import (
    _extract_token_jti_exp,
    check_rate_limit,
    create_access_token,
    create_refresh_token,
    decode_token,
    revoke_token,
    verify_password,
)
from app.config import settings
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import (
    LoginRequest,
    MfaCodeRequest,
    MfaSetupResponse,
    MfaStatusResponse,
    RefreshResponse,
    TokenResponse,
)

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
    response.delete_cookie(
        "access_token",
        httponly=True,
        samesite="strict",
        secure=settings.AUTH_COOKIE_SECURE,
    )
    response.delete_cookie(
        "refresh_token",
        httponly=True,
        samesite="strict",
        secure=settings.AUTH_COOKIE_SECURE,
    )


def _get_client_ip(request: Request) -> str | None:
    import ipaddress

    peer_ip = request.client.host if request.client else None
    if not peer_ip or peer_ip not in settings.TRUSTED_PROXY_IPS:
        return peer_ip
    forwarded_for = request.headers.get("X-Forwarded-For")
    if not forwarded_for:
        return peer_ip

    try:
        chain = [
            str(ipaddress.ip_address(value.strip()))
            for value in forwarded_for.split(",")
        ]
    except ValueError:
        return peer_ip

    current_ip = peer_ip
    for candidate in reversed(chain):
        if current_ip not in settings.TRUSTED_PROXY_IPS:
            break
        current_ip = candidate
    return current_ip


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
    rate_key = f"login:{client_ip or 'unknown'}"
    if not check_rate_limit(rate_key, settings.LOGIN_RATE_LIMIT_PER_MINUTE, window_seconds=60):
        await log_event(
            db=db,
            action_type="LOGIN_RATE_LIMITED",
            outcome="DENIED",
            actor_username=body.username,
            client_ip=client_ip,
            target_resource="/api/v1/auth/login",
            context={"reason": "ip_rate_limit_exceeded"},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts from this IP. Please wait one minute and retry.",
            headers={"Retry-After": "60"},
        )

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

    mfa_record = get_mfa_record(user.user_id)
    if (
        settings.REQUIRE_MFA_FOR_PRIVILEGED_ROLES
        and user.role in {"ADMIN", "SUPERVISOR"}
        and not (mfa_record and mfa_record.get("enabled"))
    ):
        await log_event(
            db=db,
            action_type="LOGIN_MFA_ENROLLMENT_REQUIRED",
            outcome="DENIED",
            actor_id=user.user_id,
            actor_username=user.username,
            actor_role=user.role,
            client_ip=client_ip,
            target_resource="/api/v1/auth/login",
            context={},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "MFA enrollment is required for this account. An administrator must "
                "temporarily disable the enforcement setting, enroll the account, "
                "and then re-enable enforcement."
            ),
        )
    if mfa_record and mfa_record.get("enabled"):
        if not body.totp_code:
            await log_event(
                db=db,
                action_type="LOGIN_MFA_REQUIRED",
                outcome="DENIED",
                actor_id=user.user_id,
                actor_username=user.username,
                actor_role=user.role,
                client_ip=client_ip,
                target_resource="/api/v1/auth/login",
                context={},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="MFA_REQUIRED",
            )
        if not verify_totp_code(mfa_record["secret"], body.totp_code):
            await _fail("Invalid 2FA authenticator code.")

    # ------------------------------------------------------------------
    # Success — reset lockout state, issue tokens
    # ------------------------------------------------------------------
    user.failed_attempts = 0
    user.locked_until = None
    await db.flush()

    for cookie_name in ("access_token", "refresh_token"):
        previous_token = request.cookies.get(cookie_name)
        if previous_token:
            jti, expiry = _extract_token_jti_exp(previous_token)
            revoke_token(jti, expiry)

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

    # Rotate refresh token as single-use by revoking the consumed jti immediately
    revoke_token(payload.get("jti"), payload.get("exp"))

    token_data = {
        "sub": payload["sub"],
        "username": payload.get("username"),
        "role": payload.get("role"),
    }
    new_access = create_access_token(token_data)
    new_refresh = create_refresh_token(token_data)

    _set_auth_cookies(response, new_access, new_refresh)

    client_ip = _get_client_ip(request)
    rate_key = f"login:{client_ip or 'unknown'}"
    if not check_rate_limit(rate_key, settings.LOGIN_RATE_LIMIT_PER_MINUTE, window_seconds=60):
        await log_event(
            db=db,
            action_type="LOGIN_RATE_LIMITED",
            outcome="DENIED",
            actor_username=body.username,
            client_ip=client_ip,
            target_resource="/api/v1/auth/login",
            context={"reason": "ip_rate_limit_exceeded"},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts from this IP. Please wait one minute and retry.",
            headers={"Retry-After": "60"},
        )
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
    for cookie_name in ("access_token", "refresh_token"):
        raw_token = request.cookies.get(cookie_name)
        if raw_token:
            jti, exp = _extract_token_jti_exp(raw_token)
            revoke_token(jti, exp)
    _clear_auth_cookies(response)

    client_ip = _get_client_ip(request)
    rate_key = f"login:{client_ip or 'unknown'}"
    if not check_rate_limit(rate_key, settings.LOGIN_RATE_LIMIT_PER_MINUTE, window_seconds=60):
        await log_event(
            db=db,
            action_type="LOGIN_RATE_LIMITED",
            outcome="DENIED",
            actor_username=body.username,
            client_ip=client_ip,
            target_resource="/api/v1/auth/login",
            context={"reason": "ip_rate_limit_exceeded"},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts from this IP. Please wait one minute and retry.",
            headers={"Retry-After": "60"},
        )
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


# ---------------------------------------------------------------------------
# TOTP 2FA endpoints
# ---------------------------------------------------------------------------
@router.get("/mfa/status", response_model=MfaStatusResponse)
async def mfa_status(
    current_user: User = Depends(get_current_user),
) -> MfaStatusResponse:
    record = get_mfa_record(current_user.user_id)
    return MfaStatusResponse(enabled=bool(record and record.get("enabled")))


@router.post("/mfa/setup", response_model=MfaSetupResponse)
async def mfa_setup(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MfaSetupResponse:
    secret = generate_totp_secret()
    save_mfa_record(current_user.user_id, secret=secret, enabled=False)
    await log_event(
        db=db,
        action_type="MFA_SETUP_INITIATED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=_get_client_ip(request),
        target_resource="/api/v1/auth/mfa/setup",
        context={},
    )
    return MfaSetupResponse(
        secret=secret,
        otpauth_uri=build_otpauth_uri(current_user.username, secret),
    )


@router.post("/mfa/verify", response_model=MfaStatusResponse)
async def mfa_verify_enable(
    body: MfaCodeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MfaStatusResponse:
    record = get_mfa_record(current_user.user_id)
    if not record or not record.get("secret"):
        raise HTTPException(
            status_code=400, detail="Run MFA setup first to generate a secret key."
        )
    if not verify_totp_code(record["secret"], body.code):
        raise HTTPException(status_code=400, detail="Invalid 6-digit authenticator code.")
    save_mfa_record(current_user.user_id, secret=record["secret"], enabled=True)
    await log_event(
        db=db,
        action_type="MFA_ENABLED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=_get_client_ip(request),
        target_resource="/api/v1/auth/mfa/verify",
        context={},
    )
    return MfaStatusResponse(enabled=True)


@router.post("/mfa/disable", response_model=MfaStatusResponse)
async def mfa_disable(
    body: MfaCodeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MfaStatusResponse:
    record = get_mfa_record(current_user.user_id)
    if not record or not record.get("enabled"):
        delete_mfa_record(current_user.user_id)
        return MfaStatusResponse(enabled=False)
    if not verify_totp_code(record["secret"], body.code):
        raise HTTPException(status_code=400, detail="Invalid 6-digit authenticator code.")
    delete_mfa_record(current_user.user_id)
    await log_event(
        db=db,
        action_type="MFA_DISABLED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=_get_client_ip(request),
        target_resource="/api/v1/auth/mfa/disable",
        context={},
    )
    return MfaStatusResponse(enabled=False)
