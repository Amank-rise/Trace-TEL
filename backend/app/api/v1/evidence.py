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

import csv
import hashlib
import io
import json
import math
import uuid
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Iterator, Optional

import polars as pl
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.audit import log_event
from app.core.privacy import mask_analytics_data, should_mask_pii
from app.core.rbac import (
    get_current_user,
    get_user_case_role,
    require_case_access,
    require_min_role,
)
from app.db.models import CellSiteReference, EvidenceFile, ParserTemplate, User
from app.db.session import get_db
from app.ingestion.file_validator import (
    extract_first_supported_zip_entry,
    validate_and_hash_upload,
)
from app.ingestion.cell_site import normalize_cell_site_rows
from app.ingestion.fuzzy_mapper import ColumnMapping, canonical_fields, map_columns
from app.ingestion.normaliser import normalise_dataframe
from app.ingestion.parquet_writer import get_parquet_paths, read_parquet_file, write_parquet
from app.ingestion.preamble_detector import detect_header_row
from app.ingestion.vault_writer import read_vault_bytes, write_to_vault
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
        return pl.read_excel(
            io.BytesIO(content),
            engine="calamine",
            read_options={"skip_rows": header_row_index},
        )
    else:
        # CSV — detect encoding
        try:
            content.decode("utf-8", errors="strict")
            encoding = "utf8"
        except UnicodeDecodeError:
            encoding = "latin1"

        return pl.read_csv(
            io.BytesIO(content),
            separator=delimiter,
            skip_rows=header_row_index,
            infer_schema_length=1000,
            ignore_errors=True,
            encoding=encoding,
        )


def _json_safe_cell(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _source_headers(
    content: bytes,
    file_type: str,
    header_row_index: int,
    delimiter: str,
) -> list[str]:
    if file_type == "xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            row = next(
                worksheet.iter_rows(
                    min_row=header_row_index + 1,
                    max_row=header_row_index + 1,
                    values_only=True,
                ),
                (),
            )
            if not row:
                raise HTTPException(status_code=422, detail="No header row found in evidence file.")
            return [str(value) if value is not None else "" for value in row]
        finally:
            workbook.close()

    if file_type == "xls":
        frame = _load_dataframe(content, file_type, header_row_index, delimiter)
        return [str(column) for column in frame.columns]

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    lines = text.splitlines(keepends=True)
    if header_row_index >= len(lines):
        raise HTTPException(status_code=422, detail="No header row found in evidence file.")
    reader = csv.reader(
        io.StringIO("".join(lines[header_row_index:])),
        delimiter=delimiter,
        strict=True,
    )
    try:
        headers = next(reader)
    except StopIteration as exc:
        raise HTTPException(status_code=422, detail="No header row found in evidence file.") from exc
    except csv.Error as exc:
        raise HTTPException(status_code=422, detail="The evidence header row is malformed.") from exc
    return headers


