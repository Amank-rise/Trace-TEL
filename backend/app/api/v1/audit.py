"""
TRACE-TEL — Audit log routes.

GET /api/v1/audit/logs    — Paginated audit log (AUDITOR+)
GET /api/v1/audit/verify  — Recompute full hash chain, return integrity result
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import GENESIS_HASH
from app.core.rbac import require_min_role
from app.core.security import compute_audit_entry_hash
from app.db.models import AuditLog, User
from app.db.session import get_db
from app.schemas.auth import AuditLogResponse, AuditVerifyResponse

router = APIRouter(prefix="/api/v1/audit", tags=["Audit"])


# ---------------------------------------------------------------------------
# GET /api/v1/audit/logs  (AUDITOR+)
# ---------------------------------------------------------------------------
@router.get(
    "/logs",
    response_model=list[AuditLogResponse],
    summary="Retrieve paginated audit log entries (AUDITOR+)",
)
async def get_audit_logs(
    page: int = Query(default=1, ge=1, description="1-based page number"),
    page_size: int = Query(default=50, ge=1, le=500, description="Rows per page"),
    current_user: User = Depends(require_min_role("AUDITOR")),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLogResponse]:
    offset = (page - 1) * page_size
    result = await db.execute(
        select(AuditLog)
        .order_by(AuditLog.seq_id.desc())
        .offset(offset)
        .limit(page_size)
    )
    logs = result.scalars().all()
    return [AuditLogResponse.model_validate(entry) for entry in logs]


# ---------------------------------------------------------------------------
# GET /api/v1/audit/verify  (AUDITOR+)
# ---------------------------------------------------------------------------
@router.get(
    "/verify",
    response_model=AuditVerifyResponse,
    summary="Verify the integrity of the entire audit hash chain",
)
async def verify_audit_chain(
    current_user: User = Depends(require_min_role("AUDITOR")),
    db: AsyncSession = Depends(get_db),
) -> AuditVerifyResponse:
    """
    Recompute ``entry_hash`` for every audit log entry in ascending ``seq_id``
    order and compare against the stored value.

    Returns:
      - ``{"chain_intact": true, "total_entries": N}`` — all hashes match.
      - ``{"chain_intact": false, "broken_at_seq_id": X, "total_entries": N}``
        — first mismatch found at ``seq_id = X``.

    This is an O(N) scan over the entire audit_logs table.  For very large
    deployments consider running this as a background job and caching the
    result; for a forensic investigator workstation the full scan is acceptable.
    """
    # Fetch all entries ordered by seq_id ascending
    result = await db.execute(
        select(AuditLog).order_by(AuditLog.seq_id.asc())
    )
    entries: list[AuditLog] = list(result.scalars().all())

    total = len(entries)
    prev_hash = GENESIS_HASH

    for entry in entries:
        # Normalise actor_id to str | None
        actor_id_str = str(entry.actor_id) if entry.actor_id is not None else None

        # Recompute expected hash
        expected_hash = compute_audit_entry_hash(
            seq_id=entry.seq_id,
            event_time_utc=entry.event_time_utc,
            actor_id=actor_id_str,
            action_type=entry.action_type,
            target_resource=entry.target_resource,
            outcome=entry.outcome or "",
            context_json=entry.context_json or {},
            prev_entry_hash=prev_hash,
        )

        if expected_hash != entry.entry_hash:
            return AuditVerifyResponse(
                chain_intact=False,
                total_entries=total,
                broken_at_seq_id=entry.seq_id,
            )

        prev_hash = entry.entry_hash

    return AuditVerifyResponse(chain_intact=True, total_entries=total)
