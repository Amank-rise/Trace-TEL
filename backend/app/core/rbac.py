"""
TRACE-TEL — Role-Based Access Control (RBAC) FastAPI dependencies.

Provides:
  - ``get_current_user``: extracts + validates the JWT from the HttpOnly
    ``access_token`` cookie and returns the authenticated User ORM object.
  - ``require_role(*roles)``: factory returning a dependency that restricts
    access to users whose role is in *roles*.
  - ``require_case_access``: dependency verifying the current user has at
    least VIEWER access to the case.
  - ``require_case_role(min_role)``: factory for a fixed minimum case role.
    ADMIN and SUPERVISOR bypass the case-level ACL.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Callable

from fastapi import Cookie, Depends, HTTPException, Path, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import CaseMember, User
from app.db.session import get_db
from app.core.security import decode_token

# ---------------------------------------------------------------------------
# Role hierarchy — higher number = higher privilege
# ---------------------------------------------------------------------------
ROLE_HIERARCHY: dict[str, int] = {
    "ADMIN": 4,
    "SUPERVISOR": 3,
    "INVESTIGATOR": 2,
    "AUDITOR": 1,
}

# Case-role hierarchy for case ACL checks
CASE_ROLE_HIERARCHY: dict[str, int] = {
    "LEAD": 3,
    "ANALYST": 2,
    "VIEWER": 1,
}


# ---------------------------------------------------------------------------
# Primary authentication dependency
# ---------------------------------------------------------------------------

async def get_current_user(
    access_token: str | None = Cookie(default=None),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Decode the ``access_token`` HttpOnly cookie and return the matching User.

    Raises:
      - ``401 Unauthorized`` — token missing, invalid, or expired.
      - ``401 Unauthorized`` — user not found or inactive.
      - ``423 Locked``       — account locked due to failed login attempts.
    """
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. No access token provided.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_token(access_token)  # raises 401 on invalid/expired

    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type. Expected access token.",
        )

    user_id_str: str | None = payload.get("sub")
    if not user_id_str:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token payload missing subject claim.",
        )

    try:
        user_id = uuid.UUID(user_id_str)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user identifier in token.",
        ) from exc

    result = await db.execute(select(User).where(User.user_id == user_id))
    user: User | None = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found.",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is disabled.",
        )

    if user.locked_until is not None:
        now = datetime.now(tz=timezone.utc)
        # locked_until may be timezone-aware or naive depending on DB driver
        locked_until = user.locked_until
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(tzinfo=timezone.utc)
        if now < locked_until:
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail=(
                    f"Account is locked until {locked_until.isoformat()}. "
                    "Contact your administrator."
                ),
            )

    return user


# ---------------------------------------------------------------------------
# Role gate factory
# ---------------------------------------------------------------------------

def require_role(*roles: str) -> Callable:
    """
    Return a FastAPI dependency that permits only users whose role is in
    *roles*.

    Usage::

        @router.post("/admin/action", dependencies=[Depends(require_role("ADMIN"))])
        async def admin_action(): ...

        # Or as a dependency with the user object:
        @router.get("/report")
        async def report(user: User = Depends(require_role("ADMIN", "SUPERVISOR"))): ...
    """
    async def _check(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Role '{current_user.role}' is not authorised for this action. "
                    f"Required: {', '.join(roles)}."
                ),
            )
        return current_user

    return _check


def require_min_role(min_role: str) -> Callable:
    """
    Return a FastAPI dependency that permits users with role >= *min_role*
    in the ROLE_HIERARCHY.

    Usage::

        @router.post("/cases")
        async def create_case(user: User = Depends(require_min_role("SUPERVISOR"))): ...
    """
    min_level = ROLE_HIERARCHY.get(min_role, 0)

    async def _check(current_user: User = Depends(get_current_user)) -> User:
        user_level = ROLE_HIERARCHY.get(current_user.role, 0)
        if user_level < min_level:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Role '{current_user.role}' is insufficient. "
                    f"Minimum required: '{min_role}'."
                ),
            )
        return current_user

    return _check


# ---------------------------------------------------------------------------
# Case-level ACL dependency
# ---------------------------------------------------------------------------

async def get_user_case_role(
    db: AsyncSession,
    current_user: User,
    case_id: uuid.UUID,
) -> str | None:
    """Return the user's effective case role ('SUPERVISOR', 'ADMIN', or member case_role)."""
    if current_user.role == "SUPERVISOR":
        return "SUPERVISOR"
    if current_user.role == "ADMIN" and not settings.STRICT_ADMIN_CASE_ISOLATION:
        return "ADMIN"
    result = await db.execute(
        select(CaseMember.case_role).where(
            CaseMember.case_id == case_id,
            CaseMember.user_id == current_user.user_id,
        )
    )
    return result.scalar_one_or_none()


async def _check_case_access(
    case_id: uuid.UUID,
    min_role: str,
    current_user: User,
    db: AsyncSession,
) -> User:
    if current_user.role == "SUPERVISOR":
        return current_user
    if current_user.role == "ADMIN" and not settings.STRICT_ADMIN_CASE_ISOLATION:
        return current_user

    result = await db.execute(
        select(CaseMember).where(
            CaseMember.case_id == case_id,
            CaseMember.user_id == current_user.user_id,
        )
    )
    membership: CaseMember | None = result.scalar_one_or_none()

    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this case.",
        )

    member_level = CASE_ROLE_HIERARCHY.get(membership.case_role, 0)
    required_level = CASE_ROLE_HIERARCHY.get(min_role, 0)

    if member_level < required_level:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Case role '{membership.case_role}' is insufficient. "
                f"Minimum required: '{min_role}'."
            ),
        )

    return current_user


async def require_case_access(
    case_id: uuid.UUID = Path(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Require VIEWER access without allowing callers to lower the threshold."""
    return await _check_case_access(case_id, "VIEWER", current_user, db)


def require_case_role(min_role: str) -> Callable:
    """Return a dependency requiring a fixed minimum case role."""
    if min_role not in CASE_ROLE_HIERARCHY:
        raise ValueError(f"Unknown case role: {min_role}")

    async def _check(
        case_id: uuid.UUID = Path(...),
        current_user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ) -> User:
        return await _check_case_access(case_id, min_role, current_user, db)

    return _check
