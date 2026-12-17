"""
Evidence ingestion API — full pipeline routes.

Routes:
  POST   /api/v1/cases/{case_id}/evidence/upload
  GET    /api/v1/cases/{case_id}/evidence
  GET    /api/v1/cases/{case_id}/evidence/{file_id}
  GET    /api/v1/cases/{case_id}/evidence/{file_id}/mapping-preview
  POST   /api/v1/cases/{case_id}/evidence/{file_id}/confirm-mapping
  GET    /api/v1/cases/{case_id}/evidence/{file_id}/quality-report
  GET    /api/v1/cases/{case_id}/evidence/{file_id}/row/{row_num}
  GET    /api/v1/cases/{case_id}/evidence/{file_id}/raw-rows
  POST   /api/v1/cases/{case_id}/cell-sites/import
  GET    /api/v1/cases/{case_id}/cell-sites
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import uuid
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Optional

import polars as pl
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.audit import log_event
from app.core.heavy_jobs import HeavyJobSlot, require_heavy_job_slot
from app.core.privacy import mask_analytics_data, should_mask_pii
from app.core.rbac import (
    get_current_user,
    get_user_case_role,
    require_case_access,
    require_case_role,
    require_min_role,
)
from app.db.models import CellSiteReference, EvidenceFile, ParserTemplate, User
from app.db.session import get_db
from app.ingestion.file_validator import (
    extract_first_supported_zip_entry,
    extract_first_supported_zip_entry_to_path,
    validate_upload_to_path,
)
from app.ingestion.cell_site import normalize_cell_site_rows
from app.ingestion.fuzzy_mapper import ColumnMapping, canonical_fields, map_columns
from app.ingestion.normaliser import (
    normalise_dataframe,
    validate_telecom_content_relevance,
)
from app.ingestion.parquet_writer import (
    get_parquet_paths_for_file,
    read_parquet_file,
    read_parquet_rows,
    remove_parquet_parts,
    write_parquet,
)
from app.ingestion.preamble_detector import detect_header_row
from app.ingestion.streaming import (
    DiskBackedDuplicateTracker,
    detect_header_row_from_path,
    file_type_for_path,
    iter_source_dataframes,
    iter_source_rows_from_path,
    process_evidence_in_batches,
    source_headers_from_path,
)
from app.ingestion.vault_writer import (
    read_vault_bytes,
    read_vault_to_path,
    write_to_vault_from_path,
)
from app.schemas.evidence import (
    CellSiteListResponse,
    CellSiteResponse,
    ColumnMappingItem,
    ConfirmMappingRequest,
    EvidenceFileResponse,
    EvidenceUploadResponse,
    MappingPreviewResponse,
    ParserTemplateResponse,
    QualityReportResponse,
    RawEvidenceRow,
    RawEvidenceRowsResponse,
)

router = APIRouter(prefix="/api/v1/cases/{case_id}", tags=["Evidence"])
OPENCELLID_ATTRIBUTION = (
    "Cell tower data from OpenCellID (https://opencellid.org), licensed under "
    "CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/)."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mapping_to_item(m: ColumnMapping) -> ColumnMappingItem:
    return ColumnMappingItem(
        source_col=m.source_col,
        canonical_field=m.canonical_field,
        confidence=m.confidence,
        match_method=m.match_method,
        candidate_fields=m.candidate_fields,
    )


def _item_to_mapping(item: ColumnMappingItem) -> ColumnMapping:
    return ColumnMapping(
        source_col=item.source_col,
        canonical_field=item.canonical_field,
        confidence=item.confidence,
        match_method=item.match_method,
        candidate_fields=item.candidate_fields,
    )


def _template_mappings(
    source_columns: list[str],
    template: ParserTemplate,
    dataset_type: str,
) -> list[ColumnMapping]:
    saved_mappings = template.column_mapping_json
    if not isinstance(saved_mappings, dict):
        raise HTTPException(status_code=422, detail="Parser template mappings are invalid.")
    if any(
        not isinstance(source, str)
        or not source
        or (target is not None and not isinstance(target, str))
        for source, target in saved_mappings.items()
    ):
        raise HTTPException(status_code=422, detail="Parser template mappings are invalid.")

    source_set = set(source_columns)
    missing_columns = set(saved_mappings) - source_set
    if missing_columns:
        raise HTTPException(
            status_code=422,
            detail=(
                "The uploaded headers do not match the selected parser template. "
                "Create or select a template for this source layout."
            ),
        )

    allowed_fields = canonical_fields(dataset_type)
    invalid_targets = {
        target
        for target in saved_mappings.values()
        if target is not None and target not in allowed_fields
    }
    if invalid_targets:
        raise HTTPException(
            status_code=422,
            detail="Parser template contains unsupported canonical fields.",
        )

    targets = [target for target in saved_mappings.values() if target is not None]
    if len(targets) != len(set(targets)):
        raise HTTPException(
            status_code=422,
            detail="Parser template maps multiple source columns to one canonical field.",
        )

    return [
        ColumnMapping(
            source_col=source_col,
            canonical_field=saved_mappings.get(source_col),
            confidence=1.0 if saved_mappings.get(source_col) else 0.0,
            match_method="manual" if saved_mappings.get(source_col) else "unmatched",
        )
        for source_col in source_columns
    ]


def _load_dataframe(
    content: bytes,
    file_type: str,
    header_row_index: int,
    delimiter: str,
) -> pl.DataFrame:
    """Load raw bytes into a Polars DataFrame using the detected parameters."""
    if file_type in ("xlsx", "xls"):
        # calamine engine: safe, no macro execution, no XXE risk
        dataframe = pl.read_excel(
            io.BytesIO(content),
            engine="calamine",
            read_options={"header_row": header_row_index},
        )
    else:
        # CSV — detect encoding
        try:
            content.decode("utf-8", errors="strict")
            encoding = "utf8"
        except UnicodeDecodeError:
            encoding = "latin1"

        dataframe = pl.read_csv(
            io.BytesIO(content),
            separator=delimiter,
            skip_rows=header_row_index,
            infer_schema_length=1000,
            ignore_errors=True,
            encoding=encoding,
        )
    if dataframe.width > 256 or any(len(str(column)) > 256 for column in dataframe.columns):
        raise HTTPException(
            status_code=413,
            detail="Evidence headers exceed safe column-count or length limits.",
        )
    return dataframe


def _detect_header_row(content: bytes) -> tuple[int, str]:
    try:
        return detect_header_row(content)
    except ValueError as exc:
        raise HTTPException(
            status_code=413,
            detail="Evidence contains an oversized preamble or header line.",
        ) from exc


def _json_safe_cell(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _evidence_file_to_response(ef: EvidenceFile) -> EvidenceFileResponse:
    return EvidenceFileResponse(
        file_id=ef.file_id,
        original_filename=ef.original_filename,
        sha256_hash=ef.sha256_hash,
        dataset_type=ef.dataset_type,
        file_size_bytes=ef.file_size_bytes,
        total_rows=ef.total_rows,
        valid_rows=ef.valid_rows,
        duplicate_rows=ef.duplicate_rows,
        error_rows=ef.error_rows,
        uploaded_at=ef.uploaded_at.isoformat(),
        vault_storage_path=ef.vault_storage_path,
        parser_version=ef.parser_version,
    )


# ---------------------------------------------------------------------------
# POST /evidence/upload  — full ingestion pipeline
# ---------------------------------------------------------------------------

@router.post(
    "/evidence/upload",
    response_model=EvidenceUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and ingest an evidence file (CDR / IPDR / Tower Dump)",
)
async def upload_evidence(
    case_id: uuid.UUID,
    file: UploadFile = File(...),
    dataset_type: str = Form(..., description="CDR, IPDR, or TOWER"),
    template_id: Optional[str] = Form(None),
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    heavy_job: HeavyJobSlot = Depends(require_heavy_job_slot),
    db: AsyncSession = Depends(get_db),
) -> EvidenceUploadResponse:
    """
    Full ingestion pipeline:
      1. Validate magic bytes + size
      2. Auto-detect preamble rows + delimiter
      3. Load into Polars
      4. Auto-map columns (fuzzy)
      5. Write raw bytes to immutable vault
      6. Normalise DataFrame
      7. Write Parquet
      8. Update EvidenceFile with quality metrics
      9. Log EVIDENCE_UPLOAD audit event
    """
    dataset_type = dataset_type.upper()
    if dataset_type not in ("CDR", "IPDR", "TOWER"):
        raise HTTPException(
            status_code=400,
            detail="dataset_type must be one of: CDR, IPDR, TOWER",
        )

    parser_template: ParserTemplate | None = None
    normalized_template_id: str | None = None
    if template_id:
        try:
            template_uuid = uuid.UUID(template_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid parser template ID.") from exc
        template_result = await db.execute(
            select(ParserTemplate).where(ParserTemplate.template_id == template_uuid)
        )
        parser_template = template_result.scalar_one_or_none()
        if parser_template is None:
            raise HTTPException(status_code=404, detail="Parser template not found.")
        if parser_template.dataset_type != dataset_type:
            raise HTTPException(
                status_code=422,
                detail="Parser template dataset type does not match the upload.",
            )
        normalized_template_id = str(template_uuid)

    file_id = uuid.uuid4()
    file_id_str = str(file_id)
    evidence_file: EvidenceFile | None = None
    parts_directory: Path | None = None
    temp_root = Path(settings.DUCKDB_PATH)
    temp_root.mkdir(parents=True, exist_ok=True)
    upload_temp = tempfile.TemporaryDirectory(
        prefix="trace-tel-upload-",
        dir=temp_root,
    )
    defer_temp_cleanup = False
    try:
        temp_dir = upload_temp.name
        upload_path, sha256_hash, file_type = await validate_upload_to_path(
            file,
            temp_dir,
            max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024,
        )
        processing_path = upload_path
        if file_type == "zip":
            processing_path, file_type, _archive_member = (
                extract_first_supported_zip_entry_to_path(upload_path, temp_dir)
            )

        if parser_template is not None:
            header_row_index = parser_template.header_row_index
            delimiter = parser_template.delimiter
        else:
            header_row_index, delimiter = detect_header_row_from_path(
                processing_path,
                file_type,
            )
        source_headers = source_headers_from_path(
            processing_path,
            file_type,
            header_row_index,
            delimiter,
        )
        column_mappings = (
            _template_mappings(source_headers, parser_template, dataset_type)
            if parser_template is not None
            else map_columns(source_headers, dataset_type)
        )
        timezone_default = (
            parser_template.timezone_default
            if parser_template is not None
            else "Asia/Kolkata"
        )

        duplicate_result = await db.execute(
            select(EvidenceFile).where(
                EvidenceFile.case_id == case_id,
                EvidenceFile.sha256_hash == sha256_hash,
            )
        )
        if duplicate_result.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=409,
                detail="This evidence file has already been uploaded to the case.",
            )

        staged_parts_directory = Path(temp_dir) / "normalized.parts"

        def process_upload() -> tuple[dict, list[dict], int, Path]:
            _ = upload_temp.name
            return process_evidence_in_batches(
                processing_path,
                file_type,
                source_headers,
                header_row_index,
                delimiter,
                column_mappings,
                dataset_type,
                file_id_str,
                str(case_id),
                timezone_default,
                staged_parts_directory,
            )

        try:
            quality_summary, sample_rows, _, staged_directory = await heavy_job.run_sync(
                process_upload,
                timeout_seconds=900,
            )
        except HTTPException as exc:
            if exc.status_code == 504:
                defer_temp_cleanup = True
            raise

        if parser_template is None:
            try:
                validate_telecom_content_relevance(
                    dataset_type=dataset_type,
                    column_mappings=column_mappings,
                    quality_summary=quality_summary,
                    sample_rows=sample_rows,
                    default_timezone=timezone_default,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        parts_directory = (
            Path(settings.DUCKDB_PATH)
            / f"case_{case_id}"
            / dataset_type.lower()
            / f"{file_id_str}.parts"
        )
        parts_directory.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged_directory, parts_directory)

        try:
            evidence_file = await write_to_vault_from_path(
                source_path=upload_path,
                sha256_hash=sha256_hash,
                original_filename=file.filename or "upload",
                case_id=str(case_id),
                dataset_type=dataset_type,
                uploaded_by=str(current_user.user_id),
                db=db,
                template_id=normalized_template_id,
                file_id=file_id,
            )

            evidence_file.total_rows = quality_summary["total_rows"]
            evidence_file.valid_rows = quality_summary["valid_rows"]
            evidence_file.duplicate_rows = quality_summary["duplicate_rows"]
            evidence_file.error_rows = quality_summary["error_rows"]
            evidence_file.quality_report_json = quality_summary
            db.add(evidence_file)

            await log_event(
                db=db,
                action_type="EVIDENCE_UPLOAD",
                outcome="SUCCESS",
                actor_id=current_user.user_id,
                actor_username=current_user.username,
                actor_role=current_user.role,
                target_resource=f"/api/v1/cases/{case_id}/evidence/{file_id_str}",
                context={
                    "file_id": file_id_str,
                    "original_filename": file.filename,
                    "dataset_type": dataset_type,
                    "sha256_hash": sha256_hash,
                    "total_rows": quality_summary["total_rows"],
                    "valid_rows": quality_summary["valid_rows"],
                },
            )
            await db.commit()
        except Exception as exc:
            try:
                await db.rollback()
            except Exception as rollback_error:
                exc.add_note(f"Database rollback failed: {rollback_error}")
            if evidence_file is not None:
                try:
                    Path(evidence_file.vault_storage_path).unlink(missing_ok=True)
                except OSError as cleanup_error:
                    exc.add_note(f"Vault cleanup failed: {cleanup_error}")
            if parts_directory is not None:
                try:
                    shutil.rmtree(parts_directory)
                except OSError as cleanup_error:
                    exc.add_note(f"Parquet parts cleanup failed: {cleanup_error}")
            raise
    finally:
        if not defer_temp_cleanup:
            upload_temp.cleanup()

    assert evidence_file is not None
    await db.refresh(evidence_file)

    return EvidenceUploadResponse(
        file_id=evidence_file.file_id,
        sha256_hash=sha256_hash,
        dataset_type=dataset_type,
        original_filename=file.filename or "upload",
        proposed_mappings=[_mapping_to_item(m) for m in column_mappings],
        sample_rows=sample_rows,
        quality_summary=quality_summary,
    )


# ---------------------------------------------------------------------------
# GET /evidence  — list all evidence files for a case
# ---------------------------------------------------------------------------

@router.get(
    "/evidence",
    response_model=list[EvidenceFileResponse],
    summary="List all evidence files for a case",
)
async def list_evidence(
    case_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> list[EvidenceFileResponse]:
    result = await db.execute(
        select(EvidenceFile)
        .where(EvidenceFile.case_id == case_id)
        .order_by(EvidenceFile.uploaded_at.desc())
    )
    files = result.scalars().all()
    return [_evidence_file_to_response(ef) for ef in files]


@router.get(
    "/schema/{dataset_type}",
    response_model=list[str],
    summary="List supported canonical fields for a dataset type",
)
async def get_dataset_schema(
    case_id: uuid.UUID,
    dataset_type: str,
    _case_access: User = Depends(require_case_access),
) -> list[str]:
    dataset_type = dataset_type.upper()
    if dataset_type not in ("CDR", "IPDR", "TOWER"):
        raise HTTPException(
            status_code=422,
            detail="dataset_type must be one of: CDR, IPDR, TOWER",
        )
    return sorted(canonical_fields(dataset_type))


@router.get(
    "/parser-templates",
    response_model=list[ParserTemplateResponse],
    summary="List reusable parser templates",
)
async def list_parser_templates(
    case_id: uuid.UUID,
    dataset_type: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> list[ParserTemplateResponse]:
    filters = []
    if dataset_type is not None:
        dataset_type = dataset_type.upper()
        if dataset_type not in ("CDR", "IPDR", "TOWER"):
            raise HTTPException(
                status_code=422,
                detail="dataset_type must be one of: CDR, IPDR, TOWER",
            )
        filters.append(ParserTemplate.dataset_type == dataset_type)
    result = await db.execute(
        select(ParserTemplate)
        .where(*filters)
        .order_by(
            ParserTemplate.dataset_type,
            ParserTemplate.template_name,
            ParserTemplate.template_id,
        )
    )
    templates = list(result.scalars().all())
    await log_event(
        db=db,
        action_type="PARSER_TEMPLATES_LISTED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/parser-templates",
        context={
            "case_id": str(case_id),
            "dataset_type": dataset_type,
            "result_count": len(templates),
        },
    )
    return [ParserTemplateResponse.model_validate(item) for item in templates]


# ---------------------------------------------------------------------------
# GET /evidence/{file_id}  — single file details
# ---------------------------------------------------------------------------

@router.get(
    "/evidence/{file_id}",
    response_model=EvidenceFileResponse,
    summary="Get evidence file details",
)
async def get_evidence_file(
    case_id: uuid.UUID,
    file_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> EvidenceFileResponse:
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.file_id == file_id,
            EvidenceFile.case_id == case_id,
        )
    )
    ef: EvidenceFile | None = result.scalar_one_or_none()
    if ef is None:
        raise HTTPException(status_code=404, detail="Evidence file not found.")
    return _evidence_file_to_response(ef)


# ---------------------------------------------------------------------------
# GET /evidence/{file_id}/mapping-preview
# ---------------------------------------------------------------------------

@router.get(
    "/evidence/{file_id}/mapping-preview",
    response_model=MappingPreviewResponse,
    summary="Preview proposed column mappings with sample rows",
)
async def mapping_preview(
    case_id: uuid.UUID,
    file_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_role("ANALYST")),
    db: AsyncSession = Depends(get_db),
) -> MappingPreviewResponse:
    case_role = await get_user_case_role(db, current_user, case_id)
    if should_mask_pii(current_user.role, case_role):
        raise HTTPException(
            status_code=403,
            detail="Mapping previews are available only to case analysts and leads.",
        )

    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.file_id == file_id,
            EvidenceFile.case_id == case_id,
        )
    )
    ef: EvidenceFile | None = result.scalar_one_or_none()
    if ef is None:
        raise HTTPException(status_code=404, detail="Evidence file not found.")

    # Read vault file (transparently decrypted if at-rest encryption is active)
    content = read_vault_bytes(ef.vault_storage_path, case_id)
    if content[:4] == b"PK\x03\x04" and ef.original_filename.lower().endswith(".zip"):
        content, file_type, _archive_member = extract_first_supported_zip_entry(content)
    else:
        file_type = (
            "xlsx" if content[:4] == b"PK\x03\x04"
            else "xls" if content[:4] == b"\xD0\xCF\x11\xE0"
            else "csv"
        )
    parser_template: ParserTemplate | None = None
    if ef.template_id is not None:
        template_result = await db.execute(
            select(ParserTemplate).where(
                ParserTemplate.template_id == ef.template_id
            )
        )
        parser_template = template_result.scalar_one_or_none()
    if parser_template is not None:
        header_row_index = parser_template.header_row_index
        delimiter = parser_template.delimiter
    else:
        header_row_index, delimiter = _detect_header_row(content)
    df_raw = _load_dataframe(content, file_type, header_row_index, delimiter)

    dataset_type = ef.dataset_type or "CDR"
    column_mappings = (
        _template_mappings(df_raw.columns, parser_template, dataset_type)
        if parser_template is not None
        else map_columns(df_raw.columns, dataset_type)
    )

    # Apply mappings to get sample_after
    rename_map = {
        m.source_col: m.canonical_field
        for m in column_mappings
        if m.canonical_field and m.source_col != m.canonical_field
    }
    df_renamed = df_raw.rename(rename_map) if rename_map else df_raw

    return MappingPreviewResponse(
        file_id=file_id,
        proposed_mappings=[_mapping_to_item(m) for m in column_mappings],
        sample_before=df_raw.head(10).to_dicts(),
        sample_after=df_renamed.head(10).to_dicts(),
    )


# ---------------------------------------------------------------------------
# POST /evidence/{file_id}/confirm-mapping
# ---------------------------------------------------------------------------

@router.post(
    "/evidence/{file_id}/confirm-mapping",
    response_model=EvidenceFileResponse,
    summary="Confirm or override column mappings and re-normalise",
)
async def confirm_mapping(
    case_id: uuid.UUID,
    file_id: uuid.UUID,
    body: ConfirmMappingRequest,
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    db: AsyncSession = Depends(get_db),
) -> EvidenceFileResponse:
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.file_id == file_id,
            EvidenceFile.case_id == case_id,
        )
    )
    ef: EvidenceFile | None = result.scalar_one_or_none()
    if ef is None:
        raise HTTPException(status_code=404, detail="Evidence file not found.")
    if ef.dataset_type == "CELL_SITE":
        raise HTTPException(
            status_code=409,
            detail="Cell-site reference files are reprocessed through the cell-site import workflow.",
        )

    # Read vault file (immutable — never re-written)
    content = read_vault_bytes(ef.vault_storage_path, case_id)
    if content[:4] == b"PK\x03\x04" and ef.original_filename.lower().endswith(".zip"):
        content, file_type, _archive_member = extract_first_supported_zip_entry(content)
    else:
        file_type = (
            "xlsx" if content[:4] == b"PK\x03\x04"
            else "xls" if content[:4] == b"\xD0\xCF\x11\xE0"
            else "csv"
        )
    parser_template: ParserTemplate | None = None
    if ef.template_id is not None:
        template_result = await db.execute(
            select(ParserTemplate).where(
                ParserTemplate.template_id == ef.template_id
            )
        )
        parser_template = template_result.scalar_one_or_none()
    if parser_template is not None:
        header_row_index = parser_template.header_row_index
        delimiter = parser_template.delimiter
    else:
        header_row_index, delimiter = _detect_header_row(content)
    df_raw = _load_dataframe(content, file_type, header_row_index, delimiter)

    # Build ColumnMapping objects from analyst's confirmed input
    confirmed_mappings = [_item_to_mapping(item) for item in body.column_mappings]
    source_columns = set(df_raw.columns)
    if any(mapping.source_col not in source_columns for mapping in confirmed_mappings):
        raise HTTPException(
            status_code=422,
            detail="Column mappings must refer only to columns present in the evidence file.",
        )
    mapped_source_columns = [mapping.source_col for mapping in confirmed_mappings]
    if len(mapped_source_columns) != len(set(mapped_source_columns)):
        raise HTTPException(
            status_code=422,
            detail="Each source column may be mapped at most once.",
        )
    dataset_type = ef.dataset_type or "CDR"
    allowed_fields = canonical_fields(dataset_type)
    invalid_fields = {
        mapping.canonical_field
        for mapping in confirmed_mappings
        if mapping.canonical_field is not None
        and mapping.canonical_field not in allowed_fields
    }
    if invalid_fields:
        raise HTTPException(
            status_code=422,
            detail="Column mappings contain unsupported canonical fields.",
        )
    targets = [
        mapping.canonical_field
        for mapping in confirmed_mappings
        if mapping.canonical_field is not None
    ]
    if len(targets) != len(set(targets)):
        raise HTTPException(
            status_code=422,
            detail="Each canonical field may be mapped from at most one source column.",
        )

    timezone_default = (
        body.timezone_default
        or (parser_template.timezone_default if parser_template is not None else None)
        or "Asia/Kolkata"
    )
    df_norm, quality_summary = normalise_dataframe(
        df=df_raw,
        column_mappings=confirmed_mappings,
        dataset_type=dataset_type,
        file_id=str(file_id),
        timezone_default=timezone_default,
    )

    # Re-write Parquet with confirmed mapping
    write_parquet(
        df=df_norm,
        case_id=str(case_id),
        dataset_type=dataset_type,
        file_id=str(file_id),
    )
    remove_parquet_parts(str(case_id), dataset_type, str(file_id))

    # Optionally save as parser template
    if body.save_as_template and body.template_name:
        mapping_json = {
            m.source_col: m.canonical_field
            for m in confirmed_mappings
            if m.canonical_field
        }
        template = ParserTemplate(
            template_name=body.template_name,
            operator_name=body.operator_name,
            dataset_type=dataset_type,
            header_row_index=header_row_index,
            delimiter=delimiter,
            column_mapping_json=mapping_json,
            timezone_default=timezone_default,
            created_by=current_user.user_id,
        )
        db.add(template)
        await db.flush()
        ef.template_id = template.template_id

    # Update quality metrics on EvidenceFile
    ef.total_rows = quality_summary["total_rows"]
    ef.valid_rows = quality_summary["valid_rows"]
    ef.duplicate_rows = quality_summary["duplicate_rows"]
    ef.error_rows = quality_summary["error_rows"]
    ef.quality_report_json = quality_summary
    db.add(ef)

    await log_event(
        db=db,
        action_type="MAPPING_CONFIRMED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/evidence/{file_id}",
        context={
            "file_id": str(file_id),
            "dataset_type": dataset_type,
            "save_as_template": body.save_as_template,
            "template_name": body.template_name,
        },
    )

    await db.commit()
    await db.refresh(ef)
    return _evidence_file_to_response(ef)


# ---------------------------------------------------------------------------
# GET /evidence/{file_id}/quality-report
# ---------------------------------------------------------------------------

@router.get(
    "/evidence/{file_id}/quality-report",
    response_model=QualityReportResponse,
    summary="Get the full quality report for an evidence file",
)
async def quality_report(
    case_id: uuid.UUID,
    file_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> QualityReportResponse:
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.file_id == file_id,
            EvidenceFile.case_id == case_id,
        )
    )
    ef: EvidenceFile | None = result.scalar_one_or_none()
    if ef is None:
        raise HTTPException(status_code=404, detail="Evidence file not found.")
    if not ef.quality_report_json:
        raise HTTPException(
            status_code=404,
            detail="Quality report not yet generated for this file.",
        )
    qr = ef.quality_report_json
    return QualityReportResponse(
        file_id=file_id,
        total_rows=qr.get("total_rows", 0),
        valid_rows=qr.get("valid_rows", 0),
        duplicate_rows=qr.get("duplicate_rows", 0),
        error_rows=qr.get("error_rows", 0),
        flag_counts=qr.get("flag_counts", {}),
        sample_errors=qr.get("sample_errors", []),
    )


# ---------------------------------------------------------------------------
# GET /evidence/{file_id}/row/{row_num}  — raw row drill-down
# ---------------------------------------------------------------------------

@router.get(
    "/evidence/{file_id}/row/{row_num}",
    summary="Get the raw original row for Evidence Drawer drill-down",
)
async def get_raw_row(
    case_id: uuid.UUID,
    file_id: uuid.UUID,
    row_num: int,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Returns the raw_row_json for a specific 1-based source row number.
    Reads from the Parquet file — does not hit the main DB.
    """
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.file_id == file_id,
            EvidenceFile.case_id == case_id,
        )
    )
    ef: EvidenceFile | None = result.scalar_one_or_none()
    if ef is None:
        raise HTTPException(status_code=404, detail="Evidence file not found.")

    dataset_type = (ef.dataset_type or "CDR").upper()
    parquet_paths = get_parquet_paths_for_file(
        str(case_id),
        dataset_type,
        str(file_id),
    )
    if not parquet_paths:
        raise HTTPException(status_code=404, detail="Parquet file not found.")

    matching = read_parquet_rows(
        str(case_id),
        dataset_type,
        str(file_id),
        [row_num],
    )
    if matching.is_empty():
        raise HTTPException(
            status_code=404,
            detail=f"Row {row_num} not found in this file.",
        )

    raw_json_str = matching["raw_row_json"][0]
    try:
        parsed_raw = json.loads(raw_json_str)
    except (json.JSONDecodeError, TypeError):
        return {"raw_row_json": raw_json_str}
    if settings.MASK_PII_FOR_VIEWERS:
        case_role = await get_user_case_role(db, current_user, case_id)
        if should_mask_pii(current_user.role, case_role):
            return mask_analytics_data(parsed_raw, mask=True)
    return parsed_raw


