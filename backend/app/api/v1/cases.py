"""
TRACE-TEL — Case management routes.

POST /api/v1/cases                       — Create case (SUPERVISOR+)
GET  /api/v1/cases                       — List cases current user is a member of
GET  /api/v1/cases/{case_id}             — Get case details (case member)
POST /api/v1/cases/{case_id}/members     — Add member to case (SUPERVISOR+)
"""
from __future__ import annotations

import uuid
import hashlib
import io
import json
import secrets
import zipfile
from datetime import datetime, timezone
from pathlib import Path as FilePath

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.audit import log_event
from app.core.rbac import (
    get_current_user,
    require_case_access,
    require_case_role,
    require_min_role,
)
from app.db.models import AnalystNote, AuditLog, Case, CaseMember, EvidenceFile, User
from app.ingestion.vault_writer import read_vault_bytes
from app.db.session import get_db
from app.schemas.auth import (
    AddCaseMemberRequest,
    AnalystNoteCreate,
    AnalystNotePatch,
    AnalystNoteResponse,
    CaseBackupRequest,
    CaseCreate,
    CaseResponse,
)
from app.analytics.service import load_case_datasets, suggest_case_entities
from app.schemas.analytics import EntitySuggestion, EntitySuggestionResponse

router = APIRouter(prefix="/api/v1/cases", tags=["Cases"])


