"""Case-scoped report generation and integrity-checked downloads."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.audit import log_event
from app.core.heavy_jobs import HeavyJobSlot, require_heavy_job_slot
from app.core.crypto import decrypt_at_rest
from app.core.report_signing import (
    canonical_json,
    sign_bytes,
    trusted_signing_key_fingerprint,
    verify_signature,
)
from app.core.rbac import (
    get_current_user,
    get_user_case_role,
    require_case_access,
    require_case_role,
    require_min_role,
)
from app.db.models import Case, CorrelationFinding, EvidenceFile, Report, User
from app.db.session import get_db
from app.reports.service import (
    build_report_bytes,
    build_report_manifest,
    write_report_atomic,
)
from app.ingestion.vault_writer import read_vault_bytes
from app.schemas.reports import ReportCreateRequest, ReportGenerateResponse, ReportResponse

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/cases/{case_id}/reports",
    tags=["Case Reports"],
)


async def _audit_report_read(
    db: AsyncSession,
    user: User,
    case_id: uuid.UUID,
    action: str,
    report_id: uuid.UUID | None = None,
    client_ip: str | None = None,
) -> None:
    context: dict[str, Any] = {"case_id": str(case_id)}
    if report_id is not None:
        context["report_id"] = str(report_id)
    await log_event(
        db=db,
        action_type=action,
        outcome="SUCCESS",
        actor_id=user.user_id,
        actor_username=user.username,
        actor_role=user.role,
        client_ip=client_ip,
        target_resource=f"/api/v1/cases/{case_id}/reports",
        context=context,
    )


@router.post("", response_model=ReportGenerateResponse, status_code=201)
async def generate_case_report(
    case_id: uuid.UUID,
    body: ReportCreateRequest,
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    job_slot: HeavyJobSlot = Depends(require_heavy_job_slot),
    db: AsyncSession = Depends(get_db),
) -> ReportGenerateResponse:
    case_result = await db.execute(select(Case).where(Case.case_id == case_id))
    case = case_result.scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found.")

    evidence_count_result = await db.execute(
        select(func.count()).select_from(EvidenceFile).where(
            EvidenceFile.case_id == case_id
        )
    )
    finding_count_result = await db.execute(
        select(func.count()).select_from(CorrelationFinding).where(
            CorrelationFinding.case_id == case_id
        )
    )
    evidence_count = int(evidence_count_result.scalar_one())
    finding_count = int(finding_count_result.scalar_one())
    if evidence_count > 10_000 or finding_count > 20_000:
        raise HTTPException(
            status_code=413,
            detail=(
                "Report scope exceeds the safe generation limits "
                "(10,000 evidence files or 20,000 findings). Nothing was truncated."
            ),
        )

    evidence_result = await db.execute(
        select(EvidenceFile)
        .where(EvidenceFile.case_id == case_id)
        .order_by(EvidenceFile.file_id)
    )
    evidence_files = list(evidence_result.scalars().all())
    evidence_sha512: dict[str, str] = {}
    for evidence_file in evidence_files:
        raw_evidence = read_vault_bytes(evidence_file.vault_storage_path, case_id)
        actual_sha256 = hashlib.sha256(raw_evidence).hexdigest()
        if actual_sha256 != evidence_file.sha256_hash:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Evidence vault integrity verification failed for file "
                    f"{evidence_file.file_id}; report generation was stopped."
                ),
            )
        evidence_sha512[str(evidence_file.file_id)] = hashlib.sha512(raw_evidence).hexdigest()
    finding_result = await db.execute(
        select(CorrelationFinding)
        .where(CorrelationFinding.case_id == case_id)
        .order_by(CorrelationFinding.finding_id)
    )
    findings = list(finding_result.scalars().all())

    generated_at = datetime.now(timezone.utc)
    report_id = uuid.uuid4()
    manifest = build_report_manifest(
        case=case,
        evidence_files=evidence_files,
        findings=findings,
        generated_by=current_user.user_id,
        generated_at=generated_at,
        app_version=settings.APP_VERSION,
        generated_by_username=current_user.username,
        evidence_sha512=evidence_sha512,
    )
    try:
        content = await job_slot.run_sync(
            build_report_bytes,
            body.report_type,
            manifest,
        )
    except (ImportError, OSError) as exc:
        if body.report_type == "PDF":
            raise HTTPException(
                status_code=503,
                detail="PDF generation dependency is unavailable; no report was stored.",
            ) from exc
        raise

    artifact_path: str | None = None
    try:
        artifact_path, artifact_hash = write_report_atomic(
            report_id=report_id,
            case_id=case_id,
            report_type=body.report_type,
            content=content,
        )
        manifest["artifact_signature"] = sign_bytes(content)
        report = Report(
            report_id=report_id,
            case_id=case_id,
            report_type=body.report_type,
            filter_snapshot_json={
                "scope": "all case evidence and findings at generation time",
                "finding_filter": "all",
            },
            report_sha256=artifact_hash,
            storage_path=artifact_path,
            manifest_json=manifest,
            generated_by=current_user.user_id,
            app_version=settings.APP_VERSION,
            generated_at=generated_at,
        )
        db.add(report)
        await db.flush()
        await log_event(
            db=db,
            action_type="REPORT_GENERATED",
            outcome="SUCCESS",
            actor_id=current_user.user_id,
            actor_username=current_user.username,
            actor_role=current_user.role,
            target_resource=f"/api/v1/cases/{case_id}/reports/{report_id}",
            context={
                "case_id": str(case_id),
                "report_id": str(report_id),
                "report_type": body.report_type,
                "report_sha256": artifact_hash,
                "evidence_file_count": len(evidence_files),
                "finding_count": len(findings),
            },
        )
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception as rollback_error:
            exc.add_note(f"Database rollback failed: {rollback_error}")
        if artifact_path is not None:
            try:
                Path(artifact_path).unlink(missing_ok=True)
            except OSError:
                logger.exception(
                    "Failed to clean up report artifact after database failure; report_id=%s",
                    report_id,
                )
        raise

    response = ReportGenerateResponse(
        report_id=report_id,
        case_id=case_id,
        report_type=body.report_type,
        filter_snapshot_json=report.filter_snapshot_json,
        report_sha256=artifact_hash,
        has_digital_signature=isinstance(manifest.get("digital_signature"), dict),
        has_artifact_signature=isinstance(manifest.get("artifact_signature"), dict),
        generated_by=current_user.user_id,
        app_version=settings.APP_VERSION,
        generated_at=generated_at,
        download_url=f"/api/v1/cases/{case_id}/reports/{report_id}/download",
    )
    return response


def _report_response(report: Report) -> ReportResponse:
    manifest = report.manifest_json or {}
    response = ReportResponse.model_validate(report)
    return response.model_copy(
        update={
            "has_digital_signature": isinstance(
                manifest.get("digital_signature"), dict
            ),
            "has_artifact_signature": isinstance(
                manifest.get("artifact_signature"), dict
            ),
        }
    )


@router.get("/{report_id}/verify-signature")
async def verify_case_report_signature(
    case_id: uuid.UUID,
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await db.execute(
        select(Report).where(
            Report.report_id == report_id,
            Report.case_id == case_id,
        )
    )
    report = result.scalar_one_or_none()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found.")
    if not report.storage_path or not report.report_sha256 or not report.manifest_json:
        raise HTTPException(status_code=410, detail="Report signature material is unavailable.")

    root = Path(settings.REPORT_PATH).resolve()
    path = Path(report.storage_path).resolve()
    try:
        path.relative_to(root)
        content = decrypt_at_rest(
            path.read_bytes(),
            aad=str(case_id).encode("utf-8"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Report artifact location or decryption validation failed.") from exc
    except OSError as exc:
        raise HTTPException(status_code=410, detail="The stored report artifact is unavailable.") from exc

    manifest = dict(report.manifest_json)
    artifact_signature = manifest.get("artifact_signature")
    manifest_signature = manifest.get("digital_signature")
    manifest_payload = {
        key: value
        for key, value in manifest.items()
        if key not in {"digital_signature", "artifact_signature"}
    }
    manifest_signature_valid = (
        isinstance(manifest_signature, dict)
        and verify_signature(
            canonical_json(manifest_payload),
            manifest_signature,
            trusted_signing_key_fingerprint(),
        )
    )
    artifact_signature_valid = (
        isinstance(artifact_signature, dict)
        and verify_signature(
            content,
            artifact_signature,
            trusted_signing_key_fingerprint(),
        )
        and hashlib.sha256(content).hexdigest() == report.report_sha256
    )
    await _audit_report_read(
        db, current_user, case_id, "REPORT_SIGNATURE_VERIFIED", report_id
    )
    return {
        "verified": manifest_signature_valid and artifact_signature_valid,
        "manifest_signature_valid": manifest_signature_valid,
        "artifact_signature_valid": artifact_signature_valid,
        "algorithm": "Ed25519",
        "key_fingerprint_sha256": (
            artifact_signature.get("key_fingerprint_sha256")
            if isinstance(artifact_signature, dict)
            else None
        ),
        "report_sha256": hashlib.sha256(content).hexdigest(),
    }


@router.get("/{report_id}/signature")
async def download_case_report_signature(
    case_id: uuid.UUID,
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> Response:
    result = await db.execute(
        select(Report).where(
            Report.report_id == report_id,
            Report.case_id == case_id,
        )
    )
    report = result.scalar_one_or_none()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found.")
    signature = (report.manifest_json or {}).get("artifact_signature")
    if not isinstance(signature, dict):
        raise HTTPException(status_code=410, detail="Detached report signature is unavailable.")
    await _audit_report_read(db, current_user, case_id, "REPORT_SIGNATURE_DOWNLOADED", report_id)
    sidecar = {
        "format": "TRACE-TEL-ED25519-SIGNATURE-1",
        "report_id": str(report.report_id),
        "report_type": report.report_type,
        "report_sha256": report.report_sha256,
        "signature": signature,
    }
    return Response(
        content=json.dumps(sidecar, sort_keys=True, separators=(",", ":")),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="trace-tel-{report.report_id}.sig.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("", response_model=list[ReportResponse])
async def list_case_reports(
    case_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> list[ReportResponse]:
    result = await db.execute(
        select(Report)
        .where(Report.case_id == case_id)
        .order_by(Report.generated_at.desc(), Report.report_id)
    )
    reports = list(result.scalars().all())
    await _audit_report_read(db, current_user, case_id, "REPORT_LIST_VIEWED")
    return [_report_response(report) for report in reports]


@router.get("/{report_id}/download")
async def download_case_report(
    case_id: uuid.UUID,
    report_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> Response:
    case_role = await get_user_case_role(db, current_user, case_id)
    if current_user.role == "AUDITOR" or case_role == "VIEWER":
        raise HTTPException(
            status_code=403,
            detail="VIEWER and AUDITOR accounts cannot download unmasked report artifacts.",
        )
    if settings.REQUIRE_SUPERVISOR_EXPORT and not (
        current_user.role == "SUPERVISOR" or case_role == "LEAD"
    ):
        raise HTTPException(
            status_code=403,
            detail="Supervisor or case Lead approval is required to export report artifacts.",
        )

    result = await db.execute(
        select(Report).where(
            Report.report_id == report_id,
            Report.case_id == case_id,
        )
    )
    report = result.scalar_one_or_none()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found.")
    if not report.storage_path or not report.report_sha256:
        raise HTTPException(
            status_code=410,
            detail="This report has no available stored artifact.",
        )

    root = Path(settings.REPORT_PATH).resolve()
    path = Path(report.storage_path).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        logger.error("Stored report path is outside configured report storage.")
        raise HTTPException(
            status_code=500,
            detail="Report artifact location failed integrity validation.",
        ) from exc

    try:
        stored_blob = path.read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=410,
            detail="The stored report artifact is unavailable.",
        ) from exc
    except OSError as exc:
        logger.exception("Could not read report artifact; report_id=%s", report_id)
        raise HTTPException(
            status_code=500,
            detail="The report artifact could not be read.",
        ) from exc

    try:
        content = decrypt_at_rest(stored_blob, aad=str(case_id).encode("utf-8"))
    except ValueError as exc:
        logger.error("Report artifact decryption failed; report_id=%s", report_id)
        raise HTTPException(
            status_code=500,
            detail="Report artifact integrity verification failed.",
        ) from exc

    actual_hash = hashlib.sha256(content).hexdigest()
    if actual_hash != report.report_sha256:
        logger.error("Report artifact hash mismatch; report_id=%s", report_id)
        raise HTTPException(
            status_code=500,
            detail="Report artifact integrity verification failed.",
        )

    await _audit_report_read(
        db,
        current_user,
        case_id,
        "REPORT_DOWNLOADED",
        report_id,
        client_ip=request.client.host if request.client else None,
    )
    media_type = (
        "application/pdf"
        if report.report_type == "PDF"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    filename = f"trace-tel-{case_id}-{report_id}.{report.report_type.lower()}"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-TraceTel-Downloaded-By": current_user.username,
            "X-TraceTel-Watermark": f"Confidential - Downloaded by {current_user.username} ({current_user.role})",
        },
    )