@router.get(
    "/evidence/{file_id}/raw-rows",
    response_model=RawEvidenceRowsResponse,
    summary="View original evidence rows with optional normalized values",
)
async def get_raw_evidence_rows(
    case_id: uuid.UUID,
    file_id: uuid.UUID,
    request: Request,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=100, ge=1, le=500),
    search: str | None = Query(default=None, max_length=200),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> RawEvidenceRowsResponse:
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.file_id == file_id,
            EvidenceFile.case_id == case_id,
        )
    )
    evidence_file: EvidenceFile | None = result.scalar_one_or_none()
    if evidence_file is None:
        raise HTTPException(status_code=404, detail="Evidence file not found.")

    term = (search or "").strip().casefold()
    start_index = (page - 1) * limit
    total_rows = 0
    matched_rows = 0
    selected: list[tuple[int, int, list[Any]]] = []
    dataset_type = (evidence_file.dataset_type or "CDR").upper()
    temp_root = Path(settings.DUCKDB_PATH)
    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="trace-tel-raw-view-",
        dir=temp_root,
    ) as temp_dir:
        raw_path = Path(temp_dir) / "evidence.upload"
        read_vault_to_path(
            evidence_file.vault_storage_path,
            case_id,
            raw_path,
            evidence_file.sha256_hash,
        )
        file_type = file_type_for_path(raw_path, evidence_file.original_filename)
        if file_type == "zip":
            processing_path, file_type, _archive_member = (
                extract_first_supported_zip_entry_to_path(raw_path, temp_dir)
            )
        else:
            processing_path = raw_path.with_suffix(
                {"csv": ".csv", "xls": ".xls", "xlsx": ".xlsx"}[file_type]
            )
            raw_path.replace(processing_path)

        parser_template: ParserTemplate | None = None
        if evidence_file.template_id is not None:
            template_result = await db.execute(
                select(ParserTemplate).where(
                    ParserTemplate.template_id == evidence_file.template_id
                )
            )
            parser_template = template_result.scalar_one_or_none()
        if parser_template is None:
            header_row_index, delimiter = detect_header_row_from_path(
                processing_path,
                file_type,
            )
        else:
            header_row_index = parser_template.header_row_index
            delimiter = parser_template.delimiter

        headers = source_headers_from_path(
            processing_path,
            file_type,
            header_row_index,
            delimiter,
        )
        for source_line_num, source_row_num, values in iter_source_rows_from_path(
            processing_path,
            file_type,
            headers,
            header_row_index,
            delimiter,
        ):
            total_rows += 1
            if term and not any(
                term in str(value).casefold()
                for value in (*headers, *values)
                if value is not None
            ):
                continue
            matched_rows += 1
            if start_index < matched_rows <= start_index + limit:
                selected.append((source_line_num, source_row_num, values))

    normalized_by_row: dict[int, dict[str, Any]] = {}
    if selected and dataset_type == "CELL_SITE":
        source_frame = pl.DataFrame(
            [values for _, _, values in selected],
            schema=[(header, pl.Utf8) for header in headers],
            orient="row",
        )
        normalized_rows, _unmapped = normalize_cell_site_rows(source_frame)
        normalized_by_row = {
            source_row_num: {
                key: value
                for key, value in row.items()
                if key != "_provided_fields"
            }
            for (_, source_row_num, _), row in zip(selected, normalized_rows)
        }
    elif selected and dataset_type in {"CDR", "IPDR", "TOWER"}:
        if get_parquet_paths_for_file(
            str(case_id),
            dataset_type,
            str(file_id),
        ):
            row_numbers = [source_row_num for _, source_row_num, _ in selected]
            normalized_frame = read_parquet_rows(
                str(case_id),
                dataset_type,
                str(file_id),
                row_numbers,
            )
            if "source_row_num" in normalized_frame.columns:
                internal_columns = {
                    "file_id",
                    "raw_row_json",
                    "source_row_num",
                }
                for normalized_row in normalized_frame.to_dicts():
                    source_row_num = int(normalized_row["source_row_num"])
                    normalized_by_row[source_row_num] = {
                        key: _json_safe_cell(value)
                        for key, value in normalized_row.items()
                        if key not in internal_columns
                    }

    mask_pii = False
    if settings.MASK_PII_FOR_VIEWERS:
        case_role = await get_user_case_role(db, current_user, case_id)
        mask_pii = should_mask_pii(current_user.role, case_role)
    source_mappings = {
        mapping.source_col: mapping.canonical_field
        for mapping in map_columns(headers, dataset_type)
    }
    response_rows: list[RawEvidenceRow] = []
    for source_line_num, source_row_num, values in selected:
        raw_values = [_json_safe_cell(value) for value in values]
        normalized_values = normalized_by_row.get(source_row_num)
        if mask_pii:
            masked_values: list[Any] = []
            for index, value in enumerate(raw_values):
                header = headers[index] if index < len(headers) else f"column_{index + 1}"
                privacy_key = source_mappings.get(header) or header.lower().replace(" ", "_")
                masked_values.append(
                    mask_analytics_data({privacy_key: value}, mask=True)[privacy_key]
                )
            raw_values = masked_values
            if normalized_values is not None:
                normalized_values = mask_analytics_data(normalized_values, mask=True)
        response_rows.append(
            RawEvidenceRow(
                source_row_num=source_row_num,
                source_line_num=source_line_num,
                raw_values=raw_values,
                normalized_values=normalized_values,
            )
        )

    await log_event(
        db=db,
        action_type="RAW_EVIDENCE_VIEWED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=request.client.host if request.client else None,
        target_resource=f"/api/v1/cases/{case_id}/evidence/{file_id}/raw-rows",
        context={
            "case_id": str(case_id),
            "file_id": str(file_id),
            "page": page,
            "limit": limit,
            "search_applied": bool(term),
            "matched_rows": matched_rows,
            "returned_rows": len(response_rows),
        },
    )
    return RawEvidenceRowsResponse(
        file_id=file_id,
        file_name=evidence_file.original_filename,
        dataset_type=dataset_type,
        sha256_hash=evidence_file.sha256_hash,
        headers=headers,
        total_rows=total_rows,
        matched_rows=matched_rows,
        page=page,
        limit=limit,
        rows=response_rows,
    )


