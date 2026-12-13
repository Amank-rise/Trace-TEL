"""
Fuzzy column-alias mapper using token normalisation + Levenshtein distance.

Maps arbitrary source column names (as they arrive from operator files) to
canonical schema field names defined in the alias dictionaries below.

Algorithm (in priority order):
  1. Exact match after normalisation (spaces/underscores/hyphens removed,
     lowercased) → confidence 1.0, method 'normalized_exact'
  2. Levenshtein similarity ≥ threshold against each alias → confidence =
     similarity score, method 'fuzzy'
  3. No match → canonical_field=None, confidence=0.0, method='unmatched'
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

import Levenshtein  # python-Levenshtein package


# ---------------------------------------------------------------------------
# ColumnMapping dataclass
# ---------------------------------------------------------------------------

@dataclass
class ColumnMapping:
    """Result of mapping one source column to a canonical field."""

    source_col: str         # original column name as it appears in the file
    canonical_field: Optional[str]  # target canonical field; None if unmatched
    confidence: float       # 0.0 – 1.0
    match_method: str       # 'normalized_exact' | 'fuzzy' | 'unmatched' | 'manual'
    candidate_fields: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Canonical alias dictionaries
# ---------------------------------------------------------------------------

CDR_ALIASES: dict[str, list[str]] = {
    "a_party_norm": [
        "calling_number", "calling_no", "msisdn_a", "a_number", "a_party",
        "anumber", "caller", "from_number", "jio_msisdn_a", "callingnumber",
        "called_from", "originating_number", "msisdna", "orig_number",
        "source_number", "sourcenumber", "a_msisdn", "originating_msisdn",
        "calling_msisdn", "calling_party", "calling_party_number",
        "calling_party_msisdn", "a_party_msisdn", "a_party_number",
        "calling_subscriber", "calling_subscriber_number",
    ],
    "b_party_norm": [
        "called_number", "called_no", "msisdn_b", "b_number", "b_party",
        "bnumber", "callee", "to_number", "jio_msisdn_b", "callednumber",
        "called_to", "terminating_number", "msisdnb", "dest_number",
        "destination_number", "destinationnumber", "b_msisdn",
        "terminating_msisdn", "called_msisdn", "called_party",
        "called_party_number", "called_party_msisdn", "b_party_msisdn",
        "b_party_number", "called_subscriber", "called_subscriber_number",
    ],
    "call_type": [
        "call_type", "calltype", "event_type", "eventtype", "record_type",
        "recordtype", "type", "call_category", "callcategory",
    ],
    "direction": [
        "direction", "call_direction", "calldirection", "in_out", "inout",
    ],
    "start_time_utc": [
        "start_time", "start_datetime", "call_start_time", "starttime",
        "start_date_time", "call_start", "timestamp", "call_timestamp",
        "session_start", "begin_time", "begintime", "start_date",
        "callstarttime", "calldatetime", "call_date_time",
        "call_initiation_time", "call_initiated_at",
    ],
    "duration_sec": [
        "duration", "call_duration", "callduration", "duration_secs",
        "duration_seconds", "call_duration_sec", "duration_in_sec",
        "seconds", "call_time", "calltime", "talktimeseconds",
        "duration_sec", "duration_in_seconds", "call_duration_seconds",
        "dur_s", "dur(s)",
    ],
    "duration_min": [
        "duration_min", "duration_mins", "duration_minutes",
        "call_duration_minutes", "talk_time_minutes",
    ],
    "imei_norm": [
        "imei", "device_imei", "deviceimei", "handset_imei", "handsetimei",
        "imei_number", "imeinumber", "equipment_id", "equipmentid",
        "imei_15", "msisdn_imei",
    ],
    "imsi_norm": [
        "imsi", "subscriber_imsi", "subscribedimsi", "imsi_number",
        "imsinumber", "sim_imsi", "simid",
    ],
    "first_cell_id_norm": [
        "first_cell_id", "firstcellid", "first_cgi", "firstcgi",
        "cell_id", "cellid", "cgi", "ecgi", "first_cell", "serving_cell",
        "servingcell", "orig_cell", "origcell", "tower_cgi_a",
        "first_cell_cgi", "lac_ci", "cgi_a", "cgiaparty", "lacici",
        "originating_cell_id", "originating_cell", "serving_cell_id",
        "cell_id_start",
    ],
    "last_cell_id_norm": [
        "last_cell_id", "lastcellid", "last_cgi", "lastcgi",
        "last_cell", "term_cell", "termcell", "tower_cgi_b",
        "last_cell_cgi", "cgi_b", "cgibparty", "lastcellcgi",
        "terminating_cell_id", "cell_id_end",
    ],
}

IPDR_ALIASES: dict[str, list[str]] = {
    "subscriber_id_norm": [
        "subscriber_id", "subscriberid", "msisdn", "subscriber_msisdn",
        "sub_id", "jio_subscriber_id", "subscriber", "user_id", "account_id",
        "accountid", "mobile_number", "mobilenumber",
        "subscriber_msisdn",
    ],
    "imsi_norm": [
        "imsi", "subscriber_imsi", "imsi_number",
    ],
    "imei_norm": [
        "imei", "device_imei", "handset_imei", "imei_number",
    ],
    "src_ip": [
        "src_ip", "srcip", "source_ip", "sourceip", "public_ip", "publicip",
        "nat_ip", "natip", "client_ip", "clientip", "ip_address", "ipaddress",
        "src_public_ip", "source_address", "ip_src",
    ],
    "src_port": [
        "src_port", "srcport", "source_port", "sourceport", "nat_port",
        "natport", "client_port", "clientport", "port_num",
        "nat_source_port", "natsourceport",
    ],
    "dst_ip": [
        "dst_ip", "dstip", "dest_ip", "destip", "destination_ip",
        "destinationip", "remote_ip", "remoteip", "server_ip", "serverip",
        "dest_ip_addr", "destination_address", "ip_dst",
    ],
    "dst_port": [
        "dst_port", "dstport", "dest_port", "destport", "destination_port",
        "destinationport", "remote_port", "remoteport", "server_port",
        "serverport",
    ],
    "protocol": [
        "protocol", "proto", "l4_proto", "transport_protocol",
        "transportprotocol", "ip_protocol", "ipprotocol",
    ],
    "session_start_utc": [
        "session_start", "sessionstart", "session_begin", "sessionbegin",
        "start_time", "begin_time", "begintime", "session_ts_start",
        "connect_time", "connecttime", "start_datetime", "session_start_time",
    ],
    "session_end_utc": [
        "session_end", "sessionend", "end_time", "endtime",
        "session_ts_end", "disconnect_time", "disconnecttime",
        "end_datetime", "session_end_time",
    ],
    "bytes_uplink": [
        "bytes_uplink", "bytesuplink", "up_bytes", "upbytes", "bytes_ul",
        "bytesul", "tx_bytes", "txbytes", "upload_bytes", "uploadbytes",
        "bytes_sent", "bytessent",
        "uplink_bytes", "uplinkbytes",
    ],
    "bytes_downlink": [
        "bytes_downlink", "bytesdownlink", "down_bytes", "downbytes",
        "bytes_dl", "bytesdl", "rx_bytes", "rxbytes", "download_bytes",
        "downloadbytes", "bytes_received", "bytesreceived",
        "downlink_bytes", "downlinkbytes",
    ],
    "cell_id_norm": [
        "cell_id", "cellid", "cgi", "ecgi", "tower_cgi", "towercgi",
        "cell_cgi", "cellcgi", "serving_cell", "serving_cell_id",
    ],
}

TOWER_ALIASES: dict[str, list[str]] = {
    "subscriber_id_norm": [
        "msisdn", "subscriber", "phone_number", "phonenumber",
        "subscriber_id", "subscriberid", "jio_msisdn", "mobile_number",
        "mobilenumber", "subscriber_no", "subscriberno",
    ],
    "imei_norm": [
        "imei", "device_imei", "deviceimei", "handset_imei", "handsetimei",
    ],
    "imsi_norm": [
        "imsi", "subscriber_imsi",
    ],
    "event_time_utc": [
        "event_time", "eventtime", "record_time", "recordtime",
        "timestamp", "ts", "event_datetime", "eventdatetime",
        "activity_time", "activitytime", "record_datetime", "recorddatetime",
        "observed_at", "observation_time",
    ],
    "cell_id_norm": [
        "cell_id", "cellid", "cgi", "ecgi", "cell_cgi", "cellcgi",
        "tower_cgi", "towercgi", "lac_ci", "lacci",
        "cell_identifier", "cellidentifier", "sector_cgi", "sectorcgi",
    ],
    "sector": [
        "sector", "azimuth_sector", "azimuths_ector", "sector_id",
        "sectorid", "cell_sector", "cellsector",
    ],
    "event_type": [
        "event_type", "eventtype", "record_type", "recordtype",
        "evt_type", "evttype", "activity_type", "activitytype",
        "call_type", "calltype",
    ],
}

CELL_SITE_ALIASES: dict[str, list[str]] = {
    "cell_id_norm": [
        "cell_id_norm", "cell_id", "cellid", "nci", "tower_id",
        "towerid", "site_cell_id", "sector_id",
    ],
    "global_cell_id": [
        "global_cell_id", "cgi", "ecgi", "cgegi", "cell_cgi", "cgi_id",
        "global_cgi", "cell_global_identifier",
    ],
    "mcc": ["mcc", "mobile_country_code", "country_code"],
    "mnc": ["mnc", "mobile_network_code", "network_code", "net"],
    "lac_tac": [
        "lac_tac", "lac", "tac", "area", "location_area_code", "tracking_area_code",
        "location_area_identity", "tracking_area_identity",
    ],
    "cell_number": [
        "cell_number", "cell_identity", "cell_identity_number", "ci",
        "eci", "cell_id_number", "cell",
    ],
    "latitude": ["latitude", "lat", "site_latitude", "gps_latitude"],
    "longitude": ["longitude", "lon", "lng", "long", "site_longitude", "gps_longitude"],
    "azimuth_deg": ["azimuth_deg", "azimuth", "bearing", "antenna_azimuth"],
    "beamwidth_deg": ["beamwidth_deg", "beamwidth", "beam_width", "sector_beamwidth"],
    "operator": ["operator", "operator_name", "network_operator", "telco"],
    "site_address": ["site_address", "address", "location", "site_location"],
    "source_provenance": [
        "source_provenance", "source", "data_source", "source_name", "provenance",
    ],
    "verification_status": [
        "verification_status", "status", "verification", "confidence_status",
    ],
    "verified_date": ["verified_date", "verification_date", "date_verified"],
    "radio_technology": [
        "radio_technology", "technology", "rat", "network_type", "generation",
        "radio",
    ],
    "physical_cell_id": ["physical_cell_id", "unit", "pci", "psc"],
    "source_sample_count": ["source_sample_count", "samples", "sample_count"],
    "source_created_epoch": ["source_created_epoch", "created"],
    "source_updated_epoch": ["source_updated_epoch", "updated"],
    "estimated_range_m": [
        "estimated_range_m", "range_m", "radius_m", "coverage_radius_m", "range",
    ],
}

# Map dataset_type string to alias dict
_ALIAS_MAP: dict[str, dict[str, list[str]]] = {
    "CDR": CDR_ALIASES,
    "IPDR": IPDR_ALIASES,
    "TOWER": TOWER_ALIASES,
    "CELL_SITE": CELL_SITE_ALIASES,
}


def canonical_fields(dataset_type: str) -> frozenset[str]:
    """Return the allowed canonical names for one supported dataset type."""
    alias_dict = _ALIAS_MAP.get(dataset_type.upper())
    if alias_dict is None:
        raise ValueError(f"Unsupported dataset type for column mapping: {dataset_type}")
    return frozenset(alias_dict)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def map_columns(
    source_columns: list[str],
    dataset_type: str,
    threshold: float = 0.85,
) -> list[ColumnMapping]:
    """
    Map each source column name to the best canonical field.

    Parameters
    ----------
    source_columns:  Column names exactly as read from the file header row.
    dataset_type:    'CDR', 'IPDR', 'TOWER', or 'CELL_SITE'.
    threshold:       Minimum Levenshtein similarity to accept a fuzzy match.

    Returns a ``ColumnMapping`` for every source column (including unmatched
    ones so callers can display the full table to analysts).
    """
    alias_dict = _ALIAS_MAP.get(dataset_type.upper())
    if alias_dict is None:
        raise ValueError(f"Unsupported dataset type for column mapping: {dataset_type}")

    # Keep every owner of an alias; silently choosing one can mis-map evidence.
    normalized_alias_to_canonical: dict[str, set[str]] = {}
    for canonical, aliases in alias_dict.items():
        for alias in aliases:
            norm = _normalize(alias)
            normalized_alias_to_canonical.setdefault(norm, set()).add(canonical)
        # Also index the canonical name itself
        normalized_alias_to_canonical.setdefault(_normalize(canonical), set()).add(canonical)

    results: list[ColumnMapping] = []
    normalized_columns = {_normalize(column): column for column in source_columns}
    split_date_column = next(
        (
            normalized_columns[name]
            for name in ("date", "calldate", "recorddate")
            if name in normalized_columns
        ),
        None,
    )
    split_time_column = next(
        (
            normalized_columns[name]
            for name in ("time", "calltime", "recordtime")
            if name in normalized_columns
        ),
        None,
    )
    for col in source_columns:
        if (
            dataset_type.upper() == "CDR"
            and split_date_column is not None
            and split_time_column == col
        ):
            results.append(
                ColumnMapping(
                    source_col=col,
                    canonical_field=None,
                    confidence=1.0,
                    match_method="derived",
                    candidate_fields=["start_time_utc"],
                )
            )
            continue
        mapping = _map_single_column(
            col,
            normalized_alias_to_canonical,
            alias_dict,
            threshold,
        )
        results.append(mapping)

    by_target: dict[str, list[ColumnMapping]] = {}
    for mapping in results:
        if mapping.canonical_field is not None:
            by_target.setdefault(mapping.canonical_field, []).append(mapping)
    for target, mappings in by_target.items():
        if len(mappings) > 1:
            for mapping in mappings:
                mapping.canonical_field = None
                mapping.match_method = "ambiguous"
                mapping.candidate_fields = [target]

    return results


def levenshtein_similarity(a: str, b: str) -> float:
    """
    Compute a 0.0–1.0 similarity score between strings *a* and *b*.

    Score = 1 - (edit_distance / max(len(a), len(b), 1))
    """
    max_len = max(len(a), len(b), 1)
    dist = Levenshtein.distance(a, b)
    return 1.0 - (dist / max_len)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _normalize(s: str) -> str:
    """Lowercase and remove separators and punctuation from header tokens."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _map_single_column(
    source_col: str,
    normalized_alias_to_canonical: dict[str, set[str]],
    alias_dict: dict[str, list[str]],
    threshold: float,
) -> ColumnMapping:
    """Return the best ColumnMapping for one source column."""
    norm_source = _normalize(source_col)

    # --- Pass 1: Normalised exact match ---
    if norm_source in normalized_alias_to_canonical:
        exact_candidates = sorted(normalized_alias_to_canonical[norm_source])
        if len(exact_candidates) > 1:
            return ColumnMapping(
                source_col=source_col,
                canonical_field=None,
                confidence=1.0,
                match_method="ambiguous",
                candidate_fields=exact_candidates,
            )
        canonical = exact_candidates[0]
        return ColumnMapping(
            source_col=source_col,
            canonical_field=canonical,
            confidence=1.0,
            match_method="normalized_exact",
        )

    # --- Pass 2: Fuzzy match against all normalised aliases ---
    scores: dict[str, float] = {}

    for canonical, aliases in alias_dict.items():
        all_forms = [_normalize(a) for a in aliases] + [_normalize(canonical)]
        for norm_alias in all_forms:
            score = levenshtein_similarity(norm_source, norm_alias)
            scores[canonical] = max(scores.get(canonical, 0.0), score)

    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    best_canonical, best_score = ranked[0]
    runner_up_score = ranked[1][1] if len(ranked) > 1 else 0.0
    if best_score >= threshold and best_score - runner_up_score >= 0.08:
        return ColumnMapping(
            source_col=source_col,
            canonical_field=best_canonical,
            confidence=round(best_score, 4),
            match_method="fuzzy",
        )
    if best_score >= threshold and best_score - runner_up_score < 0.08:
        candidates = [
            canonical
            for canonical, score in ranked
            if best_score - score < 0.08
        ]
        return ColumnMapping(
            source_col=source_col,
            canonical_field=None,
            confidence=round(best_score, 4),
            match_method="ambiguous",
            candidate_fields=candidates,
        )

    # --- No match ---
    return ColumnMapping(
        source_col=source_col,
        canonical_field=None,
        confidence=0.0,
        match_method="unmatched",
    )
