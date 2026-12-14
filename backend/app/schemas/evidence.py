"""
Pydantic v2 request/response schemas for the evidence ingestion API.

All models use strict types and field aliases where needed for
JSON serialisation compatibility.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator


# ---------------------------------------------------------------------------
# Column mapping schemas
# ---------------------------------------------------------------------------

class ColumnMappingItem(BaseModel):
    """Represents the mapping of one source column to a canonical field."""

    source_col: str = Field(..., description="Original column name from the uploaded file.")
    canonical_field: Optional[str] = Field(
        None, description="Target canonical field name; null if unmapped."
    )
    confidence: float = Field(
        ..., ge=0.0, le=1.0, description="Match confidence from 0.0 to 1.0."
    )
    match_method: str = Field(
        ..., description="One of: normalized_exact, fuzzy, unmatched, ambiguous, manual."
    )
    candidate_fields: list[str] = Field(
        default_factory=list,
        description="Possible canonical fields when the match is ambiguous.",
    )


class MappingPreviewResponse(BaseModel):
    """Returned by GET /evidence/{file_id}/mapping-preview."""

    file_id: UUID
    proposed_mappings: list[ColumnMappingItem]
    sample_before: list[dict[str, Any]] = Field(
        ..., description="Up to 10 raw rows using original column names."
    )
    sample_after: list[dict[str, Any]] = Field(
        ..., description="Up to 10 rows after applying proposed mappings."
    )


# ---------------------------------------------------------------------------
# Confirm mapping request
# ---------------------------------------------------------------------------

class ConfirmMappingRequest(BaseModel):
    """Body for POST /evidence/{file_id}/confirm-mapping."""

    column_mappings: list[ColumnMappingItem] = Field(
        ..., description="Full list of mappings, including analyst overrides."
    )
    save_as_template: bool = Field(
        False, description="If true, save this mapping as a reusable parser template."
    )
    template_name: Optional[str] = Field(
        None, description="Required when save_as_template is true."
    )
    operator_name: Optional[str] = Field(
        None, description="Optional operator label for the saved template."
    )
    timezone_default: Optional[str] = Field(
        None,
        description="Optional IANA timezone override for source timestamps without offsets.",
    )

    @field_validator("timezone_default")
    @classmethod
    def timezone_must_be_valid(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone_default must be a valid IANA timezone.") from exc
        return value

    @model_validator(mode="after")
    def template_options_must_be_complete(self) -> "ConfirmMappingRequest":
        if self.save_as_template:
            if not self.template_name or not self.template_name.strip():
                raise ValueError("template_name is required when save_as_template is true.")
            if not any(item.canonical_field for item in self.column_mappings):
                raise ValueError("A parser template requires at least one confirmed mapping.")
        return self


# ---------------------------------------------------------------------------
# Evidence file response
# ---------------------------------------------------------------------------

class EvidenceFileResponse(BaseModel):
    """Summary of an ingested evidence file."""

    file_id: UUID
    original_filename: str
    sha256_hash: str
    dataset_type: Optional[str]
    file_size_bytes: Optional[int]
    total_rows: Optional[int]
    valid_rows: Optional[int]
    duplicate_rows: Optional[int]
    error_rows: Optional[int]
    uploaded_at: str = Field(..., description="ISO 8601 UTC timestamp.")
    vault_storage_path: str
    parser_version: Optional[str]

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Quality report
# ---------------------------------------------------------------------------

class QualityReportResponse(BaseModel):
    """Full quality summary returned by GET /evidence/{file_id}/quality-report."""

    file_id: UUID
    total_rows: int
    valid_rows: int
    duplicate_rows: int
    error_rows: int
    flag_counts: dict[str, int] = Field(
        ..., description="Count of each validation flag across all rows."
    )
    sample_errors: list[dict[str, Any]] = Field(
        ..., description="Up to 10 example rows with validation flags."
    )


class RawEvidenceRow(BaseModel):
    """Unmodified source cells and corresponding normalized fields for one row."""

    source_row_num: int
    source_line_num: int
    raw_values: list[Any]
    normalized_values: dict[str, Any] | None = None


class RawEvidenceRowsResponse(BaseModel):
    """Page of raw rows from the immutable evidence vault."""

    file_id: UUID
    file_name: str
    dataset_type: str
    sha256_hash: str
    headers: list[str]
    total_rows: int
    matched_rows: int
    page: int
    limit: int
    rows: list[RawEvidenceRow]


# ---------------------------------------------------------------------------
# Upload response
# ---------------------------------------------------------------------------

class EvidenceUploadResponse(BaseModel):
    """Returned immediately after a successful POST /evidence/upload."""

    file_id: UUID
    sha256_hash: str
    dataset_type: str
    original_filename: str
    proposed_mappings: list[ColumnMappingItem]
    sample_rows: list[dict[str, Any]] = Field(
        ..., description="Up to 10 raw rows from the file for analyst preview."
    )
    quality_summary: dict[str, Any]


class ParserTemplateResponse(BaseModel):
    template_id: UUID
    template_name: str
    operator_name: Optional[str]
    dataset_type: Optional[str]
    header_row_index: int
    delimiter: str
    timezone_default: str
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Cell-site schemas
# ---------------------------------------------------------------------------

class CellSiteResponse(BaseModel):
    """Single cell-site reference record."""

    cell_id_norm: str
    global_cell_id: Optional[str]
    radio_technology: Optional[str]
    source_evidence_file_id: Optional[UUID]
    physical_cell_id: Optional[int]
    source_sample_count: Optional[int]
    source_created_epoch: Optional[int]
    source_updated_epoch: Optional[int]
    mcc: Optional[int]
    mnc: Optional[int]
    lac_tac: Optional[int]
    cell_number: Optional[int]
    latitude: Optional[float]
    longitude: Optional[float]
    azimuth_deg: Optional[int]
    beamwidth_deg: int
    estimated_range_m: int
    operator: Optional[str]
    site_address: Optional[str]
    source_provenance: Optional[str]
    verification_status: str
    verified_date: Optional[date]

    model_config = {"from_attributes": True}


class CellSiteListResponse(BaseModel):
    """Paginated list of cell-site records."""

    total: int
    page: int
    page_size: int
    items: list[CellSiteResponse]
    attribution: Optional[str] = None