def _iter_source_rows(
    content: bytes,
    file_type: str,
    header_row_index: int,
    delimiter: str,
) -> Iterator[tuple[int, int, list[Any]]]:
    """Yield physical source line, logical data row, and untouched cell values."""
    if file_type == "xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            row_num = 0
            for line_num, row in enumerate(
                worksheet.iter_rows(min_row=header_row_index + 2, values_only=True),
                start=header_row_index + 2,
            ):
                values = [_json_safe_cell(value) for value in row]
                if not any(value is not None and value != "" for value in values):
                    continue
                row_num += 1
                yield line_num, row_num, values
        finally:
            workbook.close()
        return

    if file_type == "xls":
        frame = _load_dataframe(content, file_type, header_row_index, delimiter)
        row_num = 0
        for line_num, row in enumerate(frame.iter_rows(named=False), start=header_row_index + 2):
            values = [_json_safe_cell(value) for value in row]
            if not any(value is not None and value != "" for value in values):
                continue
            row_num += 1
            yield line_num, row_num, values
        return

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    lines = text.splitlines(keepends=True)
    if header_row_index >= len(lines):
        raise HTTPException(status_code=422, detail="No header row found in evidence file.")
    reader = csv.reader(
        io.StringIO("".join(lines[header_row_index:])),
        delimiter=delimiter,
        strict=True,
    )
    try:
        next(reader)
        row_num = 0
        previous_end_line = reader.line_num
        for values in reader:
            source_line_num = header_row_index + previous_end_line + 1
            previous_end_line = reader.line_num
            if not values or not any(value != "" for value in values):
                continue
            row_num += 1
            yield source_line_num, row_num, values
    except csv.Error as exc:
        raise HTTPException(status_code=422, detail="The evidence file contains a malformed CSV row.") from exc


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
    _case_access: User = Depends(require_case_access),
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

    # --- Step 1: Validate + hash ---
    content, sha256_hash, file_type = await validate_and_hash_upload(
        file, max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    )
    processing_content = content
    if file_type == "zip":
        processing_content, file_type, archive_member = extract_first_supported_zip_entry(content)
    else:
        archive_member = None

    # --- Step 2: Use the selected source template or detect preamble + delimiter ---
    if parser_template is not None:
        header_row_index = parser_template.header_row_index
        delimiter = parser_template.delimiter
    else:
        header_row_index, delimiter = detect_header_row(processing_content)

    # --- Step 3: Load into Polars ---
    df_raw = _load_dataframe(processing_content, file_type, header_row_index, delimiter)

    if df_raw.is_empty():
        raise HTTPException(
            status_code=422,
            detail="The uploaded file contains no data rows after preamble detection.",
        )

    # --- Step 4: Apply the confirmed template or conservatively map known aliases ---
    column_mappings = (
        _template_mappings(df_raw.columns, parser_template, dataset_type)
        if parser_template is not None
        else map_columns(df_raw.columns, dataset_type)
    )
    timezone_default = (
        parser_template.timezone_default
        if parser_template is not None
        else "Asia/Kolkata"
    )

    # Normalize and validate before persisting either the source or derived file.
    file_id = uuid.uuid4()
    file_id_str = str(file_id)
    df_norm, quality_summary = normalise_dataframe(
        df=df_raw,
        column_mappings=column_mappings,
        dataset_type=dataset_type,
        file_id=file_id_str,
        timezone_default=timezone_default,
    )

    evidence_file: EvidenceFile | None = None
    parquet_path: str | None = None
    try:
        # Persist only after parsing/normalization succeeds.
        evidence_file = await write_to_vault(
            content_bytes=content,
            sha256_hash=sha256_hash,
            original_filename=file.filename or "upload",
            case_id=str(case_id),
            dataset_type=dataset_type,
            uploaded_by=str(current_user.user_id),
            db=db,
            template_id=normalized_template_id,
            file_id=file_id,
        )
        parquet_path = write_parquet(
            df=df_norm,
            case_id=str(case_id),
            dataset_type=dataset_type,
            file_id=file_id_str,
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
        if parquet_path is not None:
            try:
                Path(parquet_path).unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(f"Parquet cleanup failed: {cleanup_error}")
        raise

    assert evidence_file is not None
    await db.refresh(evidence_file)

    sample_rows = df_raw.head(10).to_dicts()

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
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> MappingPreviewResponse:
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
        header_row_index, delimiter = detect_header_row(content)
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
        header_row_index, delimiter = detect_header_row(content)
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

    dataset_type = (ef.dataset_type or "CDR").lower()
    from pathlib import Path
    parquet_path = (
        Path(settings.DUCKDB_PATH)
        / f"case_{case_id}"
        / dataset_type
        / f"{file_id}.parquet"
    )
    if not parquet_path.exists():
        raise HTTPException(status_code=404, detail="Parquet file not found.")

    df = read_parquet_file(parquet_path, case_id)

    matching = df.filter(pl.col("source_row_num") == row_num)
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

    original_content = read_vault_bytes(evidence_file.vault_storage_path, case_id)
    if hashlib.sha256(original_content).hexdigest() != evidence_file.sha256_hash:
        raise HTTPException(
            status_code=500,
            detail="Evidence vault integrity verification failed; raw rows were not returned.",
        )

    content = original_content
    if content.startswith(b"PK\x03\x04") and evidence_file.original_filename.lower().endswith(".zip"):
        content, file_type, _archive_member = extract_first_supported_zip_entry(content)
    elif content.startswith(b"PK\x03\x04"):
        file_type = "xlsx"
    elif content.startswith(b"\xD0\xCF\x11\xE0"):
        file_type = "xls"
    else:
        file_type = "csv"

    parser_template: ParserTemplate | None = None
    if evidence_file.template_id is not None:
        template_result = await db.execute(
            select(ParserTemplate).where(
                ParserTemplate.template_id == evidence_file.template_id
            )
        )
        parser_template = template_result.scalar_one_or_none()
    if parser_template is None:
        header_row_index, delimiter = detect_header_row(content)
    else:
        header_row_index = parser_template.header_row_index
        delimiter = parser_template.delimiter

    headers = _source_headers(content, file_type, header_row_index, delimiter)
    term = (search or "").strip().casefold()
    start_index = (page - 1) * limit
    total_rows = 0
    matched_rows = 0
    selected: list[tuple[int, int, list[Any]]] = []
    for source_line_num, source_row_num, values in _iter_source_rows(
        content,
        file_type,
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
    dataset_type = (evidence_file.dataset_type or "CDR").upper()
    if selected and dataset_type == "CELL_SITE":
        source_frame = _load_dataframe(content, file_type, header_row_index, delimiter)
        normalized_rows, _unmapped = normalize_cell_site_rows(source_frame)
        normalized_by_row = {
            index: {
                key: value
                for key, value in row.items()
                if key != "_provided_fields"
            }
            for index, row in enumerate(normalized_rows, start=1)
            if start_index < index <= start_index + limit
        }
    elif selected and dataset_type in {"CDR", "IPDR", "TOWER"}:
        parquet_path = (
            Path(settings.DUCKDB_PATH)
            / f"case_{case_id}"
            / dataset_type.lower()
            / f"{file_id}.parquet"
        )
        if parquet_path.is_file():
            normalized_frame = read_parquet_file(parquet_path, case_id)
            if "source_row_num" in normalized_frame.columns:
                row_numbers = [source_row_num for _, source_row_num, _ in selected]
                page_frame = normalized_frame.filter(
                    pl.col("source_row_num").is_in(row_numbers)
                )
                internal_columns = {
                    "file_id",
                    "raw_row_json",
                    "source_row_num",
                }
                for normalized_row in page_frame.to_dicts():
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
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Upserts cell-site reference records from a CSV or XLSX upload.
    Required columns: cell_id_norm, latitude, longitude.
    All other columns are optional.
    """
    content, sha256_hash, file_type = await validate_and_hash_upload(file)
    header_row_index, delimiter = detect_header_row(content)
    df = _load_dataframe(content, file_type, header_row_index, delimiter)

    try:
        rows, unmapped_columns = normalize_cell_site_rows(df)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    cell_ids = [row["cell_id_norm"] for row in rows]
    existing_result = await db.execute(
        select(CellSiteReference).where(CellSiteReference.cell_id_norm.in_(cell_ids))
    )
    existing_sites = {
        site.cell_id_norm: site for site in existing_result.scalars().all()
    }

    identity_fields = (
        "global_cell_id",
        "mcc",
        "mnc",
        "lac_tac",
        "cell_number",
        "radio_technology",
    )
    for row in rows:
        existing = existing_sites.get(row["cell_id_norm"])
        if existing is None:
            continue
        conflicts = [
            field
            for field in identity_fields
            if getattr(existing, field) is not None
            and row[field] is not None
            and str(getattr(existing, field)).upper() != str(row[field]).upper()
        ]
        if conflicts:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cell identifier {row['cell_id_norm']!r} conflicts with the "
                    "existing network identity; no records were changed."
                ),
            )

    evidence_file = await write_to_vault(
        content_bytes=content,
        sha256_hash=sha256_hash,
        original_filename=file.filename or "cell-site-reference",
        case_id=str(case_id),
        dataset_type="CELL_SITE",
        uploaded_by=str(current_user.user_id),
        db=db,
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
    for row in rows:
        row["source_evidence_file_id"] = evidence_file.file_id
        provided_fields = set(row["_provided_fields"])
        existing = existing_sites.get(row["cell_id_norm"])
        if existing is None:
            if row["source_provenance"] is None:
                row["source_provenance"] = f"UPLOAD_SHA256:{sha256_hash}"
            db.add(
                CellSiteReference(**{
                    key: value for key, value in row.items()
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
            if field not in {"source_evidence_file_id"}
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
            existing.source_provenance = f"UPLOAD_SHA256:{sha256_hash}"

    upserted = len(rows)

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
            "data_license": (
                "CC BY-SA 4.0"
                if any("opencellid" in (row["source_provenance"] or "").lower() for row in rows)
                else None
            ),
        },
    )
    await db.commit()
    return {
        "upserted": upserted,
        "evidence_file_id": str(evidence_file.file_id),
        "sha256_hash": sha256_hash,
        "unmapped_columns": unmapped_columns,
        "attribution": (
            OPENCELLID_ATTRIBUTION
            if any("opencellid" in (row["source_provenance"] or "").lower() for row in rows)
            else None
        ),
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
