"""
Immutable evidence vault writer.

Writes raw file bytes to the forensic vault and creates the EvidenceFile
database record.  After the initial write the file is NEVER overwritten —
the PostgreSQL trigger enforces this at the DB level and the writer enforces
it at the filesystem level by checking for pre-existing vault paths.

Chain-of-custody guarantee:
  1. SHA-256 is computed before writing (from the validated upload bytes).
  2. After writing, the file on disk is re-read and its SHA-256 is re-verified.
  3. Any discrepancy raises an HTTPException 500 with an integrity error message.
"""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import (
    decrypt_at_rest,
    decrypt_stream_at_rest,
    encrypt_at_rest,
    encrypt_stream_at_rest,
)
from app.db.models import EvidenceFile
from app.config import settings


def read_vault_bytes(vault_storage_path: str | Path, case_id: uuid.UUID | str) -> bytes:
    """Read and transparently decrypt a vault evidence file bound to *case_id*."""
    vault_path = Path(vault_storage_path)
    if not vault_path.exists():
        raise HTTPException(status_code=500, detail="Vault file missing.")
    try:
        return decrypt_at_rest(
            vault_path.read_bytes(), aad=str(case_id).encode("utf-8")
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=500,
            detail="Vault file failed at-rest integrity verification.",
        ) from exc


def read_vault_to_path(
    vault_storage_path: str | Path,
    case_id: uuid.UUID | str,
    destination_path: str | Path,
    expected_sha256: str,
) -> Path:
    """Decrypt and verify a vault object to a temporary file with bounded memory."""
    vault_path = Path(vault_storage_path)
    destination_path = Path(destination_path)
    if not vault_path.is_file():
        raise HTTPException(status_code=500, detail="Vault file missing.")

    digest = hashlib.sha256()
    try:
        with vault_path.open("rb") as source, destination_path.open("xb") as target:
            sink = _FileHashingSink(target, digest)
            decrypt_stream_at_rest(
                source,
                sink,
                aad=str(case_id).encode("utf-8"),
            )
            target.flush()
            os.fsync(target.fileno())
        if digest.hexdigest() != expected_sha256:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Evidence vault integrity verification failed; "
                    "raw evidence was not returned."
                ),
            )
    except Exception as exc:
        try:
            destination_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            exc.add_note(
                f"Failed to remove unverifiable temporary evidence {destination_path}: "
                f"{cleanup_error}"
            )
        raise
    return destination_path


async def write_to_vault(
    content_bytes: bytes,
    sha256_hash: str,
    original_filename: str,
    case_id: str,
    dataset_type: str,
    uploaded_by: str,
    db: AsyncSession,
    template_id: str | None = None,
    file_id: uuid.UUID | None = None,
) -> EvidenceFile:
    """
    Persist a file upload to the immutable evidence vault.

    Steps:
      1. Reject duplicate SHA-256 within the same case (409 Conflict).
      2. Write bytes to ``VAULT_PATH/{case_id}/{file_id}_{sanitized_filename}``.
      3. Re-verify SHA-256 of the written file (chain-of-custody confirmation).
      4. Create the EvidenceFile DB record and flush (but NOT commit — the
         caller owns the transaction so it can roll back on later pipeline
         failures).

    Parameters
    ----------
    content_bytes:      Raw bytes from the validated upload.
    sha256_hash:        SHA-256 hex digest pre-computed by validate_and_hash_upload.
    original_filename:  The user-supplied filename (sanitised before use in path).
    case_id:            UUID string of the owning case.
    dataset_type:       'CDR', 'IPDR', 'TOWER', or 'CELL_SITE'.
    uploaded_by:        UUID string of the uploading user.
    db:                 Async SQLAlchemy session (open transaction).
    template_id:        Optional UUID string of the matching parser template.

    Returns
    -------
    The newly created (not yet committed) EvidenceFile ORM object.
    """
    # ------------------------------------------------------------------
    # 1. Duplicate SHA-256 check within the case
    # ------------------------------------------------------------------
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.case_id == uuid.UUID(case_id),
            EvidenceFile.sha256_hash == sha256_hash,
        )
    )
    existing: EvidenceFile | None = result.scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"File with SHA-256 {sha256_hash[:16]}… already exists in this case "
                f"(file_id: {existing.file_id}). Duplicate uploads are rejected to "
                "preserve evidence integrity."
            ),
        )

    # ------------------------------------------------------------------
    # 2. Build vault path and write bytes
    # ------------------------------------------------------------------
    file_id = file_id or uuid.uuid4()
    safe_name = sanitize_filename(original_filename)
    vault_dir = Path(settings.VAULT_PATH) / case_id
    vault_dir.mkdir(parents=True, exist_ok=True)

    vault_path = vault_dir / f"{file_id}_{safe_name}"

    # Refuse to overwrite if a path already exists (belt-and-braces)
    if vault_path.exists():
        raise HTTPException(
            status_code=500,
            detail="Vault path collision — this should never happen. Contact admin.",
        )

    created = False
    case_aad = str(case_id).encode("utf-8")
    stored_bytes = encrypt_at_rest(content_bytes, aad=case_aad)
    try:
        with vault_path.open("xb") as vault_file:
            created = True
            vault_file.write(stored_bytes)

        # Re-verify SHA-256 of the plaintext bytes after reading back from disk.
        readback = decrypt_at_rest(vault_path.read_bytes(), aad=case_aad)
        written_sha256 = hashlib.sha256(readback).hexdigest()
        if written_sha256 != sha256_hash:
            raise HTTPException(
                status_code=500,
                detail=(
                    "SHA-256 integrity check failed after vault write. "
                    "The file on disk does not match the uploaded content. "
                    "Upload rejected to protect chain-of-custody."
                ),
            )

        evidence_file = EvidenceFile(
            file_id=file_id,
            case_id=uuid.UUID(case_id),
            original_filename=original_filename,
            file_size_bytes=len(content_bytes),
            sha256_hash=sha256_hash,
            vault_storage_path=str(vault_path),
            dataset_type=dataset_type.upper(),
            template_id=uuid.UUID(template_id) if template_id else None,
            parser_version=settings.APP_VERSION,
            uploaded_by=uuid.UUID(uploaded_by),
        )
        db.add(evidence_file)
        await db.flush()
    except Exception as exc:
        if created:
            try:
                vault_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(
                    f"Failed to remove uncommitted vault file {vault_path}: "
                    f"{cleanup_error}"
                )
        raise

    return evidence_file


