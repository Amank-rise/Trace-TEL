"""Case-scoped, source-linked analytics endpoints."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.service import (
    build_case_summary,
    build_common_dump_identifiers,
    build_insights,
    build_imei_tracker,
    build_link_graph,
    build_suspect_profile,
    build_timeline,
    build_trajectory,
    compare_subscribers,
    generate_candidate_findings,
    load_case_dataset,
    load_case_datasets,
    top_case_entities,
    top_contacts,
    top_ipdr_destinations,
    tower_observations,
)
from app.config import settings
from app.core.audit import log_event
from app.core.privacy import mask_analytics_data, should_mask_pii
from app.core.heavy_jobs import HeavyJobSlot, require_heavy_job_slot
from app.core.rbac import (
    get_current_user,
    get_user_case_role,
    require_case_access,
    require_case_role,
    require_min_role,
)
from app.db.models import Case, CellSiteReference, CorrelationFinding, EvidenceFile, User
from app.db.session import get_db
from app.schemas.analytics import (
    AnalyticsSummaryResponse,
    CompareSubscribersResponse,
    CommonDumpIdentifiersResponse,
    CorrelationFindingResponse,
    CorrelationFindingsPage,
    CorrelationRunRequest,
    CorrelationRunResponse,
    FindingReviewRequest,
    InsightsResponse,
    ImeiTrackerResponse,
    LinkGraphResponse,
    SuspectProfileResponse,
    TimelineResponse,
    TopEntitiesResponse,
    TopContactsResponse,
    TopIPDRDestinationsResponse,
    TowerObservationsResponse,
    TrajectoryResponse,
)

router = APIRouter(
    prefix="/api/v1/cases/{case_id}/analytics",
    tags=["Case Analytics"],
)


TModel = TypeVar("TModel", bound=BaseModel)


async def _finalize_analytics_response(
    model_cls: type[TModel],
    payload: TModel | dict[str, Any],
    db: AsyncSession,
    current_user: User,
    case_id: uuid.UUID,
) -> TModel:
    model = (
        payload
        if isinstance(payload, BaseModel)
        else model_cls.model_validate(payload)
    )
    if settings.MASK_PII_FOR_VIEWERS:
        case_role = await get_user_case_role(db, current_user, case_id)
        if should_mask_pii(current_user.role, case_role):
            return model_cls.model_validate(
                mask_analytics_data(model.model_dump(), mask=True)
            )
    return model


async def _audit_analytics_read(
    db: AsyncSession,
    current_user: User,
    case_id: uuid.UUID,
    action_type: str,
    context: dict[str, Any] | None = None,
) -> None:
    await log_event(
        db=db,
        action_type=action_type,
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/analytics",
        context={"case_id": str(case_id), **(context or {})},
    )


def _validate_time_range(
    start_utc: datetime | None,
    end_utc: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    if start_utc is not None:
        if start_utc.tzinfo is None or start_utc.utcoffset() is None:
            raise HTTPException(
                status_code=422,
                detail="start_utc must include an explicit timezone offset.",
            )
        start_utc = start_utc.astimezone(timezone.utc)
    if end_utc is not None:
        if end_utc.tzinfo is None or end_utc.utcoffset() is None:
            raise HTTPException(
                status_code=422,
                detail="end_utc must include an explicit timezone offset.",
            )
        end_utc = end_utc.astimezone(timezone.utc)
    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise HTTPException(
            status_code=422,
            detail="start_utc must be earlier than or equal to end_utc.",
        )
    return start_utc, end_utc


@router.get("/summary", response_model=AnalyticsSummaryResponse)
async def get_case_analytics_summary(
    case_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsSummaryResponse:
    result = await db.execute(
        select(EvidenceFile).where(EvidenceFile.case_id == case_id)
    )
    summary = build_case_summary(list(result.scalars().all()))
    await _audit_analytics_read(
        db, current_user, case_id, "ANALYTICS_SUMMARY_VIEW"
    )
    return AnalyticsSummaryResponse.model_validate(summary)


@router.get("/top-entities", response_model=TopEntitiesResponse)
async def get_top_case_entities(
    case_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> TopEntitiesResponse:
    datasets = await load_case_datasets(db, case_id)
    result = top_case_entities(datasets)
    await _audit_analytics_read(
        db, current_user, case_id, "ANALYTICS_TOP_ENTITIES_VIEW"
    )
    return await _finalize_analytics_response(
        TopEntitiesResponse, result, db, current_user, case_id
    )


@router.get("/timeline", response_model=TimelineResponse)
async def get_subscriber_timeline(
    case_id: uuid.UUID,
    subscriber_id: str = Query(..., min_length=1, max_length=50),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> TimelineResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    datasets = await load_case_datasets(db, case_id)
    events, total = build_timeline(
        datasets,
        subscriber_id,
        start_utc=start_utc,
        end_utc=end_utc,
        limit=limit,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_TIMELINE_VIEW",
        {
            "start_filter_applied": start_utc is not None,
            "end_filter_applied": end_utc is not None,
            "result_count": total,
        },
    )
    return await _finalize_analytics_response(
        TimelineResponse,
        TimelineResponse(
            subscriber_id=subscriber_id,
            total_matching=total,
            events=events,
            limitations=[
                "The timeline reflects imported records and may contain gaps or source errors.",
                "A record associated with a cell does not establish exact device coordinates.",
            ],
        ),
        db,
        current_user,
        case_id,
    )


@router.get("/cdr/top-contacts", response_model=TopContactsResponse)
async def get_top_contacts(
    case_id: uuid.UUID,
    subscriber_id: str = Query(..., min_length=1, max_length=50),
    limit: int = Query(default=20, ge=1, le=100),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> TopContactsResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    cdr = await load_case_dataset(db, case_id, "CDR")
    result = top_contacts(
        cdr,
        subscriber_id,
        limit,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_CDR_CONTACTS_VIEW",
        {
            "result_count": len(result["contacts"]),
            "start_filter_applied": start_utc is not None,
            "end_filter_applied": end_utc is not None,
        },
    )
    return await _finalize_analytics_response(
        TopContactsResponse, result, db, current_user, case_id
    )


@router.get("/ipdr/destinations", response_model=TopIPDRDestinationsResponse)
async def get_top_ipdr_destinations(
    case_id: uuid.UUID,
    subscriber_id: str = Query(..., min_length=1, max_length=50),
    limit: int = Query(default=20, ge=1, le=100),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> TopIPDRDestinationsResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    ipdr = await load_case_dataset(db, case_id, "IPDR")
    result = top_ipdr_destinations(
        ipdr,
        subscriber_id,
        limit,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_IPDR_DESTINATIONS_VIEW",
        {
            "result_count": len(result["destinations"]),
            "start_filter_applied": start_utc is not None,
            "end_filter_applied": end_utc is not None,
        },
    )
    return await _finalize_analytics_response(
        TopIPDRDestinationsResponse, result, db, current_user, case_id
    )


@router.get("/tower/observations", response_model=TowerObservationsResponse)
async def get_tower_observations(
    case_id: uuid.UUID,
    subscriber_id: str | None = Query(default=None, min_length=1, max_length=50),
    cell_id: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=100, ge=1, le=500),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> TowerObservationsResponse:
    if subscriber_id is None and cell_id is None:
        raise HTTPException(
            status_code=422,
            detail="Provide at least one of subscriber_id or cell_id.",
        )
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    tower = await load_case_dataset(db, case_id, "TOWER")
    observations, total = tower_observations(
        tower,
        subscriber_id=subscriber_id,
        cell_id=cell_id,
        limit=limit,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_TOWER_OBSERVATIONS_VIEW",
        {
            "result_count": total,
            "start_filter_applied": start_utc is not None,
            "end_filter_applied": end_utc is not None,
        },
    )
    return await _finalize_analytics_response(
        TowerObservationsResponse,
        TowerObservationsResponse(total_matching=total, observations=observations),
        db,
        current_user,
        case_id,
    )


@router.get("/findings", response_model=CorrelationFindingsPage)
async def list_correlation_findings(
    case_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    rule_code: str | None = Query(default=None, min_length=1, max_length=50),
    analyst_status: str | None = Query(
        default=None,
        pattern="^(UNVERIFIED|RELEVANT|REQUIRES_VERIFICATION|NOT_RELEVANT)$",
    ),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> CorrelationFindingsPage:
    conditions = [CorrelationFinding.case_id == case_id]
    if rule_code:
        conditions.append(CorrelationFinding.rule_code == rule_code)
    if analyst_status:
        conditions.append(CorrelationFinding.analyst_status == analyst_status)
    total_result = await db.execute(
        select(func.count()).select_from(CorrelationFinding).where(*conditions)
    )
    total = int(total_result.scalar_one())
    result = await db.execute(
        select(CorrelationFinding)
        .where(*conditions)
        .order_by(
            CorrelationFinding.analyst_status,
            CorrelationFinding.rule_code,
            CorrelationFinding.primary_entity,
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = list(result.scalars().all())
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_FINDINGS_VIEW",
        {"result_count": len(items)},
    )
    return await _finalize_analytics_response(
        CorrelationFindingsPage,
        CorrelationFindingsPage(
            total=total,
            page=page,
            page_size=page_size,
            items=[CorrelationFindingResponse.model_validate(item) for item in items],
        ),
        db,
        current_user,
        case_id,
    )


async def _load_case_cell_sites(
    db: AsyncSession,
    case_id: uuid.UUID,
) -> list[dict[str, Any]]:
    site_rows = await db.execute(
        select(CellSiteReference)
        .join(
            EvidenceFile,
            CellSiteReference.source_evidence_file_id == EvidenceFile.file_id,
        )
        .where(EvidenceFile.case_id == case_id)
        .order_by(CellSiteReference.cell_id_norm)
    )
    return [
        {
            "cell_id_norm": site.cell_id_norm,
            "latitude": site.latitude,
            "longitude": site.longitude,
            "azimuth_deg": site.azimuth_deg,
            "beamwidth_deg": site.beamwidth_deg,
            "estimated_range_m": site.estimated_range_m,
            "operator": site.operator,
            "site_address": site.site_address,
            "verification_status": site.verification_status,
            "source_provenance": site.source_provenance,
        }
        for site in site_rows.scalars().all()
    ]


@router.post("/correlations/run", response_model=CorrelationRunResponse)
async def run_case_correlations(
    case_id: uuid.UUID,
    body: CorrelationRunRequest,
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    job_slot: HeavyJobSlot = Depends(require_heavy_job_slot),
    db: AsyncSession = Depends(get_db),
) -> CorrelationRunResponse:
    case_result = await db.execute(
        select(Case).where(Case.case_id == case_id).with_for_update()
    )
    if case_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Case not found.")

    start_utc, end_utc = _validate_time_range(body.start_utc, body.end_utc)
    datasets = await load_case_datasets(db, case_id)
    cell_sites = await _load_case_cell_sites(db, case_id)
    try:
        candidates, run_stats = await job_slot.run_sync(
            generate_candidate_findings,
            datasets,
            window_seconds=body.window_seconds,
            start_utc=start_utc,
            end_utc=end_utc,
            cell_sites=cell_sites,
        )
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    existing_result = await db.execute(
        select(
            CorrelationFinding.rule_code,
            CorrelationFinding.primary_entity,
            CorrelationFinding.secondary_entity,
        ).where(CorrelationFinding.case_id == case_id)
    )
    existing_keys = {
        (rule_code, primary_entity, secondary_entity)
        for rule_code, primary_entity, secondary_entity in existing_result.all()
    }

    new_findings = []
    existing_count = 0
    for candidate in candidates:
        key = (
            candidate["rule_code"],
            candidate["primary_entity"],
            candidate["secondary_entity"],
        )
        if key in existing_keys:
            existing_count += 1
            continue
        existing_keys.add(key)
        new_findings.append(
            CorrelationFinding(
                case_id=case_id,
                rule_code=candidate["rule_code"],
                rule_description=candidate["rule_description"],
                rule_params_json=candidate["rule_params_json"],
                primary_entity=candidate["primary_entity"],
                secondary_entity=candidate["secondary_entity"],
                time_delta_sec=candidate["time_delta_sec"],
                confidence_note=candidate["confidence_note"],
                source_refs_json=candidate["source_refs_json"],
                analyst_status="UNVERIFIED",
            )
        )
    db.add_all(new_findings)
    await db.flush()
    await log_event(
        db=db,
        action_type="ANALYTICS_CORRELATIONS_RUN",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/analytics/correlations/run",
        context={
            "case_id": str(case_id),
            "window_seconds": body.window_seconds,
            "processed_records": run_stats["processed_records"],
            "candidate_count": run_stats["candidate_count"],
            "inserted_count": len(new_findings),
        },
    )
    return CorrelationRunResponse(
        **run_stats,
        inserted_count=len(new_findings),
        existing_count=existing_count,
        limitations=[
            "All results are deterministic investigative leads, not findings of fact.",
            "Missing timestamps and exact duplicate rows are excluded from rule matching.",
            "Runs above the record/comparison/finding limits are rejected, not silently truncated.",
        ],
    )


@router.patch(
    "/findings/{finding_id}",
    response_model=CorrelationFindingResponse,
)
async def review_correlation_finding(
    case_id: uuid.UUID,
    finding_id: uuid.UUID,
    body: FindingReviewRequest,
    current_user: User = Depends(require_min_role("INVESTIGATOR")),
    _case_access: User = Depends(require_case_role("ANALYST")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationFindingResponse:
    result = await db.execute(
        select(CorrelationFinding).where(
            CorrelationFinding.finding_id == finding_id,
            CorrelationFinding.case_id == case_id,
        )
    )
    finding: CorrelationFinding | None = result.scalar_one_or_none()
    if finding is None:
        raise HTTPException(status_code=404, detail="Correlation finding not found.")

    finding.analyst_status = body.analyst_status
    finding.analyst_note = body.analyst_note
    finding.reviewed_by = current_user.user_id
    finding.reviewed_at = datetime.now(timezone.utc)
    await log_event(
        db=db,
        action_type="ANALYTICS_FINDING_REVIEWED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        target_resource=f"/api/v1/cases/{case_id}/analytics/findings/{finding_id}",
        context={
            "case_id": str(case_id),
            "finding_id": str(finding_id),
            "analyst_status": body.analyst_status,
        },
    )
    await db.flush()
    return CorrelationFindingResponse.model_validate(finding)


@router.get("/insights", response_model=InsightsResponse)
async def get_case_insights(
    case_id: uuid.UUID,
    subscriber_id: str | None = Query(default=None, min_length=1, max_length=50),
    gap_hours: float = Query(default=12.0, ge=1.0, le=720.0),
    short_call_sec: int = Query(default=15, ge=1, le=120),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> InsightsResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    datasets = await load_case_datasets(db, case_id)
    result = build_insights(
        datasets,
        subscriber_id=subscriber_id,
        start_utc=start_utc,
        end_utc=end_utc,
        gap_hours=gap_hours,
        short_call_sec=short_call_sec,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_INSIGHTS_VIEW",
        {
            "subscriber_filter": subscriber_id is not None,
            "start_filter_applied": start_utc is not None,
            "end_filter_applied": end_utc is not None,
        },
    )
    return await _finalize_analytics_response(
        InsightsResponse, InsightsResponse(**result), db, current_user, case_id
    )


@router.get("/graph", response_model=LinkGraphResponse)
async def get_case_link_graph(
    case_id: uuid.UUID,
    subscriber_id: str | None = Query(default=None, min_length=1, max_length=50),
    max_nodes: int = Query(default=80, ge=10, le=150),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> LinkGraphResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    datasets = await load_case_datasets(db, case_id)
    sim_rows = await db.execute(
        select(CorrelationFinding.primary_entity).where(
            CorrelationFinding.case_id == case_id,
            CorrelationFinding.rule_code == "SIM_SWAP_CANDIDATE",
        )
    )
    sim_swap_imeis = {row[0] for row in sim_rows.all() if row[0]}
    graph = build_link_graph(
        datasets,
        subscriber_id=subscriber_id,
        start_utc=start_utc,
        end_utc=end_utc,
        sim_swap_imeis=sim_swap_imeis,
        max_nodes=max_nodes,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_LINK_GRAPH_VIEW",
        {
            "node_count": len(graph["nodes"]),
            "edge_count": len(graph["edges"]),
            "start_filter_applied": start_utc is not None,
            "end_filter_applied": end_utc is not None,
        },
    )
    return await _finalize_analytics_response(
        LinkGraphResponse, LinkGraphResponse(**graph), db, current_user, case_id
    )


@router.get("/compare", response_model=CompareSubscribersResponse)
async def compare_case_subscribers(
    case_id: uuid.UUID,
    subscribers: str = Query(..., min_length=1, max_length=300),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> CompareSubscribersResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    parsed = [item.strip() for item in subscribers.split(",") if item.strip()]
    unique_subs = list(dict.fromkeys(parsed))
    if len(unique_subs) < 2 or len(unique_subs) > 5:
        raise HTTPException(
            status_code=422,
            detail="Provide between 2 and 5 distinct subscriber identifiers separated by commas.",
        )
    datasets = await load_case_datasets(db, case_id)
    result = compare_subscribers(
        datasets,
        unique_subs,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_COMPARE_VIEW",
        {"subscriber_count": len(unique_subs)},
    )
    return await _finalize_analytics_response(
        CompareSubscribersResponse,
        CompareSubscribersResponse(**result),
        db,
        current_user,
        case_id,
    )


@router.get("/trajectory", response_model=TrajectoryResponse)
async def get_case_trajectory(
    case_id: uuid.UUID,
    subscriber_id: str | None = Query(default=None, min_length=1, max_length=50),
    limit: int = Query(default=500, ge=1, le=2000),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> TrajectoryResponse:
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    datasets = await load_case_datasets(db, case_id)
    cell_sites = await _load_case_cell_sites(db, case_id)
    result = build_trajectory(
        datasets,
        cell_sites=cell_sites,
        subscriber_id=subscriber_id,
        start_utc=start_utc,
        end_utc=end_utc,
        limit=limit,
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_TRAJECTORY_VIEW",
        {"point_count": len(result["points"]), "site_count": len(result["cell_sites"])},
    )
    return await _finalize_analytics_response(
        TrajectoryResponse, TrajectoryResponse(**result), db, current_user, case_id
    )


@router.get("/imei-tracker", response_model=ImeiTrackerResponse)
async def get_case_imei_tracker(
    case_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> ImeiTrackerResponse:
    datasets = await load_case_datasets(db, case_id)
    evidence_result = await db.execute(
        select(EvidenceFile).where(EvidenceFile.case_id == case_id)
    )
    evidence_files = [
        {
            "file_id": str(item.file_id),
            "original_filename": item.original_filename,
            "dataset_type": item.dataset_type,
        }
        for item in evidence_result.scalars().all()
    ]
    result = build_imei_tracker(datasets, evidence_files)
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_IMEI_TRACKER_VIEW",
        {"association_count": len(result["links"])},
    )
    return await _finalize_analytics_response(
        ImeiTrackerResponse, ImeiTrackerResponse(**result), db, current_user, case_id
    )


@router.get(
    "/tower/common-identifiers",
    response_model=CommonDumpIdentifiersResponse,
)
async def get_common_tower_dump_identifiers(
    case_id: uuid.UUID,
    file_ids: list[uuid.UUID] = Query(..., min_length=2, max_length=20),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> CommonDumpIdentifiersResponse:
    selected_ids = list(dict.fromkeys(file_ids))
    if len(selected_ids) < 2:
        raise HTTPException(
            status_code=422,
            detail="Select at least two distinct tower-dump files.",
        )
    evidence_result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.case_id == case_id,
            EvidenceFile.dataset_type == "TOWER",
            EvidenceFile.file_id.in_(selected_ids),
        )
    )
    evidence_files = list(evidence_result.scalars().all())
    if len(evidence_files) != len(selected_ids):
        raise HTTPException(
            status_code=422,
            detail="Every selected file must be a tower dump in this case.",
        )

    tower = await load_case_dataset(db, case_id, "TOWER")
    result = build_common_dump_identifiers(
        tower,
        [str(file_id) for file_id in selected_ids],
        [
            {
                "file_id": str(item.file_id),
                "original_filename": item.original_filename,
            }
            for item in evidence_files
        ],
    )
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_COMMON_TOWER_IDENTIFIERS_VIEW",
        {
            "selected_file_count": len(selected_ids),
            "identifier_count": len(result["identifiers"]),
        },
    )
    return await _finalize_analytics_response(
        CommonDumpIdentifiersResponse,
        CommonDumpIdentifiersResponse(**result),
        db,
        current_user,
        case_id,
    )


@router.get("/suspect-profile", response_model=SuspectProfileResponse)
async def get_case_suspect_profile(
    case_id: uuid.UUID,
    subscriber_id: str = Query(..., min_length=1, max_length=50),
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    gap_hours: float = Query(default=12.0, ge=1.0, le=168.0),
    current_user: User = Depends(get_current_user),
    _case_access: User = Depends(require_case_access),
    db: AsyncSession = Depends(get_db),
) -> SuspectProfileResponse:
    """Return a 360-degree subscriber dossier with Night-Stay and Daytime base inference."""
    start_utc, end_utc = _validate_time_range(start_utc, end_utc)
    datasets = await load_case_datasets(db, case_id)
    cell_sites = await _load_case_cell_sites(db, case_id)
    result = build_suspect_profile(
        datasets,
        cell_sites=cell_sites,
        subscriber_id=subscriber_id,
        start_utc=start_utc,
        end_utc=end_utc,
        gap_hours=gap_hours,
    )
    clean_sub = result["subscriber_id"]
    findings_result = await db.execute(
        select(CorrelationFinding)
        .where(
            CorrelationFinding.case_id == case_id,
            or_(
                CorrelationFinding.primary_entity == clean_sub,
                CorrelationFinding.secondary_entity.contains(clean_sub),
            ),
        )
        .order_by(
            CorrelationFinding.rule_code,
            CorrelationFinding.primary_entity,
            CorrelationFinding.finding_id,
        )
        .limit(15)
    )
    result["correlation_alerts"] = [
        {
            "finding_id": str(item.finding_id),
            "rule_code": item.rule_code,
            "rule_description": item.rule_description,
            "primary_entity": item.primary_entity,
            "secondary_entity": item.secondary_entity,
            "time_delta_sec": item.time_delta_sec,
            "analyst_status": item.analyst_status,
            "confidence_note": item.confidence_note,
        }
        for item in findings_result.scalars().all()
    ]
    await _audit_analytics_read(
        db,
        current_user,
        case_id,
        "ANALYTICS_SUSPECT_PROFILE_VIEW",
        {
            "cdr_count": result["summary"]["cdr_count"],
            "tower_count": result["summary"]["tower_count"],
            "alert_count": len(result["correlation_alerts"]),
        },
    )
    return await _finalize_analytics_response(
        SuspectProfileResponse,
        SuspectProfileResponse(**result),
        db,
        current_user,
        case_id,
    )