# ---------------------------------------------------------------------------
# POST /cell-sites/import  — import cell-site reference data
# ---------------------------------------------------------------------------

@router.post(
    "/cell-sites/import",
    status_code=status.HTTP_201_CREATED,
    summary="Import cell-site reference CSV/XLSX (SUPERVISOR+)",
)
async def import_cell_sites(
    case_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(require_min_role("SUPERVISOR")),
    _case_access: User = Depends(require_case_access),
    _heavy_job: HeavyJobSlot = Depends(require_heavy_job_slot),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Upserts cell-site reference records from a CSV or XLSX upload.
    Required columns: cell_id_norm, latitude, longitude.
    All other columns are optional.
    """
    identity_fields = (
        "global_cell_id",
        "mcc",
        "mnc",
        "lac_tac",
        "cell_number",
        "radio_technology",
    )
    fields = (
        "source_evidence_file_id",
        "global_cell_id",
        "radio_technology",
        "physical_cell_id",
        "source_sample_count",
        "source_created_epoch",
        "source_updated_epoch",
        "mcc",
        "mnc",
        "lac_tac",
        "cell_number",
        "latitude",
        "longitude",
        "azimuth_deg",
        "beamwidth_deg",
        "estimated_range_m",
        "operator",
        "site_address",
        "source_provenance",
        "verification_status",
        "verified_date",
    )
    temp_root = Path(settings.DUCKDB_PATH)
    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="trace-tel-cell-sites-",
        dir=temp_root,
    ) as temp_dir:
        upload_path, sha256_hash, file_type = await validate_upload_to_path(
            file,
            temp_dir,
            max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024,
        )
        processing_path = upload_path
        if file_type == "zip":
            processing_path, file_type, _archive_member = (
                extract_first_supported_zip_entry_to_path(upload_path, temp_dir)
            )
        header_row_index, delimiter = detect_header_row_from_path(
            processing_path,
            file_type,
        )
        source_headers = source_headers_from_path(
            processing_path,
            file_type,
            header_row_index,
            delimiter,
        )

        evidence_file: EvidenceFile | None = None
        total_rows = 0
        upserted = 0
        unmapped_columns: list[str] = []
        is_opencellid = False
        try:
            evidence_file = await write_to_vault_from_path(
                source_path=upload_path,
                sha256_hash=sha256_hash,
                original_filename=file.filename or "cell-site-reference",
                case_id=str(case_id),
                dataset_type="CELL_SITE",
                uploaded_by=str(current_user.user_id),
                db=db,
            )

            with DiskBackedDuplicateTracker(
                Path(temp_dir) / "seen-cell-sites.sqlite3"
            ) as duplicate_tracker:
                for frame in iter_source_dataframes(
                    processing_path,
                    file_type,
                    source_headers,
                    header_row_index,
                    delimiter,
                    batch_rows=500,
                ):
                    if frame.is_empty():
                        continue
                    try:
                        rows, batch_unmapped = normalize_cell_site_rows(
                            frame,
                            row_offset=total_rows,
                            is_duplicate=lambda cell_id: duplicate_tracker.is_duplicate(
                                hashlib.sha256(cell_id.encode("utf-8")).hexdigest()
                            ),
                        )
                    except ValueError as exc:
                        raise HTTPException(status_code=422, detail=str(exc)) from exc
                    if not total_rows:
                        unmapped_columns = batch_unmapped
                    total_rows += len(rows)
                    cell_ids = [row["cell_id_norm"] for row in rows]
                    existing_result = await db.execute(
                        select(CellSiteReference).where(
                            CellSiteReference.cell_id_norm.in_(cell_ids)
                        )
                    )
                    existing_sites = {
                        site.cell_id_norm: site
                        for site in existing_result.scalars().all()
                    }

                    for row in rows:
                        existing = existing_sites.get(row["cell_id_norm"])
                        if existing is None:
                            continue
                        conflicts = [
                            field
                            for field in identity_fields
                            if getattr(existing, field) is not None
                            and row[field] is not None
                            and str(getattr(existing, field)).upper()
                            != str(row[field]).upper()
                        ]
                        if conflicts:
                            raise HTTPException(
                                status_code=409,
                                detail=(
                                    f"Cell identifier {row['cell_id_norm']!r} conflicts "
                                    "with the existing network identity; no records "
                                    "were changed."
                                ),
                            )

                    for row in rows:
                        row["source_evidence_file_id"] = evidence_file.file_id
                        provided_fields = set(row["_provided_fields"])
                        existing = existing_sites.get(row["cell_id_norm"])
                        if existing is None:
                            if row["source_provenance"] is None:
                                row["source_provenance"] = (
                                    f"UPLOAD_SHA256:{sha256_hash}"
                                )
                            db.add(
                                CellSiteReference(**{
                                    key: value
                                    for key, value in row.items()
                                    if key != "_provided_fields"
                                })
                            )
                            continue
                        existing.source_evidence_file_id = evidence_file.file_id
                        changed = any(
                            field in provided_fields
                            and row[field] is not None
                            and getattr(existing, field) != row[field]
                            for field in fields
                            if field != "source_evidence_file_id"
                        )
                        for field in fields:
                            if field == "source_evidence_file_id":
                                continue
                            value = row[field]
                            if field in provided_fields and value is not None:
                                setattr(existing, field, value)
                        if changed and "verification_status" not in provided_fields:
                            existing.verification_status = "UNVERIFIED"
                            existing.verified_date = None
                        if changed and "source_provenance" not in provided_fields:
                            existing.source_provenance = (
                                f"UPLOAD_SHA256:{sha256_hash}"
                            )
                    upserted += len(rows)
                    is_opencellid = is_opencellid or any(
                        "opencellid" in (row["source_provenance"] or "").lower()
                        for row in rows
                    )
                    await db.flush()
                    db.expunge_all()

            if total_rows == 0:
                raise HTTPException(
                    status_code=422,
                    detail="The uploaded file contains no cell-site data rows.",
                )

            await log_event(
                db=db,
                action_type="CELL_SITES_IMPORT",
                outcome="SUCCESS",
                actor_id=current_user.user_id,
                actor_username=current_user.username,
                actor_role=current_user.role,
                target_resource=f"/api/v1/cases/{case_id}/cell-sites/import",
                context={
                    "upserted_count": upserted,
                    "source_file_sha256": sha256_hash,
                    "evidence_file_id": str(evidence_file.file_id),
                    "unmapped_columns": unmapped_columns,
                    "data_license": "CC BY-SA 4.0" if is_opencellid else None,
                },
            )
            await db.commit()
        except Exception as exc:
            try:
                await db.rollback()
            except Exception as rollback_error:
                exc.add_note(f"Database rollback failed: {rollback_error}")
            if evidence_file is not None:
                try:
                    Path(evidence_file.vault_storage_path).unlink(missing_ok=True)
                except OSError as cleanup_error:
                    exc.add_note(f"Vault cleanup failed: {cleanup_error}")
            raise

    assert evidence_file is not None
    return {
        "upserted": upserted,
        "evidence_file_id": str(evidence_file.file_id),
        "sha256_hash": sha256_hash,
        "unmapped_columns": unmapped_columns,
        "attribution": OPENCELLID_ATTRIBUTION if is_opencellid else None,
    }


# ---------------------------------------------------------------------------
# GET /cell-sites  — list cell-site reference records (paginated)
# ---------------------------------------------------------------------------

@router.get(
    "/cell-sites",
    response_model=CellSiteListResponse,
    summary="List cell-site reference records (paginated)",
)
async def list_cell_sites(
    case_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> CellSiteListResponse:
    from sqlalchemy import func

    case_source = CellSiteReference.source_evidence_file_id == EvidenceFile.file_id
    total_result = await db.execute(
        select(func.count())
        .select_from(CellSiteReference)
        .join(EvidenceFile, case_source)
        .where(EvidenceFile.case_id == case_id)
    )
    total = total_result.scalar_one()

    offset = (page - 1) * page_size
    rows_result = await db.execute(
        select(CellSiteReference)
        .join(EvidenceFile, case_source)
        .where(EvidenceFile.case_id == case_id)
        .order_by(CellSiteReference.cell_id_norm)
        .offset(offset)
        .limit(page_size)
    )
    sites = rows_result.scalars().all()
    attribution_result = await db.execute(
        select(func.count())
        .select_from(CellSiteReference)
        .join(EvidenceFile, case_source)
        .where(
            EvidenceFile.case_id == case_id,
            func.lower(CellSiteReference.source_provenance).contains("opencellid"),
        )
    )

    return CellSiteListResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=[CellSiteResponse.model_validate(s) for s in sites],
        attribution=(
            OPENCELLID_ATTRIBUTION
            if attribution_result.scalar_one() > 0
            else None
        ),
    )
