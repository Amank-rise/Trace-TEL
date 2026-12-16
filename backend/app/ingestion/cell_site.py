"""Strict, provenance-preserving parsing for cell-site reference imports."""
from __future__ import annotations

from datetime import date, datetime
import math
import re
from typing import Any, Callable

import polars as pl

from app.ingestion.fuzzy_mapper import map_columns
from app.ingestion.normaliser import normalise_cell_id


_REQUIRED_FIELDS = {"cell_id_norm", "latitude", "longitude"}
_IMPORTABLE_FIELDS = {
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
}
def normalize_cell_site_rows(
    df: pl.DataFrame,
    row_offset: int = 0,
    is_duplicate: Callable[[str], bool] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Map operator headers and validate every row before any database writes."""
    mappings = map_columns(df.columns, "CELL_SITE")
    source_headers = {_header_token(column) for column in df.columns}
    is_opencellid = {
        "radio", "mcc", "net", "area", "cell", "lat", "lon",
    }.issubset(source_headers)
    ambiguous_required = {
        candidate
        for mapping in mappings
        if mapping.match_method == "ambiguous"
        for candidate in mapping.candidate_fields
        if candidate in _REQUIRED_FIELDS
    }
    if ambiguous_required:
        raise ValueError(
            "Required cell-site fields are ambiguous: "
            + ", ".join(sorted(ambiguous_required))
        )
    rename_map = {
        mapping.source_col: mapping.canonical_field
        for mapping in mappings
        if mapping.canonical_field and mapping.source_col != mapping.canonical_field
    }
    mapped = df.rename(rename_map) if rename_map else df
    if "cell_id_norm" not in mapped.columns and "global_cell_id" in mapped.columns:
        mapped = mapped.with_columns(pl.col("global_cell_id").alias("cell_id_norm"))
    missing = sorted(_REQUIRED_FIELDS - set(mapped.columns))
    if is_opencellid:
        missing = sorted({"latitude", "longitude"} - set(mapped.columns))
    if missing:
        raise ValueError(
            "Required cell-site fields are missing or ambiguous: " + ", ".join(missing)
        )

    unmapped = [
        mapping.source_col
        for mapping in mappings
        if mapping.match_method in ("unmatched", "ambiguous")
    ]
    normalized_rows: list[dict[str, Any]] = []
    seen_cell_ids: set[str] = set()

    for row_index, row in enumerate(mapped.to_dicts(), start=1):
        row_number = row_offset + row_index
        mcc = _bounded_integer(row.get("mcc"), "mcc", row_number, 1, 999)
        mnc = _bounded_integer(row.get("mnc"), "mnc", row_number, 0, 999)
        lac_tac = _bounded_integer(
            row.get("lac_tac"), "lac_tac", row_number, 0, 16_777_215
        )
        cell_number = _bounded_integer(
            row.get("cell_number"), "cell_number", row_number, 0, 68_719_476_735
        )
        technology = _clean_text(row.get("radio_technology"))
        if technology:
            technology = technology.upper()
        if is_opencellid and technology == "CDMA":
            raise ValueError(
                f"Row {row_number}: OpenCelliD CDMA identifiers use SID/NID/BID, "
                "which this schema does not yet model."
            )

        source_cell_id = _identifier_text(row.get("cell_id_norm"))
        if source_cell_id is None and is_opencellid:
            if None in (mcc, mnc, lac_tac, cell_number) or not technology:
                raise ValueError(
                    f"Row {row_number}: OpenCelliD rows need radio, MCC, net, area, and cell."
                )
            source_cell_id = (
                f"OCID_{technology}_{mcc}_{mnc}_{lac_tac}_{cell_number}"
            )
        cell_id, valid_id = normalise_cell_id(source_cell_id)
        if not valid_id:
            raise ValueError(
                f"Row {row_number}: cell identifier is empty and no safe composite key can be built."
            )
        duplicate = (
            is_duplicate(cell_id)
            if is_duplicate is not None
            else cell_id in seen_cell_ids
        )
        if duplicate:
            raise ValueError(f"Row {row_number}: duplicate cell identifier {cell_id!r}.")
        seen_cell_ids.add(cell_id)

        latitude = _finite_number(row.get("latitude"), "latitude", row_number)
        longitude = _finite_number(row.get("longitude"), "longitude", row_number)
        if not -90 <= latitude <= 90:
            raise ValueError(f"Row {row_number}: latitude is outside [-90, 90].")
        if not -180 <= longitude <= 180:
            raise ValueError(f"Row {row_number}: longitude is outside [-180, 180].")

        status_value = _clean_text(row.get("verification_status")) or "UNVERIFIED"
        status_value = status_value.upper()
        if is_opencellid:
            status_value = "ESTIMATED"
        if status_value not in {"VERIFIED", "UNVERIFIED", "ESTIMATED"}:
            raise ValueError(f"Row {row_number}: unsupported verification status.")

        verified_date = _parse_date(row.get("verified_date"), row_number)
        source_provenance = _clean_text(row.get("source_provenance"))
        if is_opencellid:
            source_provenance = "OpenCelliD (CC BY-SA 4.0)"
        if status_value == "VERIFIED" and (verified_date is None or not source_provenance):
            raise ValueError(
                f"Row {row_number}: VERIFIED cells require source provenance and verified date."
            )

        azimuth = _optional_integer(row.get("azimuth_deg"), "azimuth_deg", row_number)
        if azimuth is not None and not 0 <= azimuth <= 359:
            raise ValueError(f"Row {row_number}: azimuth must be between 0 and 359 degrees.")

        beamwidth = _optional_integer(row.get("beamwidth_deg"), "beamwidth_deg", row_number)
        if beamwidth is None:
            beamwidth = 120
        if not 1 <= beamwidth <= 360:
            raise ValueError(f"Row {row_number}: beamwidth must be between 1 and 360 degrees.")

        estimated_range = _optional_integer(
            row.get("estimated_range_m"), "estimated_range_m", row_number
        )
        if is_opencellid and estimated_range is None:
            raise ValueError(f"Row {row_number}: OpenCelliD range is required.")
        if estimated_range is None:
            estimated_range = 1500
        if estimated_range <= 0:
            raise ValueError(f"Row {row_number}: estimated range must be positive.")

        provided_fields = _IMPORTABLE_FIELDS.intersection(mapped.columns)
        if is_opencellid:
            provided_fields.update({"source_provenance", "verification_status"})
        normalized_rows.append({
            "cell_id_norm": cell_id,
            "global_cell_id": _identifier_text(row.get("global_cell_id")),
            "radio_technology": technology,
            "physical_cell_id": _bounded_integer(
                row.get("physical_cell_id"), "physical_cell_id", row_number, 0, 65535
            ),
            "source_sample_count": _bounded_integer(
                row.get("source_sample_count"), "source_sample_count", row_number, 0, 2**63 - 1
            ),
            "source_created_epoch": _bounded_integer(
                row.get("source_created_epoch"), "source_created_epoch", row_number, 0, 2**63 - 1
            ),
            "source_updated_epoch": _bounded_integer(
                row.get("source_updated_epoch"), "source_updated_epoch", row_number, 0, 2**63 - 1
            ),
            "mcc": mcc,
            "mnc": mnc,
            "lac_tac": lac_tac,
            "cell_number": cell_number,
            "latitude": latitude,
            "longitude": longitude,
            "azimuth_deg": azimuth,
            "beamwidth_deg": beamwidth,
            "estimated_range_m": estimated_range,
            "operator": _clean_text(row.get("operator")),
            "site_address": _clean_text(row.get("site_address")),
            "source_provenance": source_provenance,
            "verification_status": status_value,
            "verified_date": verified_date,
            "_provided_fields": sorted(provided_fields),
        })

    return normalized_rows, unmapped


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text.lower() in {"", "none", "null", "nan", "nat"} else text


def _header_token(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _identifier_text(value: Any) -> str | None:
    text = _clean_text(value)
    if text is not None and text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _finite_number(value: Any, field: str, row_number: int) -> float:
    if value is None or isinstance(value, bool):
        raise ValueError(f"Row {row_number}: {field} is required and must be numeric.")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Row {row_number}: {field} must be numeric.") from exc
    if not math.isfinite(result):
        raise ValueError(f"Row {row_number}: {field} must be finite.")
    return result


def _optional_integer(value: Any, field: str, row_number: int) -> int | None:
    if _clean_text(value) is None:
        return None
    number = _finite_number(value, field, row_number)
    if not number.is_integer():
        raise ValueError(f"Row {row_number}: {field} must be a whole number.")
    return int(number)


def _bounded_integer(
    value: Any,
    field: str,
    row_number: int,
    minimum: int,
    maximum: int,
) -> int | None:
    number = _optional_integer(value, field, row_number)
    if number is not None and not minimum <= number <= maximum:
        raise ValueError(
            f"Row {row_number}: {field} must be between {minimum} and {maximum}."
        )
    return number


def _parse_date(value: Any, row_number: int) -> date | None:
    if _clean_text(value) is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"Row {row_number}: verified date must use YYYY-MM-DD.") from exc
