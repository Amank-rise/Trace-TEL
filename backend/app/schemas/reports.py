"""Request and response contracts for immutable case reports."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ReportCreateRequest(BaseModel):
    report_type: Literal["PDF", "XLSX"]


class ReportResponse(BaseModel):
    report_id: UUID
    case_id: UUID
    report_type: str
    filter_snapshot_json: dict[str, Any] | None
    report_sha256: str | None
    generated_by: UUID
    app_version: str | None
    generated_at: datetime
    has_digital_signature: bool = False
    has_artifact_signature: bool = False

    model_config = {"from_attributes": True}


class ReportGenerateResponse(ReportResponse):
    download_url: str = Field(..., description="Authenticated URL for downloading the report.")
