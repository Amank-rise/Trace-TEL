"""Case-scoped analytics over the normalized, source-linked Parquet records."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any
import uuid

import polars as pl
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import EvidenceFile

SUPPORTED_DATASETS = ("CDR", "IPDR", "TOWER")


async def load_case_dataset(
    db: AsyncSession,
    case_id: uuid.UUID,
    dataset_type: str,
) -> pl.DataFrame:
    if dataset_type not in SUPPORTED_DATASETS:
        raise ValueError(f"Unsupported analytics dataset: {dataset_type}")
    result = await db.execute(
        select(EvidenceFile).where(
            EvidenceFile.case_id == case_id,
            EvidenceFile.dataset_type == dataset_type,
        ).order_by(EvidenceFile.file_id)
    )
    evidence_files = result.scalars().all()
    frames: list[pl.DataFrame] = []
    for evidence_file in evidence_files:
        parquet_path = (
            Path(settings.DUCKDB_PATH)
            / f"case_{case_id}"
            / dataset_type.lower()
            / f"{evidence_file.file_id}.parquet"
        )
        if not parquet_path.is_file():
            raise HTTPException(
                status_code=500,
                detail=(
                    "Normalized evidence data is missing for file "
                    f"{evidence_file.file_id}; analytics were not run."
                ),
            )
        try:
            frames.append(pl.read_parquet(parquet_path))
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Normalized evidence data could not be read for file "
                    f"{evidence_file.file_id}."
                ),
            ) from exc
    return (
        pl.concat(frames, how="diagonal_relaxed", rechunk=True)
        if frames
        else pl.DataFrame()
    )


async def load_case_datasets(
    db: AsyncSession,
    case_id: uuid.UUID,
) -> dict[str, pl.DataFrame]:
    datasets = {}
    for dataset_type in SUPPORTED_DATASETS:
        datasets[dataset_type] = await load_case_dataset(
            db, case_id, dataset_type
        )
    return datasets


def _row_flags(row: dict[str, Any]) -> list[str]:
    value = row.get("validation_flags")
    return value if isinstance(value, list) else []


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _source_ref(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "file_id": row.get("file_id"),
        "source_row_num": row.get("source_row_num"),
    }


def build_case_summary(
    evidence_files: list[EvidenceFile],
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "evidence_files": len(evidence_files),
        "datasets": {},
        "quality_totals": {
            "rows": 0,
            "valid_rows": 0,
            "duplicate_rows": 0,
            "error_rows": 0,
        },
        "limitations": [
            "Analytics are deterministic summaries of normalized records, not proof of identity or location.",
            "Tower observations indicate a recorded cell association, not exact device coordinates.",
        ],
    }
    for dataset_type in SUPPORTED_DATASETS:
        files = [item for item in evidence_files if item.dataset_type == dataset_type]
        dataset_summary = {
            "files": len(files),
            "rows": sum(item.total_rows or 0 for item in files),
            "valid_rows": sum(item.valid_rows or 0 for item in files),
            "duplicate_rows": sum(item.duplicate_rows or 0 for item in files),
            "error_rows": sum(item.error_rows or 0 for item in files),
        }
        summary["datasets"][dataset_type] = dataset_summary
        for key in ("rows", "valid_rows", "duplicate_rows", "error_rows"):
            summary["quality_totals"][key] += dataset_summary[key]
    return summary


def build_timeline(
    datasets: dict[str, pl.DataFrame],
    subscriber_id: str,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    limit: int = 200,
) -> tuple[list[dict[str, Any]], int]:
    events: list[dict[str, Any]] = []
    for row in datasets["CDR"].iter_rows(named=True):
        a_party = row.get("a_party_norm")
        b_party = row.get("b_party_norm")
        if subscriber_id not in (a_party, b_party):
            continue
        event_time = _parse_utc(row.get("start_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        other_party = b_party if subscriber_id == a_party else a_party
        cell_ids = [
            value
            for value in (row.get("first_cell_id_norm"), row.get("last_cell_id_norm"))
            if isinstance(value, str) and value
        ]
        events.append(
            {
                "dataset_type": "CDR",
                "timestamp_utc": event_time.isoformat() if event_time else None,
                "subscriber_id": subscriber_id,
                "counterparty": other_party,
                "cell_ids": list(dict.fromkeys(cell_ids)),
                "event_type": row.get("call_type") or "CALL",
                "details": {
                    "direction": row.get("direction"),
                    "duration_sec": row.get("duration_sec"),
                },
                "validation_flags": _row_flags(row),
                "source_ref": _source_ref(row),
            }
        )

    for row in datasets["IPDR"].iter_rows(named=True):
        if row.get("subscriber_id_norm") != subscriber_id:
            continue
        event_time = _parse_utc(row.get("session_start_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        events.append(
            {
                "dataset_type": "IPDR",
                "timestamp_utc": event_time.isoformat() if event_time else None,
                "subscriber_id": subscriber_id,
                "counterparty": row.get("dst_ip"),
                "cell_ids": [row["cell_id_norm"]]
                if row.get("cell_id_norm")
                else [],
                "event_type": row.get("protocol") or "IP_SESSION",
                "details": {
                    "dst_port": row.get("dst_port"),
                    "bytes_uplink": row.get("bytes_uplink"),
                    "bytes_downlink": row.get("bytes_downlink"),
                },
                "validation_flags": _row_flags(row),
                "source_ref": _source_ref(row),
            }
        )

    for row in datasets["TOWER"].iter_rows(named=True):
        if row.get("subscriber_id_norm") != subscriber_id:
            continue
        event_time = _parse_utc(row.get("event_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        events.append(
            {
                "dataset_type": "TOWER",
                "timestamp_utc": event_time.isoformat() if event_time else None,
                "subscriber_id": subscriber_id,
                "counterparty": None,
                "cell_ids": [row["cell_id_norm"]]
                if row.get("cell_id_norm")
                else [],
                "event_type": row.get("event_type") or "TOWER_OBSERVATION",
                "details": {"sector": row.get("sector")},
                "validation_flags": _row_flags(row),
                "source_ref": _source_ref(row),
            }
        )

    events.sort(
        key=lambda item: (
            item["timestamp_utc"] is None,
            item["timestamp_utc"] or "",
            item["dataset_type"],
            str(item["source_ref"]["file_id"]),
            item["source_ref"]["source_row_num"] or 0,
        )
    )
    total = len(events)
    return events[:limit], total


def _in_time_range(
    value: datetime | None,
    start_utc: datetime | None,
    end_utc: datetime | None,
) -> bool:
    if start_utc is not None and (value is None or value < start_utc):
        return False
    if end_utc is not None and (value is None or value > end_utc):
        return False
    return True


def top_contacts(
    cdr: pl.DataFrame,
    subscriber_id: str,
    limit: int = 20,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
) -> dict[str, Any]:
    records: dict[str, list[dict[str, Any]]] = defaultdict(list)
    duplicates_excluded = 0
    for row in cdr.iter_rows(named=True):
        a_party = row.get("a_party_norm")
        b_party = row.get("b_party_norm")
        if subscriber_id == a_party:
            contact = b_party
        elif subscriber_id == b_party:
            contact = a_party
        else:
            continue
        if not _in_time_range(
            _parse_utc(row.get("start_time_utc")), start_utc, end_utc
        ):
            continue
        if "DUPLICATE_ROW" in _row_flags(row):
            duplicates_excluded += 1
            continue
        if not isinstance(contact, str) or not contact:
            continue
        records[contact].append(row)

    contacts = []
    for contact, rows in records.items():
        timestamps = [
            value
            for value in (_parse_utc(row.get("start_time_utc")) for row in rows)
            if value is not None
        ]
        durations = [
            float(value)
            for value in (row.get("duration_sec") for row in rows)
            if isinstance(value, (int, float)) and value >= 0
        ]
        contacts.append(
            {
                "contact": contact,
                "record_count": len(rows),
                "total_duration_sec": sum(durations),
                "first_seen_utc": min(timestamps).isoformat() if timestamps else None,
                "last_seen_utc": max(timestamps).isoformat() if timestamps else None,
                "source_ref_count": len(rows),
                "source_refs": [_source_ref(row) for row in rows[:100]],
            }
        )
    contacts.sort(key=lambda item: (-item["record_count"], item["contact"]))
    return {
        "subscriber_id": subscriber_id,
        "contacts": contacts[:limit],
        "duplicates_excluded": duplicates_excluded,
        "limitations": [
            "Record counts do not establish the identity or relationship of either subscriber.",
        ],
    }


def top_ipdr_destinations(
    ipdr: pl.DataFrame,
    subscriber_id: str,
    limit: int = 20,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
) -> dict[str, Any]:
    sessions: dict[tuple[str, int | None, str | None], list[dict[str, Any]]] = defaultdict(list)
    duplicates_excluded = 0
    invalid_destination_rows = 0
    for row in ipdr.iter_rows(named=True):
        if row.get("subscriber_id_norm") != subscriber_id:
            continue
        if not _in_time_range(
            _parse_utc(row.get("session_start_utc")), start_utc, end_utc
        ):
            continue
        if "DUPLICATE_ROW" in _row_flags(row):
            duplicates_excluded += 1
            continue
        destination = row.get("dst_ip")
        if not isinstance(destination, str) or not destination:
            invalid_destination_rows += 1
            continue
        if "INVALID_IP_ADDRESS" in _row_flags(row):
            invalid_destination_rows += 1
            continue
        port_value = row.get("dst_port")
        port = int(port_value) if isinstance(port_value, int) else None
        protocol = row.get("protocol")
        sessions[(destination, port, protocol)].append(row)

    destinations = []
    for (ip, port, protocol), rows in sessions.items():
        byte_values = [
            int(value)
            for row in rows
            for value in (row.get("bytes_uplink"), row.get("bytes_downlink"))
            if isinstance(value, int) and value >= 0
        ]
        destinations.append(
            {
                "destination_ip": ip,
                "destination_port": port,
                "protocol": protocol,
                "session_count": len(rows),
                "total_bytes": sum(byte_values),
                "source_ref_count": len(rows),
                "source_refs": [_source_ref(row) for row in rows[:100]],
            }
        )
    destinations.sort(
        key=lambda item: (-item["session_count"], item["destination_ip"], item["destination_port"] or -1)
    )
    return {
        "subscriber_id": subscriber_id,
        "destinations": destinations[:limit],
        "duplicates_excluded": duplicates_excluded,
        "invalid_destination_rows": invalid_destination_rows,
        "limitations": [
            "IP endpoints may be shared or translated (including CGNAT); attribution requires independent records.",
        ],
    }


def tower_observations(
    tower: pl.DataFrame,
    subscriber_id: str | None = None,
    cell_id: str | None = None,
    limit: int = 500,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
) -> tuple[list[dict[str, Any]], int]:
    observations = []
    for row in tower.iter_rows(named=True):
        if subscriber_id is not None and row.get("subscriber_id_norm") != subscriber_id:
            continue
        if cell_id is not None and row.get("cell_id_norm") != cell_id:
            continue
        event_time = _parse_utc(row.get("event_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        observations.append(
            {
                "subscriber_id": row.get("subscriber_id_norm"),
                "cell_id": row.get("cell_id_norm"),
                "timestamp_utc": event_time.isoformat() if event_time else None,
                "event_type": row.get("event_type"),
                "sector": row.get("sector"),
                "validation_flags": _row_flags(row),
                "source_ref": _source_ref(row),
                "interpretation": (
                    "Recorded tower/cell association only; this does not establish exact device coordinates."
                ),
            }
        )
    observations.sort(
        key=lambda item: (
            item["timestamp_utc"] or "",
            str(item["source_ref"]["file_id"]),
            item["source_ref"]["source_row_num"] or 0,
        ),
        reverse=True,
    )
    return observations[:limit], len(observations)


def generate_candidate_findings(
    datasets: dict[str, pl.DataFrame],
    window_seconds: int = 300,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    max_records: int = 10_000,
    max_findings: int = 5_000,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Generate bounded, deterministic investigative leads with source references."""
    filtered: dict[str, list[dict[str, Any]]] = {}
    invalid_timestamps = 0
    processed_records = 0
    for dataset_type in SUPPORTED_DATASETS:
        rows = []
        time_field = {
            "CDR": "start_time_utc",
            "IPDR": "session_start_utc",
            "TOWER": "event_time_utc",
        }[dataset_type]
        for row in datasets[dataset_type].iter_rows(named=True):
            event_time = _parse_utc(row.get(time_field))
            if event_time is None:
                invalid_timestamps += 1
                continue
            if not _in_time_range(event_time, start_utc, end_utc):
                continue
            if "DUPLICATE_ROW" in _row_flags(row):
                continue
            row["_event_time"] = event_time
            rows.append(row)
            processed_records += 1
            if processed_records > max_records:
                raise ValueError(
                    "The selected time range contains more than 10,000 valid records. "
                    "Narrow the range before running correlations."
                )
        filtered[dataset_type] = rows

    findings: dict[tuple[str, str, str], dict[str, Any]] = {}
    comparisons = 0

    def count_comparison() -> None:
        nonlocal comparisons
        comparisons += 1
        if comparisons > 1_000_000:
            raise ValueError(
                "Correlation candidates exceed the comparison safety limit. "
                "Narrow the time range before running correlations."
            )

    def add_finding(
        rule_code: str,
        description: str,
        primary_entity: str,
        secondary_entity: str,
        sources: list[dict[str, Any]],
        delta_seconds: int | None,
        confidence_note: str,
    ) -> None:
        key = (rule_code, primary_entity, secondary_entity)
        if key in findings:
            existing_sources = findings[key]["source_refs"]["evidence"]
            known_sources = {
                (source["file_id"], source["source_row_num"])
                for source in existing_sources
            }
            for source in sources:
                source_key = (source["file_id"], source["source_row_num"])
                if source_key not in known_sources and len(existing_sources) < 100:
                    existing_sources.append(source)
                    known_sources.add(source_key)
            return
        if len(findings) >= max_findings:
            raise ValueError(
                "Correlation candidates exceed the 5,000-finding safety limit. "
                "Narrow the time range before running correlations."
            )
        findings[key] = {
            "rule_code": rule_code,
            "rule_description": description,
            "primary_entity": primary_entity,
            "secondary_entity": secondary_entity,
            "time_delta_sec": delta_seconds,
            "rule_params_json": {
                "window_seconds": window_seconds,
                "start_utc": start_utc.isoformat() if start_utc else None,
                "end_utc": end_utc.isoformat() if end_utc else None,
            },
            "source_refs_json": {
                "evidence": sources[:100],
                "source_ref_count": len(sources),
            },
            "confidence_note": confidence_note,
        }

    cdr_rows = filtered["CDR"]
    ipdr_rows = filtered["IPDR"]
    tower_rows = filtered["TOWER"]

    tower_by_subscriber_cell: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    tower_by_cell: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in tower_rows:
        subscriber = row.get("subscriber_id_norm")
        cell = row.get("cell_id_norm")
        if isinstance(subscriber, str) and subscriber and isinstance(cell, str) and cell:
            tower_by_subscriber_cell[(subscriber, cell)].append(row)
            tower_by_cell[cell].append(row)

    cdr_by_subscriber: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in cdr_rows:
        subscriber = row.get("a_party_norm")
        if isinstance(subscriber, str) and subscriber:
            cdr_by_subscriber[subscriber].append(row)
        cells = {
            cell
            for cell in (row.get("first_cell_id_norm"), row.get("last_cell_id_norm"))
            if isinstance(cell, str) and cell
        }
        event_time = row["_event_time"]
        if not isinstance(subscriber, str) or not subscriber:
            continue
        for cell in cells:
            for tower_row in tower_by_subscriber_cell.get((subscriber, cell), []):
                count_comparison()
                delta = abs(int((tower_row["_event_time"] - event_time).total_seconds()))
                if delta <= window_seconds:
                    add_finding(
                        "CDR_TOWER_SYNC",
                        "A CDR A-party and tower observation share a cell identifier within the configured time window.",
                        subscriber,
                        cell,
                        [_source_ref(row), _source_ref(tower_row)],
                        delta,
                        "A record correlation is a lead only; cell records do not establish device location or call-party presence.",
                    )

    ipdr_by_subscriber: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ipdr_rows:
        subscriber = row.get("subscriber_id_norm")
        if isinstance(subscriber, str) and subscriber:
            ipdr_by_subscriber[subscriber].append(row)
    for subscriber, calls in cdr_by_subscriber.items():
        for call in calls:
            for session in ipdr_by_subscriber.get(subscriber, []):
                count_comparison()
                delta = abs(
                    int((session["_event_time"] - call["_event_time"]).total_seconds())
                )
                if delta <= window_seconds:
                    add_finding(
                        "CDR_IPDR_BURST",
                        "A CDR A-party and IPDR subscriber record start within the configured time window.",
                        subscriber,
                        str(session.get("dst_ip") or "UNKNOWN_DESTINATION"),
                        [_source_ref(call), _source_ref(session)],
                        delta,
                        "Temporal proximity does not prove that the same person or device generated both records.",
                    )

    for cell, observations in tower_by_cell.items():
        observations.sort(key=lambda row: row["_event_time"])
        for index, first in enumerate(observations):
            first_subscriber = first.get("subscriber_id_norm")
            if not isinstance(first_subscriber, str) or not first_subscriber:
                continue
            for second in observations[index + 1 :]:
                delta = int((second["_event_time"] - first["_event_time"]).total_seconds())
                if delta > window_seconds:
                    break
                count_comparison()
                second_subscriber = second.get("subscriber_id_norm")
                if (
                    not isinstance(second_subscriber, str)
                    or not second_subscriber
                    or first_subscriber == second_subscriber
                ):
                    continue
                first_id, second_id = sorted((first_subscriber, second_subscriber))
                add_finding(
                    "CO_LOCATION",
                    "Two subscriber identifiers have tower records for the same cell within the configured time window.",
                    first_id,
                    f"{second_id}|{cell}",
                    [_source_ref(first), _source_ref(second)],
                    delta,
                    "Shared cell records are coarse network observations and do not prove physical co-location, identity, or interaction.",
                )

    imei_to_subscribers: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    contact_to_callers: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in cdr_rows:
        caller = row.get("a_party_norm")
        contact = row.get("b_party_norm")
        if isinstance(caller, str) and caller and isinstance(contact, str) and contact:
            contact_to_callers[contact][caller].append(row)
            imei = row.get("imei_norm")
            if isinstance(imei, str) and imei:
                imei_to_subscribers[imei][caller].append(row)

    for imei, subscribers in imei_to_subscribers.items():
        if len(subscribers) < 2:
            continue
        msisdns = sorted(subscribers)
        add_finding(
            "SIM_SWAP_CANDIDATE",
            "The same recorded IMEI is associated with multiple CDR A-party numbers.",
            imei,
            "|".join(msisdns),
            [
                _source_ref(row)
                for subscriber in msisdns
                for row in subscribers[subscriber][:50]
            ][:100],
            None,
            "This pattern may reflect a device/SIM change, shared equipment, or source-field error; it is not proof of a SIM swap.",
        )

    for shared_contact, callers_by_contact in contact_to_callers.items():
        callers = sorted(callers_by_contact)
        for first_caller, second_caller in combinations(callers, 2):
            count_comparison()
            add_finding(
                "COMMON_CONTACT_BRIDGE",
                "Two CDR A-party numbers have records with the same B-party number.",
                first_caller,
                f"{second_caller}|{shared_contact}",
                [
                    _source_ref(row)
                    for row in (
                        callers_by_contact[first_caller][:50]
                        + callers_by_contact[second_caller][:50]
                    )
                ][:100],
                None,
                "A shared recorded contact does not establish a relationship or coordination between subscribers.",
            )

    return list(findings.values()), {
        "processed_records": processed_records,
        "invalid_timestamp_rows_excluded": invalid_timestamps,
        "candidate_count": len(findings),
    }
