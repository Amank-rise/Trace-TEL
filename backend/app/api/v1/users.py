"""
TRACE-TEL — User management routes.

POST /api/v1/users          — Create user (ADMIN only)
GET  /api/v1/users          — List all users (ADMIN only)
GET  /api/v1/users/me       — Get current user profile (all roles)
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import log_event
from app.core.rbac import get_current_user, require_role
from app.core.security import hash_password
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import UserCreate, UserResponse

router = APIRouter(prefix="/api/v1/users", tags=["Users"])


# ---------------------------------------------------------------------------
# POST /api/v1/users  (ADMIN only)
# ---------------------------------------------------------------------------
@router.post(
    "",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new user account (ADMIN only)",
)
async def create_user(
    body: UserCreate,
    request: Request,
    current_user: User = Depends(require_role("ADMIN")),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    # Check for duplicate username
    result = await db.execute(select(User).where(User.username == body.username))
    if result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{body.username}' is already taken.",
        )

    new_user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        full_name=body.full_name,
        role=body.role,
        is_active=True,
        failed_attempts=0,
    )
    db.add(new_user)
    await db.flush()

    client_ip = (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or (request.client.host if request.client else None)
    )
    await log_event(
        db=db,
        action_type="USER_CREATE",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=client_ip,
        target_resource=f"/api/v1/users/{new_user.user_id}",
        context={"new_username": body.username, "new_role": body.role},
    )

    return UserResponse.model_validate(new_user)


# ---------------------------------------------------------------------------
# GET /api/v1/users  (ADMIN only)
# ---------------------------------------------------------------------------
@router.get(
    "",
    response_model=list[UserResponse],
    summary="List all user accounts (ADMIN only)",
)
async def list_users(
    current_user: User = Depends(require_role("ADMIN")),
    db: AsyncSession = Depends(get_db),
) -> list[UserResponse]:
    result = await db.execute(select(User).order_by(User.created_at))
    users = result.scalars().all()
    return [UserResponse.model_validate(u) for u in users]


# ---------------------------------------------------------------------------
# GET /api/v1/users/me  (all authenticated roles)
# ---------------------------------------------------------------------------
@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the currently authenticated user's profile",
)
async def get_me(
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    return UserResponse.model_validate(current_user)
