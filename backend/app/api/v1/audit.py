"""
TRACE-TEL — Audit log routes.

GET /api/v1/audit/logs    — Paginated audit log (AUDITOR+)
GET /api/v1/audit/verify  — Recompute full hash chain, return integrity result
"""
from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import GENESIS_HASH
from app.core.audit import log_event
from app.core.rbac import require_min_role
from app.core.report_signing import (
    canonical_json,
    sign_bytes,
    trusted_signing_key_fingerprint,
    verify_signature,
)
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


@router.post(
    "/verify-report",
    summary="Verify a report file against its detached Ed25519 signature",
)
async def verify_uploaded_report_signature(
    request: Request,
    report_file: UploadFile = File(...),
    signature_file: UploadFile = File(...),
    current_user: User = Depends(require_min_role("AUDITOR")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    filename = (report_file.filename or "").lower()
    if not filename.endswith((".pdf", ".xlsx")):
        raise HTTPException(status_code=415, detail="Only PDF and XLSX reports can be verified.")
    report_bytes = await report_file.read(100 * 1024 * 1024 + 1)
    if len(report_bytes) > 100 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Report exceeds the 100 MB verification limit.")
    signature_bytes = await signature_file.read(64 * 1024 + 1)
    if len(signature_bytes) > 64 * 1024:
        raise HTTPException(status_code=413, detail="Signature sidecar exceeds the size limit.")
    try:
        sidecar = json.loads(signature_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Signature sidecar is not valid JSON.") from exc
    if (
        not isinstance(sidecar, dict)
        or sidecar.get("format") != "TRACE-TEL-ED25519-SIGNATURE-1"
        or not isinstance(sidecar.get("signature"), dict)
    ):
        raise HTTPException(status_code=400, detail="Unsupported detached signature sidecar.")

    signature = sidecar["signature"]
    actual_hash = hashlib.sha256(report_bytes).hexdigest()
    verified = (
        sidecar.get("report_sha256") == actual_hash
        and verify_signature(
            report_bytes,
            signature,
            trusted_signing_key_fingerprint(),
        )
    )
    await log_event(
        db=db,
        action_type="REPORT_UPLOAD_SIGNATURE_VERIFIED",
        outcome="SUCCESS" if verified else "ERROR",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=request.client.host if request.client else None,
        target_resource="/api/v1/audit/verify-report",
        context={
            "filename": report_file.filename,
            "report_sha256": actual_hash,
            "verified": verified,
            "signature_key_fingerprint": signature.get("key_fingerprint_sha256"),
        },
    )
    return {
        "verified": verified,
        "algorithm": "Ed25519",
        "key_fingerprint_sha256": signature.get("key_fingerprint_sha256"),
        "report_sha256": actual_hash,
    }


@router.post(
    "/signed-checkpoint",
    summary="Append and cryptographically sign an audit-chain checkpoint",
)
async def create_signed_audit_checkpoint(
    request: Request,
    current_user: User = Depends(require_min_role("AUDITOR")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    result = await db.execute(select(AuditLog).order_by(AuditLog.seq_id.asc()))
    entries: list[AuditLog] = list(result.scalars().all())
    previous_hash = GENESIS_HASH
    for entry in entries:
        expected_hash = compute_audit_entry_hash(
            seq_id=entry.seq_id,
            event_time_utc=entry.event_time_utc,
            actor_id=str(entry.actor_id) if entry.actor_id else None,
            action_type=entry.action_type,
            target_resource=entry.target_resource,
            outcome=entry.outcome or "",
            context_json=entry.context_json or {},
            prev_entry_hash=previous_hash,
        )
        if expected_hash != entry.entry_hash:
            raise HTTPException(
                status_code=409,
                detail=f"Audit chain integrity check failed at sequence {entry.seq_id}; checkpoint not signed.",
            )
        previous_hash = entry.entry_hash

    await log_event(
        db=db,
        action_type="AUDIT_CHECKPOINT_SIGNED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=request.client.host if request.client else None,
        target_resource="/api/v1/audit/signed-checkpoint",
        context={},
    )
    await db.flush()
    latest_result = await db.execute(
        select(AuditLog).order_by(AuditLog.seq_id.desc()).limit(1)
    )
    latest: AuditLog | None = latest_result.scalar_one_or_none()
    checkpoint = {
        "format": "TRACE-TEL-AUDIT-CHECKPOINT-1",
        "seq_id": latest.seq_id if latest else 0,
        "entry_hash": latest.entry_hash if latest else GENESIS_HASH,
        "event_time_utc": latest.event_time_utc.isoformat() if latest else None,
        "verified_entries": len(entries) + (1 if latest else 0),
        "chain_intact": True,
    }
    return {
        "checkpoint": checkpoint,
        "signature": sign_bytes(canonical_json(checkpoint)),
        "trusted_key_fingerprint_sha256": trusted_signing_key_fingerprint(),
    }