async def write_to_vault_from_path(
    source_path: str | Path,
    sha256_hash: str,
    original_filename: str,
    case_id: str,
    dataset_type: str,
    uploaded_by: str,
    db: AsyncSession,
    template_id: str | None = None,
    file_id: uuid.UUID | None = None,
) -> EvidenceFile:
    """Persist a validated upload using bounded-memory encryption and hashing."""
    source_path = Path(source_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"Validated upload is missing: {source_path}")

    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.case_id == uuid.UUID(case_id),
            EvidenceFile.sha256_hash == sha256_hash,
        )
    )
    existing: EvidenceFile | None = result.scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"File with SHA-256 {sha256_hash[:16]}… already exists in this case "
                f"(file_id: {existing.file_id}). Duplicate uploads are rejected to "
                "preserve evidence integrity."
            ),
        )

    file_id = file_id or uuid.uuid4()
    safe_name = sanitize_filename(original_filename)
    vault_dir = Path(settings.VAULT_PATH) / case_id
    vault_dir.mkdir(parents=True, exist_ok=True)
    vault_path = vault_dir / f"{file_id}_{safe_name}"
    if vault_path.exists():
        raise HTTPException(
            status_code=500,
            detail="Vault path collision — this should never happen. Contact admin.",
        )

    created = False
    case_aad = str(case_id).encode("utf-8")
    try:
        with source_path.open("rb") as source, vault_path.open("xb") as destination:
            created = True
            encrypt_stream_at_rest(source, destination, aad=case_aad)
            destination.flush()
            os.fsync(destination.fileno())

        written_digest = _HashingSink()
        with vault_path.open("rb") as stored_file:
            decrypt_stream_at_rest(
                stored_file,
                written_digest,
                aad=case_aad,
            )
        if written_digest.hexdigest() != sha256_hash:
            raise HTTPException(
                status_code=500,
                detail=(
                    "SHA-256 integrity check failed after vault write. "
                    "The file on disk does not match the uploaded content. "
                    "Upload rejected to protect chain-of-custody."
                ),
            )

        evidence_file = EvidenceFile(
            file_id=file_id,
            case_id=uuid.UUID(case_id),
            original_filename=original_filename,
            file_size_bytes=source_path.stat().st_size,
            sha256_hash=sha256_hash,
            vault_storage_path=str(vault_path),
            dataset_type=dataset_type.upper(),
            template_id=uuid.UUID(template_id) if template_id else None,
            parser_version=settings.APP_VERSION,
            uploaded_by=uuid.UUID(uploaded_by),
        )
        db.add(evidence_file)
        await db.flush()
    except Exception as exc:
        if created:
            try:
                vault_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(
                    f"Failed to remove uncommitted vault file {vault_path}: "
                    f"{cleanup_error}"
                )
        raise

    return evidence_file


class _HashingSink:
    def __init__(self) -> None:
        self._digest = hashlib.sha256()

    def write(self, data: bytes) -> int:
        self._digest.update(data)
        return len(data)

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


class _FileHashingSink:
    def __init__(self, target: BinaryIO, digest: Any) -> None:
        self._target = target
        self._digest = digest

    def write(self, data: bytes) -> int:
        written = self._target.write(data)
        self._digest.update(data)
        return written


def sanitize_filename(filename: str) -> str:
    """
    Strip path traversal characters and reduce to safe ASCII.

    - Removes directory separators and null bytes.
    - Replaces any character that is not alphanumeric, dot, underscore,
      or hyphen with an underscore.
    - Limits the result to 200 characters.
    """
    # Take only the base name (strip any path components)
    name = Path(filename).name

    # Remove null bytes and control characters
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)

    # Replace unsafe characters
    name = re.sub(r"[^\w.\-]", "_", name)

    # Collapse multiple consecutive underscores
    name = re.sub(r"_+", "_", name)

    # Truncate
    return name[:200] or "upload"