@router.get(
    "/{case_id}/entities/suggest",
    response_model=EntitySuggestionResponse,
)
async def suggest_entities(
    case_id: uuid.UUID,
    q: str = Query(..., min_length=2, max_length=80),
    limit: int = Query(default=12, ge=1, le=50),
    current_user: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> EntitySuggestionResponse:
    datasets = await load_case_datasets(db, case_id)
    items = suggest_case_entities(datasets, q, limit)
    await log_event(
        db=db,
        action_type="ENTITY_AUTOCOMPLETE_VIEW",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/entities/suggest",
        context={"query_length": len(q), "result_count": len(items)},
    )
    return EntitySuggestionResponse(
        items=[EntitySuggestion.model_validate(item) for item in items]
    )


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
    has_global_case_visibility = current_user.role == "SUPERVISOR" or (
        current_user.role == "ADMIN" and not settings.STRICT_ADMIN_CASE_ISOLATION
    )
    if has_global_case_visibility:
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


@router.post(
    "/{case_id}/backup",
    summary="Create a password-encrypted case backup archive (SUPERVISOR+)",
)
async def create_case_backup(
    body: CaseBackupRequest,
    case_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_min_role("SUPERVISOR")),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> Response:
    case_result = await db.execute(select(Case).where(Case.case_id == case_id))
    case = case_result.scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found.")

    evidence_result = await db.execute(
        select(EvidenceFile)
        .where(EvidenceFile.case_id == case_id)
        .order_by(EvidenceFile.file_id)
    )
    evidence_files = list(evidence_result.scalars().all())
    max_bytes = 512 * 1024 * 1024
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    magic = b"TRACE-TEL-BACKUP-1"
    archive_buffer = io.BytesIO()
    manifest_items: list[dict[str, str]] = []

    with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for evidence_file in evidence_files:
            raw_bytes = read_vault_bytes(evidence_file.vault_storage_path, case_id)
            sha256 = hashlib.sha256(raw_bytes).hexdigest()
            if sha256 != evidence_file.sha256_hash:
                raise HTTPException(
                    status_code=500,
                    detail=f"Evidence integrity verification failed for {evidence_file.file_id}.",
                )
            member_name = f"evidence/{evidence_file.file_id}/{FilePath(evidence_file.original_filename).name}"
            if archive_buffer.tell() + len(raw_bytes) > max_bytes:
                raise HTTPException(status_code=413, detail="Case backup exceeds the 512 MB limit.")
            archive.writestr(member_name, raw_bytes)
            manifest_items.append(
                {
                    "archive_path": member_name,
                    "sha256": sha256,
                    "sha512": hashlib.sha512(raw_bytes).hexdigest(),
                }
            )

        normalized_root = (
            FilePath(settings.DUCKDB_PATH) / f"case_{case_id}"
        ).resolve()
        if normalized_root.is_dir():
            for path in sorted(normalized_root.rglob("*.parquet")):
                resolved = path.resolve()
                try:
                    relative = resolved.relative_to(normalized_root)
                except ValueError as exc:
                    raise HTTPException(status_code=500, detail="Normalized data path failed validation.") from exc
                data = resolved.read_bytes()
                if archive_buffer.tell() + len(data) > max_bytes:
                    raise HTTPException(status_code=413, detail="Case backup exceeds the 512 MB limit.")
                member_name = f"normalized/{relative.as_posix()}"
                archive.writestr(member_name, data)
                manifest_items.append(
                    {"archive_path": member_name, "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()}
                )

        await log_event(
            db=db,
            action_type="CASE_BACKUP_CREATED",
            outcome="SUCCESS",
            actor_id=current_user.user_id,
            actor_username=current_user.username,
            actor_role=current_user.role,
            target_resource=f"/api/v1/cases/{case_id}/backup",
            context={"case_id": str(case_id), "evidence_count": len(evidence_files)},
        )
        await db.flush()
        audit_result = await db.execute(
            select(AuditLog)
            .where(AuditLog.target_resource.like(f"%{case_id}%"))
            .order_by(AuditLog.seq_id.asc())
        )
        audit_entries = list(audit_result.scalars().all())
        audit_payload = [
            {
                "seq_id": entry.seq_id,
                "event_time_utc": entry.event_time_utc.isoformat(),
                "actor_id": str(entry.actor_id) if entry.actor_id else None,
                "action_type": entry.action_type,
                "target_resource": entry.target_resource,
                "outcome": entry.outcome,
                "context_json": entry.context_json,
                "prev_entry_hash": entry.prev_entry_hash,
                "entry_hash": entry.entry_hash,
            }
            for entry in audit_entries
        ]
        archive.writestr(
            "metadata/case.json",
            json.dumps(
                {
                    "case_id": str(case.case_id),
                    "case_number": case.case_number,
                    "title": case.title,
                    "status": case.status,
                    "created_at": case.created_at.isoformat(),
                    "created_by": str(case.created_by) if case.created_by else None,
                    "backup_created_at_utc": datetime.now(timezone.utc).isoformat(),
                },
                sort_keys=True,
                default=str,
            ),
        )
        archive.writestr(
            "audit/case-audit-slice.json",
            json.dumps(audit_payload, sort_keys=True, default=str),
        )
        archive.writestr(
            "metadata/manifest.json",
            json.dumps(manifest_items, sort_keys=True, default=str),
        )

    plaintext = archive_buffer.getvalue()
    if len(plaintext) > max_bytes:
        raise HTTPException(status_code=413, detail="Case backup exceeds the 512 MB limit.")
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(body.password.encode("utf-8"))
    encrypted = magic + salt + nonce + AESGCM(key).encrypt(nonce, plaintext, magic)
    return Response(
        content=encrypted,
        media_type="application/vnd.trace-tel.encrypted-backup",
        headers={
            "Content-Disposition": f'attachment; filename="case-{case.case_number}.tracetel"',
            "Cache-Control": "no-store",
        },
    )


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


def _note_payload(note: AnalystNote, username: str | None) -> AnalystNoteResponse:
    return AnalystNoteResponse(
        note_id=note.note_id,
        case_id=note.case_id,
        entity_type=note.entity_type,
        entity_value=note.entity_value,
        note_text=note.note_text,
        is_bookmarked=note.is_bookmarked,
        author_id=note.author_id,
        author_username=username,
        created_at=note.created_at,
    )


@router.get(
    "/{case_id}/notes",
    response_model=list[AnalystNoteResponse],
    summary="List analyst notes and entity bookmarks for a case",
)
async def list_case_notes(
    case_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> list[AnalystNoteResponse]:
    result = await db.execute(
        select(AnalystNote, User.username)
        .join(User, User.user_id == AnalystNote.author_id)
        .where(AnalystNote.case_id == case_id)
        .order_by(AnalystNote.is_bookmarked.desc(), AnalystNote.created_at.desc())
    )
    return [_note_payload(note, username) for note, username in result.all()]


@router.post(
    "/{case_id}/notes",
    response_model=AnalystNoteResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an analyst note or bookmark (INVESTIGATOR+)",
)
async def create_case_note(
    body: AnalystNoteCreate,
    case_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    db: AsyncSession = Depends(get_db),
) -> AnalystNoteResponse:
    note = AnalystNote(
        case_id=case_id,
        entity_type=body.entity_type.strip() if body.entity_type else None,
        entity_value=body.entity_value.strip() if body.entity_value else None,
        note_text=body.note_text.strip(),
        is_bookmarked=body.is_bookmarked,
        author_id=current_user.user_id,
    )
    db.add(note)
    await db.flush()
    await log_event(
        db=db,
        action_type="CASE_NOTE_CREATE",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/notes/{note.note_id}",
        context={
            "case_id": str(case_id),
            "entity_type": note.entity_type,
            "is_bookmarked": note.is_bookmarked,
        },
    )
    return _note_payload(note, current_user.username)


@router.patch(
    "/{case_id}/notes/{note_id}",
    response_model=AnalystNoteResponse,
    summary="Update or toggle bookmark on an analyst note (INVESTIGATOR+)",
)
async def update_case_note(
    body: AnalystNotePatch,
    case_id: uuid.UUID = Path(...),
    note_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    db: AsyncSession = Depends(get_db),
) -> AnalystNoteResponse:
    result = await db.execute(
        select(AnalystNote, User.username)
        .join(User, User.user_id == AnalystNote.author_id)
        .where(AnalystNote.note_id == note_id, AnalystNote.case_id == case_id)
    )
    row = result.one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found.")
    note, username = row
    if body.is_bookmarked is not None:
        note.is_bookmarked = body.is_bookmarked
    if body.note_text is not None:
        note.note_text = body.note_text.strip()
    await db.flush()
    await log_event(
        db=db,
        action_type="CASE_NOTE_UPDATE",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/notes/{note.note_id}",
        context={"case_id": str(case_id), "is_bookmarked": note.is_bookmarked},
    )
    return _note_payload(note, username)


@router.delete(
    "/{case_id}/notes/{note_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an analyst note (author or SUPERVISOR+)",
)
async def delete_case_note(
    case_id: uuid.UUID = Path(...),
    note_id: uuid.UUID = Path(...),
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    db: AsyncSession = Depends(get_db),
) -> None:
    result = await db.execute(
        select(AnalystNote).where(
            AnalystNote.note_id == note_id, AnalystNote.case_id == case_id
        )
    )
    note = result.scalar_one_or_none()
    if note is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found.")
    if note.author_id != current_user.user_id and current_user.role not in (
        "ADMIN",
        "SUPERVISOR",
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the note author or a supervisor may delete this note.",
        )
    await db.delete(note)
    await log_event(
        db=db,
        action_type="CASE_NOTE_DELETE",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/notes/{note_id}",
        context={"case_id": str(case_id)},
    )
