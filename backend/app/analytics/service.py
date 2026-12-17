"""Case-scoped analytics over the normalized, source-linked Parquet records."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from itertools import combinations
import math
from typing import Any
import uuid

import polars as pl
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EvidenceFile
from app.ingestion.parquet_writer import (
    get_parquet_paths_for_file,
    read_parquet_file,
)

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
        parquet_paths = get_parquet_paths_for_file(
            str(case_id),
            dataset_type,
            str(evidence_file.file_id),
        )
        if not parquet_paths:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Normalized evidence data is missing for file "
                    f"{evidence_file.file_id}; analytics were not run."
                ),
            )
        try:
            frames.extend(
                read_parquet_file(parquet_path, case_id)
                for parquet_path in parquet_paths
            )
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


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _source_ref(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "file_id": row.get("file_id"),
        "source_row_num": row.get("source_row_num"),
    }


def _identifier_matches(query: str, *values: Any) -> bool:
    """Match E.164, 0-prefixed, raw, partial, IMEI, IP, and cell identifiers."""
    text = str(query).strip().lower()
    if not text:
        return False
    digits = "".join(character for character in text if character.isdigit())
    for value in values:
        candidate = _optional_str(value)
        if not candidate:
            continue
        if text in candidate.lower():
            return True
        candidate_digits = "".join(character for character in candidate if character.isdigit())
        if len(digits) >= 3 and (
            candidate_digits.endswith(digits) or digits in candidate_digits
        ):
            return True
    return False


def build_imei_tracker(
    datasets: dict[str, pl.DataFrame],
    evidence_files: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize source-linked phone/IMEI associations in a single case."""
    file_by_id = {
        str(item["file_id"]): item
        for item in evidence_files
        if item.get("file_id") is not None
    }
    associations: dict[tuple[str, str], dict[str, Any]] = {}

    for dataset_type, subscriber_field, timestamp_field in (
        ("CDR", "a_party_norm", "start_time_utc"),
        ("TOWER", "subscriber_id_norm", "event_time_utc"),
    ):
        for row in datasets[dataset_type].iter_rows(named=True):
            if "DUPLICATE_ROW" in _row_flags(row):
                continue
            subscriber = _optional_str(row.get(subscriber_field))
            imei = _optional_str(row.get("imei_norm"))
            if not subscriber or not imei:
                continue

            association = associations.setdefault(
                (subscriber, imei),
                {
                    "subscriber_id": subscriber,
                    "imei": imei,
                    "first_seen": None,
                    "last_seen": None,
                    "cdr_count": 0,
                    "tower_hit_count": 0,
                    "source_ref_count": 0,
                    "source_refs": [],
                },
            )
            timestamp = _parse_utc(row.get(timestamp_field))
            if timestamp is not None:
                if association["first_seen"] is None or timestamp < association["first_seen"]:
                    association["first_seen"] = timestamp
                if association["last_seen"] is None or timestamp > association["last_seen"]:
                    association["last_seen"] = timestamp
            if dataset_type == "CDR":
                association["cdr_count"] += 1
            else:
                association["tower_hit_count"] += 1

            source = _source_ref(row)
            file_id = str(source.get("file_id") or "")
            file_info = file_by_id.get(file_id, {})
            association["source_ref_count"] += 1
            if len(association["source_refs"]) < 250:
                association["source_refs"].append({
                    **source,
                    "original_filename": file_info.get("original_filename"),
                    "dataset_type": dataset_type,
                    "timestamp_utc": timestamp.isoformat() if timestamp else None,
                })

    subscribers_by_imei: dict[str, set[str]] = defaultdict(set)
    imeis_by_subscriber: dict[str, set[str]] = defaultdict(set)
    for subscriber, imei in associations:
        subscribers_by_imei[imei].add(subscriber)
        imeis_by_subscriber[subscriber].add(imei)

    links = []
    for (subscriber, imei), association in associations.items():
        finding_types = []
        if len(subscribers_by_imei[imei]) > 1:
            finding_types.append("IMEI_SHARED_ACROSS_NUMBERS")
        if len(imeis_by_subscriber[subscriber]) > 1:
            finding_types.append("NUMBER_USES_MULTIPLE_IMEIS")
        if not finding_types:
            continue

        first_seen = association.pop("first_seen")
        last_seen = association.pop("last_seen")
        sources = association.pop("source_refs")
        sources.sort(
            key=lambda item: (
                item["timestamp_utc"] is None,
                item["timestamp_utc"] or "",
                item["file_id"] or "",
                item["source_row_num"] or 0,
            )
        )
        links.append({
            **association,
            "finding_types": finding_types,
            "linked_subscribers": sorted(subscribers_by_imei[imei]),
            "linked_imeis": sorted(imeis_by_subscriber[subscriber]),
            "first_seen_utc": first_seen.isoformat() if first_seen else None,
            "last_seen_utc": last_seen.isoformat() if last_seen else None,
            "source_refs": sources[:250],
        })

    links.sort(
        key=lambda item: (
            item["first_seen_utc"] is None,
            item["first_seen_utc"] or "",
            item["imei"],
            item["subscriber_id"],
        )
    )
    return {
        "links": links,
        "limitations": [
            "A shared IMEI or changing number/device association is an investigative lead, not proof of device or subscriber identity.",
            "CDR device associations use the calling-party number; tower observations use the recorded subscriber identifier.",
            "Source references are limited to the first 250 rows per association.",
        ],
    }


