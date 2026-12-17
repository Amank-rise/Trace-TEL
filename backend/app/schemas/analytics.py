"""Response contracts for case-scoped analytical views."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, model_validator
class AnalyticsSummaryResponse(BaseModel):
    evidence_files: int
    datasets: dict[str, dict[str, int]]
    quality_totals: dict[str, int]
    limitations: list[str]


class TopEntitiesResponse(BaseModel):
    subscribers: list[str]
    cells: list[str]


class EntitySuggestion(BaseModel):
    kind: str
    value: str


class EntitySuggestionResponse(BaseModel):
    items: list[EntitySuggestion]


class TimelineResponse(BaseModel):
    subscriber_id: str
    total_matching: int
    events: list[dict[str, Any]]
    limitations: list[str]


class TopContactsResponse(BaseModel):
    subscriber_id: str
    contacts: list[dict[str, Any]]
    duplicates_excluded: int
    limitations: list[str]


class TopIPDRDestinationsResponse(BaseModel):
    subscriber_id: str
    destinations: list[dict[str, Any]]
    duplicates_excluded: int
    invalid_destination_rows: int
    limitations: list[str]


class TowerObservationResponse(BaseModel):
    subscriber_id: str | None
    cell_id: str | None
    timestamp_utc: str | None
    event_type: str | None
    sector: str | None
    validation_flags: list[str]
    source_ref: dict[str, Any]
    interpretation: str


class TowerObservationsResponse(BaseModel):
    total_matching: int
    observations: list[TowerObservationResponse]


class CorrelationRunRequest(BaseModel):
    window_seconds: int = Field(default=300, ge=1, le=1800)
    start_utc: datetime | None = None
    end_utc: datetime | None = None

    @model_validator(mode="after")
    def validate_time_window(self) -> "CorrelationRunRequest":
        if (self.start_utc is None) != (self.end_utc is None):
            raise ValueError("Provide both start_utc and end_utc, or neither.")
        for field_name, value in (
            ("start_utc", self.start_utc),
            ("end_utc", self.end_utc),
        ):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError(f"{field_name} must include an explicit timezone offset.")
        if (
            self.start_utc is not None
            and self.end_utc is not None
            and self.start_utc > self.end_utc
        ):
            raise ValueError("start_utc must be earlier than or equal to end_utc.")
        return self


class CorrelationFindingResponse(BaseModel):
    model_config = {"from_attributes": True}

    finding_id: UUID
    rule_code: str
    rule_description: str | None
    primary_entity: str | None
    secondary_entity: str | None
    time_delta_sec: int | None
    confidence_note: str | None
    source_refs_json: dict[str, Any] | None
    analyst_status: str
    analyst_note: str | None
    reviewed_by: UUID | None
    reviewed_at: datetime | None


class CorrelationRunResponse(BaseModel):
    processed_records: int
    invalid_timestamp_rows_excluded: int
    candidate_count: int
    inserted_count: int
    existing_count: int
    limitations: list[str]


class CorrelationFindingsPage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[CorrelationFindingResponse]


class FindingReviewRequest(BaseModel):
    analyst_status: str = Field(
        ...,
        pattern="^(UNVERIFIED|RELEVANT|REQUIRES_VERIFICATION|NOT_RELEVANT)$",
    )
    analyst_note: str | None = Field(default=None, max_length=5000)


class InsightsResponse(BaseModel):
    subscriber_id: str | None
    hourly_activity: list[dict[str, Any]]
    night_activity: dict[str, Any]
    call_types: list[dict[str, Any]]
    duration_buckets: list[dict[str, Any]]
    ipdr_protocols: list[dict[str, Any]]
    silent_periods: list[dict[str, Any]]
    short_duration_bursts: list[dict[str, Any]]
    limitations: list[str]


class LinkGraphResponse(BaseModel):
    subscriber_id: str | None
    total_nodes: int
    truncated: bool
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    limitations: list[str]


class CompareSubscribersResponse(BaseModel):
    subscribers: list[str]
    per_subscriber: list[dict[str, Any]]
    shared_contacts: list[dict[str, Any]]
    shared_cells: list[dict[str, Any]]
    shared_imeis: list[dict[str, Any]]
    limitations: list[str]


class TrajectoryResponse(BaseModel):
    subscriber_id: str | None
    cell_sites: list[dict[str, Any]]
    total_matching: int
    points: list[dict[str, Any]]
    unmapped_cell_ids: list[str]
    limitations: list[str]


class ImeiTrackerResponse(BaseModel):
    links: list[dict[str, Any]]
    limitations: list[str]


class CommonDumpIdentifiersResponse(BaseModel):
    selected_files: list[dict[str, Any]]
    identifiers: list[dict[str, Any]]
    limitations: list[str]


class SuspectProfileResponse(BaseModel):
    subscriber_id: str
    summary: dict[str, Any]
    night_base: dict[str, Any]
    day_base: dict[str, Any]
    imeis: list[dict[str, Any]]
    top_contacts: list[dict[str, Any]]
    top_ipdr_destinations: list[dict[str, Any]]
    silent_periods: list[dict[str, Any]]
    short_duration_bursts: list[dict[str, Any]]
    correlation_alerts: list[dict[str, Any]]
    limitations: list[str]


