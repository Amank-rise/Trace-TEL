"""
Polars-based normalisation engine for TRACE-TEL ingestion pipeline.

Responsibilities:
  - Apply column renames from fuzzy mapper output
  - Add source_row_num (1-based) and file_id columns
  - Normalise MSISDNs to E.164 (+91XXXXXXXXXX)
  - Normalise timestamps to UTC (handles multiple IST and epoch formats)
  - Normalise cell IDs (strip, uppercase, underscores)
  - Detect duplicate rows (SHA-256 of all canonical fields)
  - Flag validation errors per row
  - Add raw_row_json (original row before normalisation, as JSON string)
  - Return (normalised_df, quality_summary_dict)

The raw_row_json column is computed BEFORE any renames or normalisation
so the original operator field names and values are preserved exactly.

validation_flags column type: pl.List(pl.Utf8) — a list of flag strings per row.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import polars as pl

from app.ingestion.fuzzy_mapper import ColumnMapping


# ---------------------------------------------------------------------------
# Validation flag constants
# ---------------------------------------------------------------------------
FLAG_MISSING_MANDATORY = "MISSING_MANDATORY_FIELD"
FLAG_INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
FLAG_INVALID_MSISDN = "INVALID_MSISDN"
FLAG_DUPLICATE_ROW = "DUPLICATE_ROW"
FLAG_MALFORMED_CELL_ID = "MALFORMED_CELL_ID"
FLAG_INVALID_DURATION = "INVALID_DURATION"
FLAG_INVALID_NUMERIC = "INVALID_NUMERIC"
FLAG_INVALID_IP_ADDRESS = "INVALID_IP_ADDRESS"

# Mandatory canonical fields per dataset type
_MANDATORY_FIELDS: dict[str, list[str]] = {
    "CDR": ["a_party_norm", "b_party_norm", "start_time_utc"],
    "IPDR": ["subscriber_id_norm", "src_ip", "session_start_utc"],
    "TOWER": ["subscriber_id_norm", "event_time_utc", "cell_id_norm"],
}

# Timestamp fields per dataset type
_TIMESTAMP_FIELDS: dict[str, list[str]] = {
    "CDR": ["start_time_utc"],
    "IPDR": ["session_start_utc", "session_end_utc"],
    "TOWER": ["event_time_utc"],
}

# MSISDN fields per dataset type
_MSISDN_FIELDS: dict[str, list[str]] = {
    "CDR": ["a_party_norm", "b_party_norm"],
    "IPDR": ["subscriber_id_norm"],
    "TOWER": ["subscriber_id_norm"],
}

# Cell ID fields per dataset type
_CELL_ID_FIELDS: dict[str, list[str]] = {
    "CDR": ["first_cell_id_norm", "last_cell_id_norm"],
    "IPDR": ["cell_id_norm"],
    "TOWER": ["cell_id_norm"],
}

_INTEGER_FIELDS: dict[str, dict[str, tuple[int, int | None]]] = {
    "IPDR": {
        "src_port": (0, 65535),
        "dst_port": (0, 65535),
        "bytes_uplink": (0, None),
        "bytes_downlink": (0, None),
    },
}

_DEFAULT_TIMEZONE = "Asia/Kolkata"
_IST_OFFSET = timedelta(hours=5, minutes=30)

# Pattern to detect Indian MSISDN (with various prefixes)
INDIAN_MSISDN_PATTERN = re.compile(r"^(?:\+91|91|0)?([6-9]\d{9})$")

# Known timestamp formats (tried in order)
_TS_FORMATS = [
    "%d/%m/%Y %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S+05:30",
    "%Y-%m-%dT%H:%M:%S+0530",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y %H:%M",
    "%Y-%m-%d %H:%M",
    "%d/%m/%Y",
    "%Y-%m-%d",
]


# ---------------------------------------------------------------------------
# Single-value normalisers (pure Python — called row-by-row or via Polars map)
# ---------------------------------------------------------------------------

def normalise_msisdn(raw: str | None) -> tuple[str, bool]:
    """
    Normalise an MSISDN string to E.164 Indian format (+91XXXXXXXXXX).

    Returns:
        (normalised_e164, is_valid)

    If the number is not a recognisable Indian mobile number, the cleaned
    input is returned as-is with is_valid=False so the original value is
    preserved in the canonical column (the flag is set separately).
    """
    if not raw or not isinstance(raw, str):
        return ("", False)

    cleaned = re.sub(r"[\s\-\(\)\.+]", "", raw.strip())
    # Strip leading + before the country code check
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]

    # Try exact Indian mobile pattern
    m = INDIAN_MSISDN_PATTERN.match(cleaned)
    if m:
        return (f"+91{m.group(1)}", True)

    return (cleaned, False)


def normalise_timestamp(
    raw: str | int | float | None,
    default_timezone: str = _DEFAULT_TIMEZONE,
) -> tuple[Optional[datetime], str, list[str]]:
    """
    Parse a timestamp string/epoch into a UTC-aware datetime.

    Returns:
        (utc_datetime, original_format_detected, validation_flags)

    Handles:
      - Naive timestamps are interpreted in *default_timezone* and converted to UTC
      - ISO 8601 with Z or +05:30 offset
      - Unix epoch seconds (int or float, or numeric string)
      - If all formats fail, returns (None, 'UNKNOWN', [FLAG_INVALID_TIMESTAMP])
    """
    if raw is None:
        return (None, "NONE", [FLAG_INVALID_TIMESTAMP])

    # Unix epoch (numeric type or numeric string)
    if isinstance(raw, (int, float)):
        try:
            dt = datetime.fromtimestamp(float(raw), tz=timezone.utc)
            return (dt, "UNIX_EPOCH", [])
        except (OSError, OverflowError, ValueError):
            return (None, "UNKNOWN", [FLAG_INVALID_TIMESTAMP])

    raw_str = str(raw).strip()

    if not raw_str or raw_str.lower() in ("", "null", "none", "nan", "nat"):
        return (None, "NONE", [FLAG_INVALID_TIMESTAMP])

    try:
        naive_timezone = ZoneInfo(default_timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone in parser template: {default_timezone}") from exc

    # ISO-8601 offsets and fractional seconds vary across operator exports.
    iso_value = raw_str[:-1] + "+00:00" if raw_str.upper().endswith("Z") else raw_str
    try:
        iso_dt = datetime.fromisoformat(iso_value)
        if iso_dt.tzinfo is not None:
            return (iso_dt.astimezone(timezone.utc), "ISO8601_OFFSET", [])
        return (
            iso_dt.replace(tzinfo=naive_timezone).astimezone(timezone.utc),
            f"{default_timezone}_ASSUMED",
            [],
        )
    except ValueError:
        pass

    # Attempt numeric epoch from string
    if re.fullmatch(r"\d{10,13}", raw_str):
        epoch_val = float(raw_str)
        # 13-digit = milliseconds
        if len(raw_str) == 13:
            epoch_val = epoch_val / 1000.0
        try:
            dt = datetime.fromtimestamp(epoch_val, tz=timezone.utc)
            return (dt, "UNIX_EPOCH_STR", [])
        except (OSError, OverflowError, ValueError):
            pass

    # Remove trailing timezone annotations for format-based parsing
    has_z = raw_str.upper().endswith("Z")
    has_ist_offset = raw_str.endswith("+05:30") or raw_str.endswith("+0530")

    # Strip offset for strptime, but remember it
    stripped = raw_str
    if has_z:
        stripped = raw_str[:-1]
    elif raw_str.endswith("+05:30"):
        stripped = raw_str[:-6]
    elif raw_str.endswith("+0530"):
        stripped = raw_str[:-5]

    for fmt in _TS_FORMATS:
        try:
            dt_naive = datetime.strptime(stripped, fmt)
            if has_z or has_ist_offset:
                # Explicit UTC or IST+05:30 → convert to UTC
                dt_aware = dt_naive.replace(tzinfo=timezone.utc)
                if has_ist_offset:
                    dt_aware = (dt_naive - _IST_OFFSET).replace(tzinfo=timezone.utc)
                return (dt_aware, fmt, [])
            else:
                dt_utc = dt_naive.replace(tzinfo=naive_timezone).astimezone(timezone.utc)
                return (dt_utc, fmt + f"_{default_timezone}_ASSUMED", [])
        except ValueError:
            continue

    return (None, "UNKNOWN", [FLAG_INVALID_TIMESTAMP])


def normalise_cell_id(raw: str | None) -> tuple[str, bool]:
    """
    Normalise a cell ID to consistent uppercase with underscores.

    Returns (normalised_cell_id, is_valid).
    A cell ID is considered valid if it is non-empty after stripping.
    """
    if not raw or not isinstance(raw, str):
        return ("", False)
    result = raw.strip().upper().replace(" ", "_")
    return (result, bool(result))


def normalise_duration(raw: str | int | float | None) -> tuple[float | None, bool]:
    """Return duration in seconds; explicit units are honored, bare values mean seconds."""
    if raw is None:
        return None, False
    value = str(raw).strip().lower()
    if not value or value in ("null", "none", "nan", "nat"):
        return None, False

    clock = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}(?:\.\d+)?))?", value)
    if clock:
        parts = [float(part) if part is not None else 0.0 for part in clock.groups()]
        if len(clock.groups()) == 3 and clock.group(3) is not None:
            seconds = parts[0] * 3600 + parts[1] * 60 + parts[2]
        else:
            seconds = parts[0] * 60 + parts[1]
    else:
        match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([a-z]+)?", value)
        if not match:
            return None, False
        try:
            seconds = float(match.group(1))
        except ValueError:
            return None, False
        unit = match.group(2) or "s"
        multipliers = {
            "ms": 0.001, "millisecond": 0.001, "milliseconds": 0.001,
            "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
            "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
            "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0,
        }
        if unit not in multipliers:
            return None, False
        seconds *= multipliers[unit]

    if not math.isfinite(seconds) or seconds < 0:
        return None, False
    return seconds, True


def _has_value(value: object) -> bool:
    return value is not None and str(value).strip().lower() not in {
        "", "null", "none", "nan", "nat",
    }


def _normalise_non_negative_integer(
    raw: str | int | float | None,
    minimum: int,
    maximum: int | None,
) -> tuple[int | None, bool]:
    if raw is None or str(raw).strip().lower() in ("", "null", "none", "nan", "nat"):
        return None, False
    try:
        value_float = float(str(raw).strip())
    except (TypeError, ValueError):
        return None, False
    if not math.isfinite(value_float) or not value_float.is_integer():
        return None, False
    value = int(value_float)
    if value < minimum or (maximum is not None and value > maximum):
        return None, False
    return value, True


def _normalise_ip_address(raw: str | None) -> tuple[str | None, bool]:
    if raw is None or not str(raw).strip():
        return None, False
    try:
        return ipaddress.ip_address(str(raw).strip()).compressed, True
    except ValueError:
        return str(raw).strip(), False


# ---------------------------------------------------------------------------
# DataFrame normalisation entry point
# ---------------------------------------------------------------------------

def normalise_dataframe(
    df: pl.DataFrame,
    column_mappings: list[ColumnMapping],
    dataset_type: str,
    file_id: str,
    timezone_default: str = _DEFAULT_TIMEZONE,
    source_row_offset: int = 0,
    is_duplicate: Callable[[str], bool] | None = None,
) -> tuple[pl.DataFrame, dict]:
    """
    Main normalisation entry point.

    Steps:
      1. Capture raw_row_json (original column names + values, before renames)
      2. Add source_row_num (1-based)
      3. Rename columns per mappings (source → canonical)
      4. Normalise MSISDN, timestamp, cell ID fields
      5. Detect duplicate rows (hash of canonical fields)
      6. Build validation_flags list per row
      7. Add file_id column
      8. Return (normalised_df, quality_summary)

    Parameters
    ----------
    df:               Raw Polars DataFrame as loaded from file (original cols).
    column_mappings:  Output of ``map_columns()``.
    dataset_type:     'CDR', 'IPDR', or 'TOWER'.
    file_id:          UUID string of the EvidenceFile record.
    """
    dataset_type = dataset_type.upper()

    # ------------------------------------------------------------------
    # Step 1 — Capture raw_row_json BEFORE any renames or normalisation
    # ------------------------------------------------------------------
    # Cast all columns to Utf8 for JSON serialisation
    raw_df = df.with_columns([
        pl.col(c).cast(pl.Utf8, strict=False).alias(c)
        for c in df.columns
    ])

    def _row_to_json(row_dict: dict) -> str:
        return json.dumps(row_dict, ensure_ascii=False, default=str)

    raw_row_json_series = pl.Series(
        name="raw_row_json",
        values=[_row_to_json(row) for row in raw_df.to_dicts()],
        dtype=pl.Utf8,
    )

    # Some operator exports split the call start across independent Date and
    # Time columns. Keep both original values in raw_row_json while deriving
    # the canonical timestamp only when no explicit timestamp mapping exists.
    if dataset_type == "CDR" and not any(
        mapping.canonical_field == "start_time_utc" for mapping in column_mappings
    ):
        normalized_headers = {
            re.sub(r"[^a-z0-9]", "", column.lower()): column
            for column in df.columns
        }
        date_column = next(
            (
                normalized_headers[name]
                for name in ("date", "calldate", "recorddate")
                if name in normalized_headers
            ),
            None,
        )
        time_column = next(
            (
                normalized_headers[name]
                for name in ("time", "calltime", "recordtime")
                if name in normalized_headers
            ),
            None,
        )
        if date_column and time_column:
            dates = df[date_column].cast(pl.Utf8, strict=False).to_list()
            times = df[time_column].cast(pl.Utf8, strict=False).to_list()
            timestamps = [
                f"{date.strip()} {time.strip()}"
                if date and time and date.strip() and time.strip()
                else None
                for date, time in zip(dates, times)
            ]
            df = df.with_columns(
                pl.Series(name="start_time_utc", values=timestamps, dtype=pl.Utf8)
            )
            column_mappings = [
                *[
                    mapping
                    for mapping in column_mappings
                    if mapping.source_col not in (date_column, time_column)
                ],
                ColumnMapping(
                    source_col=date_column,
                    canonical_field=None,
                    confidence=1.0,
                    match_method="derived",
                    candidate_fields=["start_time_utc"],
                ),
                ColumnMapping(
                    source_col=time_column,
                    canonical_field=None,
                    confidence=1.0,
                    match_method="derived",
                    candidate_fields=["start_time_utc"],
                ),
                ColumnMapping(
                    source_col="start_time_utc",
                    canonical_field="start_time_utc",
                    confidence=1.0,
                    match_method="normalized_exact",
                ),
            ]

    # ------------------------------------------------------------------
    # Step 2 — Add source_row_num (1-based)
    # ------------------------------------------------------------------
    df = df.with_columns(
        pl.arange(
            source_row_offset + 1,
            source_row_offset + df.height + 1,
            eager=True,
        ).alias("source_row_num")
    )

    # ------------------------------------------------------------------
    # Step 3 — Rename columns per mappings
    # ------------------------------------------------------------------
    rename_map: dict[str, str] = {}
    for m in column_mappings:
        if m.canonical_field is not None and m.source_col in df.columns:
            # Avoid overwriting a column that already has the canonical name
            if m.source_col != m.canonical_field:
                rename_map[m.source_col] = m.canonical_field

    if rename_map:
        df = df.rename(rename_map)

    # ------------------------------------------------------------------
    # Step 4a — Normalise MSISDN fields
    # ------------------------------------------------------------------
    msisdn_fields = _MSISDN_FIELDS.get(dataset_type, [])
    msisdn_invalids: dict[str, list[bool]] = {}

    for field in msisdn_fields:
        if field not in df.columns:
            continue
        col_values: list[str | None] = df[field].cast(pl.Utf8, strict=False).to_list()
        normalised: list[str] = []
        invalids: list[bool] = []
        for val in col_values:
            norm, valid = normalise_msisdn(val)
            normalised.append(norm)
            invalids.append(not valid and _has_value(val))
        df = df.with_columns(pl.Series(name=field, values=normalised, dtype=pl.Utf8))
        msisdn_invalids[field] = invalids

    # ------------------------------------------------------------------
    # Step 4b — Normalise timestamp fields
    # ------------------------------------------------------------------
    ts_fields = _TIMESTAMP_FIELDS.get(dataset_type, [])
    ts_invalids: dict[str, list[bool]] = {}

    for field in ts_fields:
        if field not in df.columns:
            continue
        col_values = df[field].cast(pl.Utf8, strict=False).to_list()
        normalised_ts: list[Optional[datetime]] = []
        invalids_ts: list[bool] = []
        for val in col_values:
            dt, _fmt, flags = normalise_timestamp(val, timezone_default)
            normalised_ts.append(dt)
            invalids_ts.append(_has_value(val) and bool(flags))
        # Store as Utf8 ISO string (Polars Datetime with tz has limited SQLite support)
        df = df.with_columns(
            pl.Series(
                name=field,
                values=[
                    dt.isoformat() if dt is not None else None
                    for dt in normalised_ts
                ],
                dtype=pl.Utf8,
            )
        )
        ts_invalids[field] = invalids_ts

    # ------------------------------------------------------------------
    # Step 4c — Normalise durations, IP addresses, counts and labels
    # ------------------------------------------------------------------
    duration_invalids: dict[str, list[bool]] = {}
    duration_fields = ["duration_sec", "duration_min"]
    for field in duration_fields:
        if field not in df.columns:
            continue
        values = df[field].cast(pl.Utf8, strict=False).to_list()
        normalised_values: list[float | None] = []
        invalid_values: list[bool] = []
        for value in values:
            if field == "duration_min":
                seconds, valid = normalise_duration(
                    f"{value} min" if value is not None and str(value).strip() else value
                )
                normalised = seconds / 60 if seconds is not None else None
            else:
                normalised, valid = normalise_duration(value)
            normalised_values.append(normalised)
            invalid_values.append(not valid and _has_value(value))
        df = df.with_columns(pl.Series(name=field, values=normalised_values, dtype=pl.Float64))
        duration_invalids[field] = invalid_values

    if "duration_min" in df.columns and "duration_sec" not in df.columns:
        seconds_values = [
            value * 60 if value is not None else None
            for value in df["duration_min"].to_list()
        ]
        df = df.with_columns(pl.Series(name="duration_sec", values=seconds_values, dtype=pl.Float64))

    integer_invalids: dict[str, list[bool]] = {}
    for field, (minimum, maximum) in _INTEGER_FIELDS.get(dataset_type, {}).items():
        if field not in df.columns:
            continue
        values = df[field].cast(pl.Utf8, strict=False).to_list()
        normalised_values: list[int | None] = []
        invalid_values = []
        for value in values:
            normalised, valid = _normalise_non_negative_integer(value, minimum, maximum)
            normalised_values.append(normalised)
            invalid_values.append(not valid and _has_value(value))
        df = df.with_columns(pl.Series(name=field, values=normalised_values, dtype=pl.Int64))
        integer_invalids[field] = invalid_values

    ip_invalids: dict[str, list[bool]] = {}
    if dataset_type == "IPDR":
        for field in ("src_ip", "dst_ip"):
            if field not in df.columns:
                continue
            values = df[field].cast(pl.Utf8, strict=False).to_list()
            normalized_ips: list[str | None] = []
            invalid_values = []
            for value in values:
                normalized, valid = _normalise_ip_address(value)
                normalized_ips.append(normalized)
                invalid_values.append(not valid and _has_value(value))
            df = df.with_columns(pl.Series(name=field, values=normalized_ips, dtype=pl.Utf8))
            ip_invalids[field] = invalid_values

    for field in ("call_type", "direction", "event_type", "protocol"):
        if field in df.columns:
            df = df.with_columns(
                pl.col(field)
                .cast(pl.Utf8, strict=False)
                .str.strip_chars()
                .str.to_uppercase()
                .alias(field)
            )

    # ------------------------------------------------------------------
    # Step 4d — Normalise cell ID fields
    # ------------------------------------------------------------------
    cell_fields = _CELL_ID_FIELDS.get(dataset_type, [])
    cell_invalids: dict[str, list[bool]] = {}

    for field in cell_fields:
        if field not in df.columns:
            continue
        col_values = df[field].cast(pl.Utf8, strict=False).to_list()
        normalised_cells: list[str] = []
        invalids_cells: list[bool] = []
        for val in col_values:
            norm_cell, valid = normalise_cell_id(val)
            normalised_cells.append(norm_cell)
            invalids_cells.append(not valid and _has_value(val))
        df = df.with_columns(
            pl.Series(name=field, values=normalised_cells, dtype=pl.Utf8)
        )
        cell_invalids[field] = invalids_cells

    # ------------------------------------------------------------------
    # Step 5 — Detect duplicate rows via hash of canonical columns
    # ------------------------------------------------------------------
    canonical_cols = [
        c for c in df.columns
        if c not in ("source_row_num", "file_id", "raw_row_json", "validation_flags")
    ]

    def _hash_row(row_dict: dict) -> str:
        canonical_str = json.dumps(
            {k: row_dict.get(k) for k in canonical_cols},
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(canonical_str.encode()).hexdigest()

    # Cast all canonical cols to Utf8 for hashing
    hash_df = df.with_columns([
        pl.col(c).cast(pl.Utf8, strict=False).alias(c) for c in canonical_cols
    ])
    row_hashes = [_hash_row(row) for row in hash_df.select(canonical_cols).to_dicts()]

    if is_duplicate is None:
        seen_hashes: set[str] = set()
        duplicate_rows: list[bool] = []
        for row_hash in row_hashes:
            duplicate_rows.append(row_hash in seen_hashes)
            seen_hashes.add(row_hash)
    else:
        duplicate_rows = [is_duplicate(row_hash) for row_hash in row_hashes]

    # ------------------------------------------------------------------
    # Step 6 — Build validation_flags list per row
    # ------------------------------------------------------------------
    total_rows = df.height
    mandatory_fields = _MANDATORY_FIELDS.get(dataset_type, [])

    # Check missing mandatory fields per row
    missing_mandatory: list[bool] = [False] * total_rows
    for field in mandatory_fields:
        if field not in df.columns:
            # Field entirely missing — flag every row
            missing_mandatory = [True] * total_rows
            break
        col_str = df[field].cast(pl.Utf8, strict=False).to_list()
        for i, val in enumerate(col_str):
            if not _has_value(val):
                missing_mandatory[i] = True

    # Build per-row flag lists
    validation_flags: list[list[str]] = []
    for i in range(total_rows):
        flags: list[str] = []
        if missing_mandatory[i]:
            flags.append(FLAG_MISSING_MANDATORY)
        # MSISDN invalids
        for field, inv_list in msisdn_invalids.items():
            if inv_list[i]:
                flags.append(FLAG_INVALID_MSISDN)
                break
        # Timestamp invalids
        for field, inv_list in ts_invalids.items():
            if inv_list[i]:
                flags.append(FLAG_INVALID_TIMESTAMP)
                break
        for field, inv_list in duration_invalids.items():
            if inv_list[i]:
                flags.append(FLAG_INVALID_DURATION)
                break
        for field, inv_list in integer_invalids.items():
            if inv_list[i]:
                flags.append(FLAG_INVALID_NUMERIC)
                break
        for field, inv_list in ip_invalids.items():
            if inv_list[i]:
                flags.append(FLAG_INVALID_IP_ADDRESS)
                break
        # Cell ID invalids
        for field, inv_list in cell_invalids.items():
            if inv_list[i]:
                flags.append(FLAG_MALFORMED_CELL_ID)
                break
        # Duplicates
        if duplicate_rows[i]:
            flags.append(FLAG_DUPLICATE_ROW)
        validation_flags.append(flags)

    # ------------------------------------------------------------------
    # Step 7 — Add all computed columns
    # ------------------------------------------------------------------
    df = df.with_columns([
        raw_row_json_series,
        pl.Series(name="file_id", values=[file_id] * total_rows, dtype=pl.Utf8),
        pl.Series(
            name="validation_flags",
            values=validation_flags,
            dtype=pl.List(pl.Utf8),
        ),
    ])

    # ------------------------------------------------------------------
    # Step 8 — Compute quality summary
    # ------------------------------------------------------------------
    quality_summary = compute_quality_summary(
        validation_flags=validation_flags,
        total_rows=total_rows,
        df=df,
    )
    quality_summary["unmapped_columns"] = [
        mapping.source_col
        for mapping in column_mappings
        if mapping.match_method == "unmatched"
    ]
    quality_summary["ambiguous_columns"] = [
        {
            "source_col": mapping.source_col,
            "candidate_fields": mapping.candidate_fields,
        }
        for mapping in column_mappings
        if mapping.match_method == "ambiguous"
    ]

    return df, quality_summary


# ---------------------------------------------------------------------------
# Quality summary builder
# ---------------------------------------------------------------------------

def compute_quality_summary(
    validation_flags: list[list[str]],
    total_rows: int,
    df: pl.DataFrame,
) -> dict:
    """
    Build the quality summary dict stored in ``EvidenceFile.quality_report_json``.

    Returns:
        {
            total_rows, valid_rows, duplicate_rows, error_rows,
            flag_counts: {flag_name: count},
            sample_errors: [first 10 rows with non-empty flags]
        }
    """
    flag_counts: dict[str, int] = {}
    error_row_indices: list[int] = []
    duplicate_count = 0

    for i, flags in enumerate(validation_flags):
        for flag in flags:
            flag_counts[flag] = flag_counts.get(flag, 0) + 1
            if flag == FLAG_DUPLICATE_ROW:
                duplicate_count += 1
        if flags:
            error_row_indices.append(i)

    valid_rows = sum(1 for f in validation_flags if not f)
    error_rows = len(error_row_indices)

    # Sample first 10 error rows
    sample_errors: list[dict] = []
    for idx in error_row_indices[:10]:
        row_data = df[idx].to_dicts()[0] if df.height > idx else {}
        sample_errors.append({
            "source_row_num": row_data.get("source_row_num", idx + 1),
            "validation_flags": validation_flags[idx],
            "raw_row_json": row_data.get("raw_row_json", "{}"),
        })

    return {
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "duplicate_rows": duplicate_count,
        "error_rows": error_rows,
        "flag_counts": flag_counts,
        "sample_errors": sample_errors,
    }


def _is_plausible_timestamp_sample(raw: str, default_timezone: str) -> bool:
    """Return True when a raw cell looks like a formatted date/time or realistic 2005–2040 epoch."""
    if any(sep in raw for sep in ("-", "/", ":", "T")):
        return normalise_timestamp(raw, default_timezone=default_timezone)[0] is not None
    if re.fullmatch(r"\d{10}|\d{13}", raw):
        dt, _, _ = normalise_timestamp(raw, default_timezone=default_timezone)
        return dt is not None and 2005 <= dt.year <= 2040
    return False


def _sample_telecom_signals(
    sample_rows: list[dict[str, object]],
    default_timezone: str,
) -> dict[str, bool]:
    """Detect whether sample raw rows contain telecom identifiers, IPs, or timestamps."""
    signals = {"msisdn": False, "timestamp": False, "ip": False}
    for row in sample_rows:
        for raw in row.values():
            if not _has_value(raw):
                continue
            value = str(raw).strip()
            if not signals["msisdn"] and normalise_msisdn(value)[1]:
                signals["msisdn"] = True
            if not signals["timestamp"] and _is_plausible_timestamp_sample(value, default_timezone):
                signals["timestamp"] = True
            if not signals["ip"] and _normalise_ip_address(value)[1]:
                signals["ip"] = True
            if all(signals.values()):
                return signals
    return signals


def validate_telecom_content_relevance(
    dataset_type: str,
    column_mappings: list[ColumnMapping],
    quality_summary: dict,
    sample_rows: list[dict[str, object]],
    default_timezone: str = _DEFAULT_TIMEZONE,
) -> None:
    """
    Reject non-telecom spreadsheets before storing them in the evidence vault.

    Files with at least one valid normalized row, at least two mapped mandatory
    dataset headers, or telecom-shaped sample values (preserving manual column
    mapping for genuine operator exports) are accepted.
    """
    if quality_summary.get("valid_rows", 0) > 0:
        return

    dataset_key = dataset_type.upper()
    mandatory_fields = _MANDATORY_FIELDS.get(dataset_key, [])
    mapped_fields = {m.canonical_field for m in column_mappings if m.canonical_field}
    mapped_mandatory_count = sum(1 for field in mandatory_fields if field in mapped_fields)
    if mapped_mandatory_count >= 2:
        return

    signals = _sample_telecom_signals(sample_rows, default_timezone)
    has_telecom_evidence = (
        signals["ip"] and (signals["timestamp"] or signals["msisdn"])
        if dataset_key == "IPDR"
        else signals["msisdn"] and signals["timestamp"]
    )
    if has_telecom_evidence:
        return

    expected_summary = {
        "CDR": "caller/callee MSISDNs (or CDR party headers) and call timestamps",
        "IPDR": "subscriber IP addresses alongside session timestamps or MSISDNs",
        "TOWER": "subscriber MSISDNs and event timestamps",
    }.get(dataset_key, "telecom records")
    raise ValueError(
        f"Uploaded file does not appear to contain valid {dataset_key} telecom evidence "
        f"(0 valid records, missing mandatory {dataset_key} columns, and no recognizable "
        f"{expected_summary} found in sample rows)."
    )
