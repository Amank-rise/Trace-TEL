"""
TRACE-TEL — Case management routes.

POST /api/v1/cases                       — Create case (SUPERVISOR+)
GET  /api/v1/cases                       — List cases current user is a member of
GET  /api/v1/cases/{case_id}             — Get case details (case member)
POST /api/v1/cases/{case_id}/members     — Add member to case (SUPERVISOR+)
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import log_event
from app.core.rbac import get_current_user, require_case_access, require_min_role
from app.db.models import Case, CaseMember, User
from app.db.session import get_db
from app.schemas.auth import AddCaseMemberRequest, CaseCreate, CaseResponse

router = APIRouter(prefix="/api/v1/cases", tags=["Cases"])


# ---------------------------------------------------------------------------
# POST /api/v1/cases  (SUPERVISOR+)
# ---------------------------------------------------------------------------
@router.post(
    "",
    response_model=CaseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new investigation case (SUPERVISOR+)",
)
async def create_case(
    body: CaseCreate,
    request: Request,
    current_user: User = Depends(require_min_role("SUPERVISOR")),
    db: AsyncSession = Depends(get_db),
) -> CaseResponse:
    # Duplicate case_number check
    result = await db.execute(
        select(Case).where(Case.case_number == body.case_number)
    )
    if result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Case number '{body.case_number}' already exists.",
        )

    new_case = Case(
        case_number=body.case_number,
        title=body.title,
        description=body.description,
        status="OPEN",
        created_by=current_user.user_id,
        retention_until=body.retention_until,
    )
    db.add(new_case)
    await db.flush()  # populate case_id before adding membership

    # Auto-add creator as LEAD
    membership = CaseMember(
        case_id=new_case.case_id,
        user_id=current_user.user_id,
        case_role="LEAD",
    )
    db.add(membership)
    await db.flush()

    client_ip = (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or (request.client.host if request.client else None)
    )
    await log_event(
        db=db,
        action_type="CASE_CREATE",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=client_ip,
        target_resource=f"/api/v1/cases/{new_case.case_id}",
        context={"case_number": body.case_number, "title": body.title},
    )

    return CaseResponse.model_validate(new_case)


# ---------------------------------------------------------------------------
# GET /api/v1/cases  (all roles)
# ---------------------------------------------------------------------------
@router.get(
    "",
    response_model=list[CaseResponse],
    summary="List investigation cases visible to the current user",
)
async def list_cases(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CaseResponse]:
    """
    ADMIN and SUPERVISOR see all cases.
    Other roles see only cases they are members of.
    """
    if current_user.role in ("ADMIN", "SUPERVISOR"):
        result = await db.execute(select(Case).order_by(Case.created_at.desc()))
        cases = result.scalars().all()
    else:
        result = await db.execute(
            select(Case)
            .join(CaseMember, CaseMember.case_id == Case.case_id)
            .where(CaseMember.user_id == current_user.user_id)
            .order_by(Case.created_at.desc())
        )
        cases = result.scalars().all()

    return [CaseResponse.model_validate(c) for c in cases]


# ---------------------------------------------------------------------------
# GET /api/v1/cases/{case_id}  (case member)
# ---------------------------------------------------------------------------
@router.get(
    "/{case_id}",
    response_model=CaseResponse,
    summary="Get investigation case details",
)
async def get_case(
    case_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> CaseResponse:
    result = await db.execute(select(Case).where(Case.case_id == case_id))
    case: Case | None = result.scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found.")
    return CaseResponse.model_validate(case)


# ---------------------------------------------------------------------------
# POST /api/v1/cases/{case_id}/members  (SUPERVISOR+)
# ---------------------------------------------------------------------------
@router.post(
    "/{case_id}/members",
    status_code=status.HTTP_201_CREATED,
    summary="Add a member to an investigation case (SUPERVISOR+)",
)
async def add_case_member(
    body: AddCaseMemberRequest,
    request: Request,
    case_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_min_role("SUPERVISOR")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    # Verify case exists
    result = await db.execute(select(Case).where(Case.case_id == case_id))
    case: Case | None = result.scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found.")

    # Verify target user exists
    result = await db.execute(select(User).where(User.user_id == body.user_id))
    target_user: User | None = result.scalar_one_or_none()
    if target_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    # Check for existing membership
    result = await db.execute(
        select(CaseMember).where(
            CaseMember.case_id == case_id,
            CaseMember.user_id == body.user_id,
        )
    )
    existing: CaseMember | None = result.scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is already a member of this case.",
        )

    membership = CaseMember(
        case_id=case_id,
        user_id=body.user_id,
        case_role=body.case_role,
    )
    db.add(membership)
    await db.flush()

    client_ip = (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or (request.client.host if request.client else None)
    )
    await log_event(
        db=db,
        action_type="CASE_MEMBER_ADD",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=client_ip,
        target_resource=f"/api/v1/cases/{case_id}/members",
        context={
            "added_user_id": str(body.user_id),
            "added_username": target_user.username,
            "case_role": body.case_role,
        },
    )

    return {
        "case_id": str(case_id),
        "user_id": str(body.user_id),
        "case_role": body.case_role,
    }