def build_common_dump_identifiers(
    tower: pl.DataFrame,
    selected_file_ids: list[str],
    evidence_files: list[dict[str, Any]],
) -> dict[str, Any]:
    """Find subscriber IDs and IMEIs present in every selected tower dump."""
    selected = list(dict.fromkeys(selected_file_ids))
    file_by_id = {
        str(item["file_id"]): item
        for item in evidence_files
        if item.get("file_id") is not None
    }
    by_identifier: dict[tuple[str, str, str], dict[str, Any]] = {}

    for row in tower.iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        file_id = str(row.get("file_id") or "")
        if file_id not in selected:
            continue
        timestamp = _parse_utc(row.get("event_time_utc"))
        for identifier_type, value in (
            ("MSISDN", _optional_str(row.get("subscriber_id_norm"))),
            ("IMEI", _optional_str(row.get("imei_norm"))),
        ):
            if not value:
                continue
            entry = by_identifier.setdefault(
                (identifier_type, value, file_id),
                {
                    "first_seen": None,
                    "last_seen": None,
                    "source_ref_count": 0,
                    "source_refs": [],
                },
            )
            if timestamp is not None:
                if entry["first_seen"] is None or timestamp < entry["first_seen"]:
                    entry["first_seen"] = timestamp
                if entry["last_seen"] is None or timestamp > entry["last_seen"]:
                    entry["last_seen"] = timestamp
            entry["source_ref_count"] += 1
            if len(entry["source_refs"]) < 100:
                entry["source_refs"].append({
                    "file_id": file_id,
                    "source_row_num": row.get("source_row_num"),
                    "timestamp_utc": timestamp.isoformat() if timestamp else None,
                })

    files_for_identifier: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for (identifier_type, value, file_id), values in by_identifier.items():
        refs = values["source_refs"]
        refs.sort(
            key=lambda item: (
                item["timestamp_utc"] is None,
                item["timestamp_utc"] or "",
                item["source_row_num"] or 0,
            )
        )
        files_for_identifier[(identifier_type, value)][file_id] = {
            "file_id": file_id,
            "original_filename": file_by_id.get(file_id, {}).get("original_filename"),
            "first_seen_utc": values["first_seen"].isoformat() if values["first_seen"] else None,
            "last_seen_utc": values["last_seen"].isoformat() if values["last_seen"] else None,
            "source_ref_count": values["source_ref_count"],
            "source_refs": refs[:100],
        }

    identifiers = []
    for (identifier_type, value), file_details in files_for_identifier.items():
        if not all(file_id in file_details for file_id in selected):
            continue
        ordered_files = [file_details[file_id] for file_id in selected]
        first_times = [
            _parse_utc(detail["first_seen_utc"])
            for detail in ordered_files
            if detail["first_seen_utc"]
        ]
        identifiers.append({
            "identifier_type": identifier_type,
            "identifier": value,
            "dump_count": len(ordered_files),
            "files": ordered_files,
            "first_observation_delta_seconds": (
                int((max(first_times) - min(first_times)).total_seconds())
                if len(first_times) == len(ordered_files) and len(first_times) > 1
                else None
            ),
        })

    identifiers.sort(key=lambda item: (item["identifier_type"], item["identifier"]))
    return {
        "selected_files": [
            {
                "file_id": file_id,
                "original_filename": file_by_id.get(file_id, {}).get("original_filename"),
            }
            for file_id in selected
        ],
        "identifiers": identifiers,
        "limitations": [
            "Only non-duplicate normalized records are compared; timestamps and source rows reflect the uploaded dumps.",
            "A shared identifier across dumps does not establish a person's identity or physical movement.",
        ],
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


def top_case_entities(
    datasets: dict[str, pl.DataFrame],
    limit: int = 5,
) -> dict[str, list[str]]:
    """Return the most frequently observed valid subscriber and cell IDs."""
    subscribers: Counter[str] = Counter()
    cells: Counter[str] = Counter()

    for dataset_type, subscriber_fields, cell_fields in (
        ("CDR", ("a_party_norm", "b_party_norm"), ("first_cell_id_norm", "last_cell_id_norm")),
        ("IPDR", ("subscriber_id_norm",), ("cell_id_norm",)),
        ("TOWER", ("subscriber_id_norm",), ("cell_id_norm",)),
    ):
        frame = datasets.get(dataset_type)
        if frame is None or frame.is_empty():
            continue
        for row in frame.iter_rows(named=True):
            flags = _row_flags(row)
            if "DUPLICATE_ROW" in flags:
                continue
            if "INVALID_MSISDN" not in flags:
                for field in subscriber_fields:
                    value = _optional_str(row.get(field))
                    if value:
                        subscribers[value] += 1
            if "MALFORMED_CELL_ID" not in flags:
                for field in cell_fields:
                    value = _optional_str(row.get(field))
                    if value:
                        cells[value] += 1

    def ranked(counts: Counter[str]) -> list[str]:
        return [
            identifier
            for identifier, _count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0])
            )[:limit]
        ]

    return {"subscribers": ranked(subscribers), "cells": ranked(cells)}


def suggest_case_entities(
    datasets: dict[str, pl.DataFrame],
    query: str,
    limit: int = 12,
) -> list[dict[str, str]]:
    """Return case-scoped entity suggestions for phone, IMEI, IP, and cell inputs."""
    query_text = query.strip()
    if not query_text:
        return []

    digit_query = "".join(character for character in query_text if character.isdigit())
    text_query = query_text.lower()
    suggestions: dict[tuple[str, str], int] = {}

    for dataset_type, frame in datasets.items():
        if frame is None or frame.is_empty():
            continue
        for row in frame.iter_rows(named=True):
            if "DUPLICATE_ROW" in _row_flags(row):
                continue

            if dataset_type == "CDR":
                candidate_fields = (
                    ("SUBSCRIBER", "a_party_norm"),
                    ("SUBSCRIBER", "b_party_norm"),
                    ("IMEI", "imei_norm"),
                    ("IMSI", "imsi_norm"),
                    ("CELL", "first_cell_id_norm"),
                    ("CELL", "last_cell_id_norm"),
                )
            elif dataset_type == "IPDR":
                candidate_fields = (
                    ("SUBSCRIBER", "subscriber_id_norm"),
                    ("IMEI", "imei_norm"),
                    ("IMSI", "imsi_norm"),
                    ("IP", "src_ip"),
                    ("IP", "dst_ip"),
                    ("CELL", "cell_id_norm"),
                )
            else:
                candidate_fields = (
                    ("SUBSCRIBER", "subscriber_id_norm"),
                    ("IMEI", "imei_norm"),
                    ("IMSI", "imsi_norm"),
                    ("CELL", "cell_id_norm"),
                )

            for kind, field in candidate_fields:
                value = _optional_str(row.get(field))
                if not value:
                    continue
                lower_value = value.lower()
                matched = text_query in lower_value
                if kind == "SUBSCRIBER":
                    value_digits = "".join(character for character in value if character.isdigit())
                    if digit_query and len(digit_query) >= 3:
                        matched = value_digits.endswith(digit_query) or digit_query in value_digits
                elif kind in {"IMEI", "IMSI", "CELL"}:
                    value_digits = "".join(character for character in value if character.isdigit())
                    if digit_query and len(digit_query) >= 3:
                        matched = matched or (
                            value_digits.endswith(digit_query)
                            or digit_query in value_digits
                        )
                if matched:
                    suggestions[(kind, value)] = suggestions.get((kind, value), 0) + 1

    ranked = sorted(
        suggestions.items(),
        key=lambda item: (-item[1], item[0][0], item[0][1]),
    )
    return [
        {"kind": kind, "value": value}
        for (kind, value), _count in ranked[:limit]
    ]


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
        if not _identifier_matches(subscriber_id, a_party, b_party, row.get("imei_norm"), row.get("imsi_norm")):
            continue
        event_time = _parse_utc(row.get("start_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        other_party = b_party if subscriber_id in (a_party, b_party) and subscriber_id == a_party else a_party
        if subscriber_id not in (a_party, b_party):
            other_party = b_party or a_party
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
        if not _identifier_matches(
            subscriber_id,
            row.get("subscriber_id_norm"),
            row.get("imei_norm"),
            row.get("imsi_norm"),
            row.get("src_ip"),
            row.get("dst_ip"),
            row.get("cell_id_norm"),
        ):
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
        if not _identifier_matches(
            subscriber_id,
            row.get("subscriber_id_norm"),
            row.get("imei_norm"),
            row.get("imsi_norm"),
            row.get("cell_id_norm"),
        ):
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
                "subscriber_id": _optional_str(row.get("subscriber_id_norm")),
                "cell_id": _optional_str(row.get("cell_id_norm")),
                "timestamp_utc": event_time.isoformat() if event_time else None,
                "event_type": _optional_str(row.get("event_type")),
                "sector": _optional_str(row.get("sector")),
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


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in kilometers between two WGS84 coordinates."""
    r_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * r_km * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _site_coordinate_map(cell_sites: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """Index cell sites that have usable latitude and longitude coordinates."""
    if not cell_sites:
        return {}
    return {
        site["cell_id_norm"]: site
        for site in cell_sites
        if site.get("cell_id_norm")
        and site.get("latitude") is not None
        and site.get("longitude") is not None
    }


def generate_candidate_findings(
    datasets: dict[str, pl.DataFrame],
    window_seconds: int = 300,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    max_records: int = 10_000,
    max_findings: int = 5_000,
    cell_sites: list[dict[str, Any]] | None = None,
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
            existing_refs = findings[key]["source_refs_json"]
            existing_sources = existing_refs["evidence"]
            known_sources = {
                (source["file_id"], source["source_row_num"])
                for source in existing_sources
            }
            for source in sources:
                source_key = (source["file_id"], source["source_row_num"])
                if source_key not in known_sources and len(existing_sources) < 100:
                    existing_sources.append(source)
                    known_sources.add(source_key)
            existing_refs["source_ref_count"] = len(existing_sources)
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

    site_map = _site_coordinate_map(cell_sites)
    if site_map:
        subscriber_hits: dict[str, list[tuple[datetime, str, float, float, dict[str, Any]]]] = defaultdict(list)
        for row in tower_rows:
            sub = _optional_str(row.get("subscriber_id_norm"))
            cell = _optional_str(row.get("cell_id_norm"))
            site = site_map.get(cell) if cell else None
            if sub and site is not None:
                subscriber_hits[sub].append(
                    (
                        row["_event_time"],
                        cell,
                        float(site["latitude"]),
                        float(site["longitude"]),
                        _source_ref(row),
                    )
                )
        for row in cdr_rows:
            sub = _optional_str(row.get("a_party_norm"))
            cell = _optional_str(row.get("first_cell_id_norm"))
            site = site_map.get(cell) if cell else None
            if sub and site is not None:
                subscriber_hits[sub].append(
                    (
                        row["_event_time"],
                        cell,
                        float(site["latitude"]),
                        float(site["longitude"]),
                        _source_ref(row),
                    )
                )

        min_displacement_km = 30.0
        max_plausible_kmh = 250.0
        for sub, hits in subscriber_hits.items():
            if len(hits) < 2:
                continue
            hits.sort(key=lambda item: item[0])
            for prev_hit, curr_hit in zip(hits, hits[1:]):
                prev_time, prev_cell, prev_lat, prev_lon, prev_ref = prev_hit
                curr_time, curr_cell, curr_lat, curr_lon, curr_ref = curr_hit
                if prev_cell == curr_cell:
                    continue
                count_comparison()
                distance_km = _haversine_km(prev_lat, prev_lon, curr_lat, curr_lon)
                if distance_km < min_displacement_km:
                    continue
                delta_sec = max(0, int((curr_time - prev_time).total_seconds()))
                effective_sec = max(delta_sec, 1)
                speed_kmh = distance_km / (effective_sec / 3600.0)
                if speed_kmh <= max_plausible_kmh:
                    continue
                duration_label = f"{delta_sec // 60}m {delta_sec % 60}s" if delta_sec >= 60 else f"{delta_sec}s"
                add_finding(
                    "IMPOSSIBLE_TRAVEL",
                    (
                        f"Tower displacement of {distance_km:.1f} km in {duration_label} "
                        f"(~{speed_kmh:.0f} km/h) exceeds plausible ground travel speed."
                    ),
                    sub,
                    f"{prev_cell}->{curr_cell}|{speed_kmh:.0f}kmh/{distance_km:.1f}km",
                    [prev_ref, curr_ref],
                    delta_sec,
                    (
                        f"Straight-line tower distance ({distance_km:.1f} km in {duration_label}, "
                        f"~{speed_kmh:.0f} km/h) suggests possible cloned SIM, shared hardware, "
                        "air travel, or source timestamp/timezone discrepancy."
                    ),
                )

    return list(findings.values()), {
        "processed_records": processed_records,
        "invalid_timestamp_rows_excluded": invalid_timestamps,
        "candidate_count": len(findings),
    }


_IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _row_matches_subscriber(
    dataset_type: str, row: dict[str, Any], subscriber_id: str | None
) -> bool:
    if not subscriber_id:
        return True
    if dataset_type == "CDR":
        return subscriber_id in (row.get("a_party_norm"), row.get("b_party_norm"))
    return row.get("subscriber_id_norm") == subscriber_id


def build_insights(
    datasets: dict[str, pl.DataFrame],
    subscriber_id: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    gap_hours: float = 12.0,
    short_call_sec: int = 15,
) -> dict[str, Any]:
    """Compute hourly/night activity, call/IPDR breakdowns, silent gaps, and short-call bursts."""
    hourly = [
        {
            "hour_ist": hour,
            "label": f"{hour:02d}:00",
            "cdr_count": 0,
            "ipdr_count": 0,
            "tower_count": 0,
            "is_night": hour >= 22 or hour < 6,
        }
        for hour in range(24)
    ]
    call_types: Counter[str] = Counter()
    duration_buckets: Counter[str] = Counter(
        {"<15s": 0, "15-60s": 0, "1-5m": 0, ">5m": 0}
    )
    ipdr_protocols: dict[str, dict[str, Any]] = {}
    activity_points: dict[str, list[tuple[datetime, str, dict[str, Any]]]] = defaultdict(list)
    short_calls_by_sub: dict[str, list[tuple[datetime, dict[str, Any]]]] = defaultdict(list)

    night_cdr = 0
    total_cdr = 0

    for row in datasets["CDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("CDR", row, subscriber_id):
            continue
        event_time = _parse_utc(row.get("start_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        total_cdr += 1
        ctype = _optional_str(row.get("call_type")) or _optional_str(row.get("direction")) or "CALL"
        call_types[ctype] += 1

        dur = row.get("duration_sec")
        if isinstance(dur, (int, float)) and dur >= 0:
            if dur < short_call_sec:
                duration_buckets["<15s"] += 1
            elif dur < 60:
                duration_buckets["15-60s"] += 1
            elif dur <= 300:
                duration_buckets["1-5m"] += 1
            else:
                duration_buckets[">5m"] += 1

        if event_time is not None:
            ist_hour = event_time.astimezone(_IST_TZ).hour
            hourly[ist_hour]["cdr_count"] += 1
            if ist_hour >= 22 or ist_hour < 6:
                night_cdr += 1

            ref = _source_ref(row)
            a_party = _optional_str(row.get("a_party_norm"))
            b_party = _optional_str(row.get("b_party_norm"))
            if subscriber_id:
                activity_points[subscriber_id].append((event_time, "CDR", ref))
            else:
                if a_party:
                    activity_points[a_party].append((event_time, "CDR", ref))
                if b_party:
                    activity_points[b_party].append((event_time, "CDR", ref))

            if isinstance(dur, (int, float)) and 0 <= dur < short_call_sec:
                target_sub = subscriber_id or a_party
                if target_sub:
                    short_calls_by_sub[target_sub].append((event_time, ref))

    for row in datasets["IPDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("IPDR", row, subscriber_id):
            continue
        event_time = _parse_utc(row.get("session_start_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        proto = _optional_str(row.get("protocol")) or "UNKNOWN"
        entry = ipdr_protocols.setdefault(
            proto,
            {"protocol": proto, "session_count": 0, "bytes_uplink": 0, "bytes_downlink": 0},
        )
        entry["session_count"] += 1
        up_b = row.get("bytes_uplink")
        dn_b = row.get("bytes_downlink")
        if isinstance(up_b, (int, float)) and up_b >= 0:
            entry["bytes_uplink"] += int(up_b)
        if isinstance(dn_b, (int, float)) and dn_b >= 0:
            entry["bytes_downlink"] += int(dn_b)

        if event_time is not None:
            ist_hour = event_time.astimezone(_IST_TZ).hour
            hourly[ist_hour]["ipdr_count"] += 1
            sub = _optional_str(row.get("subscriber_id_norm"))
            if sub:
                activity_points[sub].append((event_time, "IPDR", _source_ref(row)))

    for row in datasets["TOWER"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("TOWER", row, subscriber_id):
            continue
        event_time = _parse_utc(row.get("event_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        if event_time is not None:
            ist_hour = event_time.astimezone(_IST_TZ).hour
            hourly[ist_hour]["tower_count"] += 1
            sub = _optional_str(row.get("subscriber_id_norm"))
            if sub:
                activity_points[sub].append((event_time, "TOWER", _source_ref(row)))

    # Silent-period / blackout gaps (>= gap_hours)
    silent_periods: list[dict[str, Any]] = []
    min_gap_seconds = max(1.0, gap_hours) * 3600.0
    candidate_subs = (
        [subscriber_id]
        if subscriber_id and subscriber_id in activity_points
        else [
            sub
            for sub, _pts in sorted(
                activity_points.items(), key=lambda kv: -len(kv[1])
            )[:10]
        ]
    )
    for sub in candidate_subs:
        pts = sorted(activity_points[sub], key=lambda item: item[0])
        for prev_pt, next_pt in zip(pts, pts[1:]):
            gap_sec = (next_pt[0] - prev_pt[0]).total_seconds()
            if gap_sec >= min_gap_seconds:
                silent_periods.append(
                    {
                        "subscriber_id": sub,
                        "start_utc": prev_pt[0].isoformat(),
                        "end_utc": next_pt[0].isoformat(),
                        "duration_hours": round(gap_sec / 3600.0, 2),
                        "before_dataset": prev_pt[1],
                        "after_dataset": next_pt[1],
                        "before_ref": prev_pt[2],
                        "after_ref": next_pt[2],
                    }
                )
    silent_periods.sort(key=lambda item: -item["duration_hours"])

    # Repeated short-duration call bursts (>= 3 calls < short_call_sec within 30 min)
    short_duration_bursts: list[dict[str, Any]] = []
    for sub, items in short_calls_by_sub.items():
        items.sort(key=lambda item: item[0])
        idx = 0
        while idx < len(items):
            window_end = items[idx][0] + timedelta(minutes=30)
            cluster = [items[idx]]
            j = idx + 1
            while j < len(items) and items[j][0] <= window_end:
                cluster.append(items[j])
                j += 1
            if len(cluster) >= 3:
                short_duration_bursts.append(
                    {
                        "subscriber_id": sub,
                        "call_count": len(cluster),
                        "window_start_utc": cluster[0][0].isoformat(),
                        "window_end_utc": cluster[-1][0].isoformat(),
                        "source_refs": [ref for _, ref in cluster[:25]],
                    }
                )
                idx = j
            else:
                idx += 1
    short_duration_bursts.sort(key=lambda item: -item["call_count"])

    return {
        "subscriber_id": subscriber_id,
        "hourly_activity": hourly,
        "night_activity": {
            "night_cdr_count": night_cdr,
            "total_cdr_count": total_cdr,
            "night_share_pct": round((night_cdr / total_cdr) * 100.0, 1) if total_cdr else 0.0,
            "window_label": "22:00–06:00 IST",
        },
        "call_types": [
            {"call_type": key, "count": value}
            for key, value in call_types.most_common()
        ],
        "duration_buckets": [
            {"bucket": key, "count": duration_buckets[key]}
            for key in ("<15s", "15-60s", "1-5m", ">5m")
        ],
        "ipdr_protocols": sorted(
            ipdr_protocols.values(), key=lambda item: -item["session_count"]
        ),
        "silent_periods": silent_periods[:25],
        "short_duration_bursts": short_duration_bursts[:25],
        "limitations": [
            "Hourly activity uses Asia/Kolkata (IST, UTC+05:30) for local day/night context.",
            "A silent period indicates absence of imported records only; it may reflect device power-off, network gap, or a different SIM.",
        ],
    }


def build_link_graph(
    datasets: dict[str, pl.DataFrame],
    subscriber_id: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    sim_swap_imeis: set[str] | None = None,
    max_nodes: int = 80,
) -> dict[str, Any]:
    """Build a bounded multi-entity communication, device, tower, and IP link graph."""
    edge_agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    node_meta: dict[str, dict[str, Any]] = {}
    node_scores: Counter[str] = Counter()
    alert_imeis = sim_swap_imeis or set()

    def register_node(node_id: str, label: str, kind: str, alert: bool = False) -> None:
        if node_id not in node_meta:
            node_meta[node_id] = {
                "id": node_id,
                "label": label,
                "kind": kind,
                "alert": alert,
                "degree": 0,
            }
        elif alert:
            node_meta[node_id]["alert"] = True

    def register_edge(
        source: str,
        target: str,
        kind: str,
        ref: dict[str, Any],
        duration: float = 0.0,
        alert: bool = False,
    ) -> None:
        key = (source, target, kind)
        entry = edge_agg.get(key)
        if entry is None:
            entry = {
                "id": f"{kind}:{source}->{target}",
                "source": source,
                "target": target,
                "kind": kind,
                "weight": 0,
                "total_duration_sec": 0.0,
                "alert": alert,
                "source_refs": [],
            }
            edge_agg[key] = entry
        entry["weight"] += 1
        entry["total_duration_sec"] += max(0.0, duration)
        if alert:
            entry["alert"] = True
        if len(entry["source_refs"]) < 25:
            entry["source_refs"].append(ref)
        node_scores[source] += 1
        node_scores[target] += 1

    # Detect multi-subscriber IMEIs automatically from filtered CDRs
    imei_subs: dict[str, set[str]] = defaultdict(set)
    cdr_filtered: list[dict[str, Any]] = []
    for row in datasets["CDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("CDR", row, subscriber_id):
            continue
        if not _in_time_range(_parse_utc(row.get("start_time_utc")), start_utc, end_utc):
            continue
        cdr_filtered.append(row)
        a_party = _optional_str(row.get("a_party_norm"))
        imei = _optional_str(row.get("imei_norm"))
        if a_party and imei:
            imei_subs[imei].add(a_party)

    for imei, subs in imei_subs.items():
        if len(subs) >= 2:
            alert_imeis.add(imei)

    for row in cdr_filtered:
        a_party = _optional_str(row.get("a_party_norm"))
        b_party = _optional_str(row.get("b_party_norm"))
        imei = _optional_str(row.get("imei_norm"))
        cell = _optional_str(row.get("first_cell_id_norm"))
        dur = row.get("duration_sec")
        dur_val = float(dur) if isinstance(dur, (int, float)) and dur >= 0 else 0.0
        ref = _source_ref(row)

        if a_party and b_party:
            src_id = f"SUB:{a_party}"
            dst_id = f"SUB:{b_party}"
            register_node(src_id, a_party, "SUBSCRIBER", alert=(a_party == subscriber_id))
            register_node(dst_id, b_party, "SUBSCRIBER", alert=(b_party == subscriber_id))
            register_edge(src_id, dst_id, "CALL", ref, duration=dur_val)
        if a_party and imei:
            src_id = f"SUB:{a_party}"
            imei_id = f"IMEI:{imei}"
            is_alert = imei in alert_imeis
            register_node(src_id, a_party, "SUBSCRIBER")
            register_node(imei_id, f"IMEI {imei[-6:]}", "IMEI", alert=is_alert)
            register_edge(src_id, imei_id, "USES_IMEI", ref, alert=is_alert)
        if a_party and cell:
            src_id = f"SUB:{a_party}"
            cell_id = f"CELL:{cell}"
            register_node(src_id, a_party, "SUBSCRIBER")
            register_node(cell_id, cell, "CELL")
            register_edge(src_id, cell_id, "OBSERVED_AT_CELL", ref)

    for row in datasets["TOWER"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("TOWER", row, subscriber_id):
            continue
        if not _in_time_range(_parse_utc(row.get("event_time_utc")), start_utc, end_utc):
            continue
        sub = _optional_str(row.get("subscriber_id_norm"))
        cell = _optional_str(row.get("cell_id_norm"))
        if sub and cell:
            sub_id = f"SUB:{sub}"
            cell_id = f"CELL:{cell}"
            register_node(sub_id, sub, "SUBSCRIBER", alert=(sub == subscriber_id))
            register_node(cell_id, cell, "CELL")
            register_edge(sub_id, cell_id, "OBSERVED_AT_CELL", _source_ref(row))

    for row in datasets["IPDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("IPDR", row, subscriber_id):
            continue
        if not _in_time_range(_parse_utc(row.get("session_start_utc")), start_utc, end_utc):
            continue
        sub = _optional_str(row.get("subscriber_id_norm"))
        dst_ip = _optional_str(row.get("dst_ip"))
        if sub and dst_ip and "INVALID_IP_ADDRESS" not in _row_flags(row):
            sub_id = f"SUB:{sub}"
            ip_id = f"IP:{dst_ip}"
            register_node(sub_id, sub, "SUBSCRIBER", alert=(sub == subscriber_id))
            register_node(ip_id, dst_ip, "IP")
            register_edge(sub_id, ip_id, "IP_SESSION", _source_ref(row))

    # Bound graph size by keeping highest-degree / alert / focal nodes
    pinned = set()
    if subscriber_id and f"SUB:{subscriber_id}" in node_meta:
        pinned.add(f"SUB:{subscriber_id}")
    for nid, meta in node_meta.items():
        if meta["alert"]:
            pinned.add(nid)

    ranked_nodes = [
        nid
        for nid, _score in sorted(
            node_scores.items(),
            key=lambda kv: (-(1 if kv[0] in pinned else 0), -kv[1], kv[0]),
        )
    ]
    kept_ids = set(ranked_nodes[:max_nodes])

    kept_edges = []
    degree_counter: Counter[str] = Counter()
    for edge in edge_agg.values():
        if edge["source"] in kept_ids and edge["target"] in kept_ids:
            label = (
                f"{edge['weight']} calls"
                if edge["kind"] == "CALL"
                else f"{edge['weight']}x"
            )
            kept_edges.append({**edge, "label": label})
            degree_counter[edge["source"]] += 1
            degree_counter[edge["target"]] += 1

    kept_nodes = []
    for nid in ranked_nodes[:max_nodes]:
        if degree_counter[nid] > 0:
            meta = dict(node_meta[nid])
            meta["degree"] = degree_counter[nid]
            kept_nodes.append(meta)

    return {
        "subscriber_id": subscriber_id,
        "total_nodes": len(node_meta),
        "truncated": len(node_meta) > max_nodes,
        "nodes": kept_nodes,
        "edges": kept_edges,
        "limitations": [
            "Graph edges reflect imported record associations only and do not establish personal identity or intent.",
            f"Showing up to {max_nodes} highest-activity entities when the case graph is larger.",
        ],
    }


def compare_subscribers(
    datasets: dict[str, pl.DataFrame],
    subscribers: list[str],
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
) -> dict[str, Any]:
    """Compare 2-5 subscribers for shared contacts, shared cell towers, and shared IMEIs."""
    clean_subs = list(dict.fromkeys(sub.strip() for sub in subscribers if sub.strip()))
    target_set = set(clean_subs)

    per_sub: dict[str, dict[str, Any]] = {
        sub: {
            "subscriber_id": sub,
            "cdr_count": 0,
            "ipdr_count": 0,
            "tower_count": 0,
            "contacts": set(),
            "cells": set(),
            "imeis": set(),
        }
        for sub in clean_subs
    }
    contact_refs: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    cell_events: dict[str, dict[str, list[tuple[datetime | None, dict[str, Any]]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    imei_refs: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for row in datasets["CDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        event_time = _parse_utc(row.get("start_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        a_party = _optional_str(row.get("a_party_norm"))
        b_party = _optional_str(row.get("b_party_norm"))
        imei = _optional_str(row.get("imei_norm"))
        ref = _source_ref(row)

        for sub in (a_party, b_party):
            if sub not in target_set:
                continue
            per_sub[sub]["cdr_count"] += 1
            other = b_party if sub == a_party else a_party
            if other and other != sub:
                per_sub[sub]["contacts"].add(other)
                contact_refs[other][sub].append(ref)
            if sub == a_party and imei:
                per_sub[sub]["imeis"].add(imei)
                imei_refs[imei][sub].append(ref)
            for cell_col in ("first_cell_id_norm", "last_cell_id_norm"):
                cell = _optional_str(row.get(cell_col))
                if cell and sub == a_party:
                    per_sub[sub]["cells"].add(cell)
                    cell_events[cell][sub].append((event_time, ref))

    for row in datasets["IPDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        sub = _optional_str(row.get("subscriber_id_norm"))
        if sub not in target_set:
            continue
        if not _in_time_range(_parse_utc(row.get("session_start_utc")), start_utc, end_utc):
            continue
        per_sub[sub]["ipdr_count"] += 1
        imei = _optional_str(row.get("imei_norm"))
        if imei:
            per_sub[sub]["imeis"].add(imei)
            imei_refs[imei][sub].append(_source_ref(row))

    for row in datasets["TOWER"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        sub = _optional_str(row.get("subscriber_id_norm"))
        if sub not in target_set:
            continue
        event_time = _parse_utc(row.get("event_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        per_sub[sub]["tower_count"] += 1
        cell = _optional_str(row.get("cell_id_norm"))
        if cell:
            per_sub[sub]["cells"].add(cell)
            cell_events[cell][sub].append((event_time, _source_ref(row)))

    shared_contacts = []
    for contact, by_sub in contact_refs.items():
        if len(by_sub) >= 2:
            shared_contacts.append(
                {
                    "contact": contact,
                    "subscriber_counts": {sub: len(refs) for sub, refs in sorted(by_sub.items())},
                    "source_refs": [
                        ref for refs in by_sub.values() for ref in refs[:25]
                    ][:100],
                }
            )
    shared_contacts.sort(key=lambda item: (-len(item["subscriber_counts"]), item["contact"]))

    shared_cells = []
    for cell, by_sub in cell_events.items():
        if len(by_sub) >= 2:
            min_delta: int | None = None
            sub_keys = sorted(by_sub)
            for s1, s2 in combinations(sub_keys, 2):
                for t1, _ in by_sub[s1]:
                    if t1 is None:
                        continue
                    for t2, _ in by_sub[s2]:
                        if t2 is None:
                            continue
                        delta = abs(int((t1 - t2).total_seconds()))
                        if min_delta is None or delta < min_delta:
                            min_delta = delta
            shared_cells.append(
                {
                    "cell_id": cell,
                    "subscriber_counts": {sub: len(evts) for sub, evts in sorted(by_sub.items())},
                    "min_time_delta_sec": min_delta,
                    "source_refs": [
                        ref for evts in by_sub.values() for _, ref in evts[:25]
                    ][:100],
                }
            )
    shared_cells.sort(
        key=lambda item: (
            item["min_time_delta_sec"] is None,
            item["min_time_delta_sec"] if item["min_time_delta_sec"] is not None else 0,
            item["cell_id"],
        )
    )

    shared_imeis = []
    for imei, by_sub in imei_refs.items():
        if len(by_sub) >= 2:
            shared_imeis.append(
                {
                    "imei": imei,
                    "subscriber_counts": {sub: len(refs) for sub, refs in sorted(by_sub.items())},
                    "source_refs": [
                        ref for refs in by_sub.values() for ref in refs[:25]
                    ][:100],
                }
            )

    summary_rows = [
        {
            "subscriber_id": sub,
            "cdr_count": data["cdr_count"],
            "ipdr_count": data["ipdr_count"],
            "tower_count": data["tower_count"],
            "unique_contacts": len(data["contacts"]),
            "unique_cells": len(data["cells"]),
            "imeis": sorted(data["imeis"]),
        }
        for sub, data in per_sub.items()
    ]

    return {
        "subscribers": clean_subs,
        "per_subscriber": summary_rows,
        "shared_contacts": shared_contacts[:100],
        "shared_cells": shared_cells[:100],
        "shared_imeis": shared_imeis[:50],
        "limitations": [
            "Shared contacts or shared tower sightings are investigative leads only and do not establish coordination or physical co-presence.",
        ],
    }


def build_trajectory(
    datasets: dict[str, pl.DataFrame],
    cell_sites: list[dict[str, Any]],
    subscriber_id: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Combine tower/CDR cell events with case-linked cell-site reference coordinates."""
    site_map = {
        site["cell_id_norm"]: site
        for site in cell_sites
        if site.get("cell_id_norm")
        and site.get("latitude") is not None
        and site.get("longitude") is not None
    }
    points: list[dict[str, Any]] = []
    unmapped: set[str] = set()

    def add_point(
        dataset_type: str,
        sub: str | None,
        cell: str | None,
        event_time: datetime | None,
        event_type: str | None,
        ref: dict[str, Any],
    ) -> None:
        if not cell:
            return
        site = site_map.get(cell)
        if site is None:
            unmapped.add(cell)
            return
        points.append(
            {
                "dataset_type": dataset_type,
                "subscriber_id": sub,
                "cell_id": cell,
                "timestamp_utc": event_time.isoformat() if event_time else None,
                "event_type": event_type or dataset_type,
                "latitude": site["latitude"],
                "longitude": site["longitude"],
                "azimuth_deg": site.get("azimuth_deg"),
                "beamwidth_deg": site.get("beamwidth_deg", 120),
                "estimated_range_m": site.get("estimated_range_m", 1500),
                "operator": site.get("operator"),
                "site_address": site.get("site_address"),
                "verification_status": site.get("verification_status", "UNVERIFIED"),
                "source_ref": ref,
            }
        )

    for row in datasets["TOWER"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        if not _row_matches_subscriber("TOWER", row, subscriber_id):
            continue
        event_time = _parse_utc(row.get("event_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        add_point(
            "TOWER",
            _optional_str(row.get("subscriber_id_norm")),
            _optional_str(row.get("cell_id_norm")),
            event_time,
            _optional_str(row.get("event_type")),
            _source_ref(row),
        )

    for row in datasets["CDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        a_party = _optional_str(row.get("a_party_norm"))
        if subscriber_id and a_party != subscriber_id:
            continue
        event_time = _parse_utc(row.get("start_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        add_point(
            "CDR",
            a_party,
            _optional_str(row.get("first_cell_id_norm")),
            event_time,
            _optional_str(row.get("call_type")) or "CDR_CELL",
            _source_ref(row),
        )

    points.sort(
        key=lambda item: (
            item["timestamp_utc"] is None,
            item["timestamp_utc"] or "",
            str(item["source_ref"]["file_id"]),
            item["source_ref"]["source_row_num"] or 0,
        )
    )
    total_matching = len(points)
    return {
        "subscriber_id": subscriber_id,
        "cell_sites": list(site_map.values()),
        "total_matching": total_matching,
        "points": points[:limit],
        "unmapped_cell_ids": sorted(unmapped)[:100],
        "limitations": [
            "Cell-site coordinates represent tower/sector coverage estimates, NOT precise device GPS locations.",
            "Signal handovers, terrain, and network load can cause a device to connect to non-closest towers.",
        ],
    }


def _summarize_routine_base(
    cell_counts: Counter[str],
    cell_refs: dict[str, list[dict[str, Any]]],
    site_map: dict[str, dict[str, Any]],
    window_label: str,
) -> dict[str, Any]:
    """Summarize the dominant tower and top alternatives inside a routine IST time window."""
    total_hits = sum(cell_counts.values())
    ranked = sorted(cell_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    candidates = []
    for cell_id, hit_count in ranked[:3]:
        site = site_map.get(cell_id, {})
        candidates.append(
            {
                "cell_id": cell_id,
                "hit_count": hit_count,
                "share_pct": round((hit_count / total_hits) * 100.0, 1) if total_hits else 0.0,
                "operator": site.get("operator"),
                "site_address": site.get("site_address"),
                "latitude": site.get("latitude"),
                "longitude": site.get("longitude"),
                "verification_status": site.get("verification_status"),
                "source_refs": cell_refs.get(cell_id, [])[:10],
            }
        )
    return {
        "window_label": window_label,
        "total_hits": total_hits,
        "primary_tower": candidates[0] if candidates else None,
        "top_towers": candidates,
    }


def build_suspect_profile(
    datasets: dict[str, pl.DataFrame],
    cell_sites: list[dict[str, Any]],
    subscriber_id: str,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    gap_hours: float = 12.0,
) -> dict[str, Any]:
    """Build a 360-degree investigative summary with Night-Stay and Daytime base inference."""
    clean_sub = subscriber_id.strip()
    site_map = _site_coordinate_map(cell_sites)

    cdr_count = 0
    ipdr_count = 0
    tower_count = 0
    night_cdr_count = 0
    seen_times: list[datetime] = []
    imeis: set[str] = set()
    imei_peers: dict[str, set[str]] = defaultdict(set)
    imei_refs: dict[str, list[dict[str, Any]]] = defaultdict(list)

    night_cells: Counter[str] = Counter()
    night_cell_refs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    day_cells: Counter[str] = Counter()
    day_cell_refs: dict[str, list[dict[str, Any]]] = defaultdict(list)

    contact_stats: dict[str, dict[str, Any]] = {}
    ipdr_stats: dict[tuple[str, int | None, str], dict[str, Any]] = {}
    unique_cells: set[str] = set()

    def record_cell_hit(cell_id: str | None, event_time: datetime | None, ref: dict[str, Any]) -> None:
        if not cell_id:
            return
        unique_cells.add(cell_id)
        if event_time is None:
            return
        ist_hour = event_time.astimezone(_IST_TZ).hour
        if ist_hour >= 22 or ist_hour < 6:
            night_cells[cell_id] += 1
            if len(night_cell_refs[cell_id]) < 20:
                night_cell_refs[cell_id].append(ref)
        elif 9 <= ist_hour < 18:
            day_cells[cell_id] += 1
            if len(day_cell_refs[cell_id]) < 20:
                day_cell_refs[cell_id].append(ref)

    for row in datasets["CDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        event_time = _parse_utc(row.get("start_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        a_party = _optional_str(row.get("a_party_norm"))
        b_party = _optional_str(row.get("b_party_norm"))
        imei = _optional_str(row.get("imei_norm"))
        if imei and a_party:
            imei_peers[imei].add(a_party)
        if clean_sub not in (a_party, b_party):
            continue
        cdr_count += 1
        ref = _source_ref(row)
        if event_time is not None:
            seen_times.append(event_time)
            ist_hour = event_time.astimezone(_IST_TZ).hour
            if ist_hour >= 22 or ist_hour < 6:
                night_cdr_count += 1
        if a_party == clean_sub:
            if imei:
                imeis.add(imei)
                if len(imei_refs[imei]) < 10:
                    imei_refs[imei].append(ref)
            record_cell_hit(_optional_str(row.get("first_cell_id_norm")), event_time, ref)
        other = b_party if a_party == clean_sub else a_party
        if other:
            entry = contact_stats.setdefault(
                other,
                {"contact": other, "call_count": 0, "total_duration_sec": 0, "source_refs": []},
            )
            entry["call_count"] += 1
            dur = row.get("duration_sec")
            if isinstance(dur, (int, float)) and dur >= 0:
                entry["total_duration_sec"] += int(dur)
            if len(entry["source_refs"]) < 10:
                entry["source_refs"].append(ref)

    for row in datasets["IPDR"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        event_time = _parse_utc(row.get("session_start_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        sub = _optional_str(row.get("subscriber_id_norm"))
        imei = _optional_str(row.get("imei_norm"))
        if imei and sub:
            imei_peers[imei].add(sub)
        if sub != clean_sub:
            continue
        ipdr_count += 1
        ref = _source_ref(row)
        if event_time is not None:
            seen_times.append(event_time)
        if imei:
            imeis.add(imei)
            if len(imei_refs[imei]) < 10:
                imei_refs[imei].append(ref)
        record_cell_hit(_optional_str(row.get("cell_id_norm")), event_time, ref)
        dst_ip = _optional_str(row.get("dst_ip")) or "UNKNOWN"
        dst_port = row.get("dst_port") if isinstance(row.get("dst_port"), int) else None
        proto = _optional_str(row.get("protocol")) or "UNKNOWN"
        ip_entry = ipdr_stats.setdefault(
            (dst_ip, dst_port, proto),
            {
                "dst_ip": dst_ip,
                "dst_port": dst_port,
                "protocol": proto,
                "session_count": 0,
                "bytes_uplink": 0,
                "bytes_downlink": 0,
                "source_refs": [],
            },
        )
        ip_entry["session_count"] += 1
        if isinstance(row.get("bytes_uplink"), (int, float)) and row["bytes_uplink"] >= 0:
            ip_entry["bytes_uplink"] += int(row["bytes_uplink"])
        if isinstance(row.get("bytes_downlink"), (int, float)) and row["bytes_downlink"] >= 0:
            ip_entry["bytes_downlink"] += int(row["bytes_downlink"])
        if len(ip_entry["source_refs"]) < 10:
            ip_entry["source_refs"].append(ref)

    for row in datasets["TOWER"].iter_rows(named=True):
        if "DUPLICATE_ROW" in _row_flags(row):
            continue
        event_time = _parse_utc(row.get("event_time_utc"))
        if not _in_time_range(event_time, start_utc, end_utc):
            continue
        sub = _optional_str(row.get("subscriber_id_norm"))
        imei = _optional_str(row.get("imei_norm"))
        if imei and sub:
            imei_peers[imei].add(sub)
        if sub != clean_sub:
            continue
        tower_count += 1
        ref = _source_ref(row)
        if event_time is not None:
            seen_times.append(event_time)
        if imei:
            imeis.add(imei)
            if len(imei_refs[imei]) < 10:
                imei_refs[imei].append(ref)
        record_cell_hit(_optional_str(row.get("cell_id_norm")), event_time, ref)

    insights = build_insights(
        datasets,
        subscriber_id=clean_sub,
        start_utc=start_utc,
        end_utc=end_utc,
        gap_hours=gap_hours,
    )
    top_contact_list = sorted(
        contact_stats.values(),
        key=lambda item: (-item["call_count"], -item["total_duration_sec"], item["contact"]),
    )[:5]
    top_ipdr_list = sorted(
        ipdr_stats.values(),
        key=lambda item: (-item["session_count"], -(item["bytes_uplink"] + item["bytes_downlink"]), item["dst_ip"]),
    )[:5]
    hardware_list = [
        {
            "imei": imei,
            "shared_with_subscribers": sorted(peer for peer in imei_peers.get(imei, set()) if peer != clean_sub),
            "source_refs": imei_refs.get(imei, []),
        }
        for imei in sorted(imeis)
    ]

    return {
        "subscriber_id": clean_sub,
        "summary": {
            "cdr_count": cdr_count,
            "ipdr_count": ipdr_count,
            "tower_count": tower_count,
            "unique_contacts": len(contact_stats),
            "unique_cells": len(unique_cells),
            "imei_count": len(hardware_list),
            "night_cdr_share_pct": round((night_cdr_count / cdr_count) * 100.0, 1) if cdr_count else 0.0,
            "first_seen_utc": min(seen_times).isoformat() if seen_times else None,
            "last_seen_utc": max(seen_times).isoformat() if seen_times else None,
        },
        "night_base": _summarize_routine_base(night_cells, night_cell_refs, site_map, "22:00–06:00 IST"),
        "day_base": _summarize_routine_base(day_cells, day_cell_refs, site_map, "09:00–18:00 IST"),
        "imeis": hardware_list,
        "top_contacts": top_contact_list,
        "top_ipdr_destinations": top_ipdr_list,
        "silent_periods": insights["silent_periods"][:5],
        "short_duration_bursts": insights["short_duration_bursts"][:5],
        "correlation_alerts": [],
        "limitations": [
            "Night-stay and daytime routine towers reflect statistical tower-hit frequency in IST windows, NOT confirmed home or office addresses.",
            "All correlations and device associations are investigative leads requiring corroboration against source records.",
        ],
    }
