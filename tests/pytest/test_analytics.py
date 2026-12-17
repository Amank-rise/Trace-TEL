from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import polars as pl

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
    suggest_case_entities,
    top_case_entities,
    top_contacts,
    top_ipdr_destinations,
    tower_observations,
)


def test_top_case_entities_are_ranked_from_case_rows():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {"a_party_norm": "SUB-A", "b_party_norm": "SUB-B", "first_cell_id_norm": "404-11-1234-1", "last_cell_id_norm": None, "validation_flags": []},
                {"a_party_norm": "SUB-A", "b_party_norm": "SUB-C", "first_cell_id_norm": "404-11-1234-1", "last_cell_id_norm": None, "validation_flags": []},
                {"a_party_norm": "DECOY", "b_party_norm": "SUB-C", "first_cell_id_norm": "BAD", "last_cell_id_norm": None, "validation_flags": ["DUPLICATE_ROW"]},
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {"subscriber_id_norm": "SUB-B", "cell_id_norm": None, "validation_flags": ["INVALID_MSISDN"]},
            ]
        ),
        "TOWER": pl.DataFrame(
            [
                {"subscriber_id_norm": "SUB-A", "cell_id_norm": "404-11-1234-2", "validation_flags": []},
            ]
        ),
    }

    assert top_case_entities(datasets) == {
        "subscribers": ["SUB-A", "SUB-B", "SUB-C"],
        "cells": ["404-11-1234-1", "404-11-1234-2"],
    }


def test_entity_suggestions_match_partial_formatted_and_unseen_entities():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "09876543210",
                    "imei_norm": "356938035643809",
                    "imsi_norm": None,
                    "first_cell_id_norm": "404-11-1234-56789",
                    "last_cell_id_norm": None,
                    "validation_flags": [],
                }
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "+919876543210",
                    "imei_norm": None,
                    "imsi_norm": None,
                    "src_ip": "2409:40e4:2010:66d6::1",
                    "dst_ip": "8.8.8.8",
                    "cell_id_norm": "404-11-1234-56789",
                    "validation_flags": [],
                }
            ]
        ),
        "TOWER": pl.DataFrame(),
    }

    phone_matches = suggest_case_entities(datasets, "543210")
    ip_matches = suggest_case_entities(datasets, "2409:40")
    imei_matches = suggest_case_entities(datasets, "643809")

    assert {"kind": "SUBSCRIBER", "value": "+919876543210"} in phone_matches
    assert {"kind": "IP", "value": "2409:40e4:2010:66d6::1"} in ip_matches
    assert {"kind": "IMEI", "value": "356938035643809"} in imei_matches


def test_summary_aggregates_quality_metrics_per_dataset():
    files = [
        SimpleNamespace(
            dataset_type="CDR",
            total_rows=5,
            valid_rows=3,
            duplicate_rows=1,
            error_rows=2,
        ),
        SimpleNamespace(
            dataset_type="TOWER",
            total_rows=2,
            valid_rows=2,
            duplicate_rows=0,
            error_rows=0,
        ),
    ]

    summary = build_case_summary(files)

    assert summary["evidence_files"] == 2
    assert summary["datasets"]["CDR"]["rows"] == 5
    assert summary["datasets"]["TOWER"]["valid_rows"] == 2
    assert summary["quality_totals"] == {
        "rows": 7,
        "valid_rows": 5,
        "duplicate_rows": 1,
        "error_rows": 2,
    }


def test_top_contacts_excludes_duplicate_rows_and_retains_source_refs():
    cdr = pl.DataFrame(
        [
            {
                "a_party_norm": "A",
                "b_party_norm": "B",
                "duration_sec": 30.0,
                "start_time_utc": "2024-01-01T00:00:00+00:00",
                "validation_flags": [],
                "file_id": "file-1",
                "source_row_num": 1,
            },
            {
                "a_party_norm": "A",
                "b_party_norm": "B",
                "duration_sec": 90.0,
                "start_time_utc": "2024-01-01T00:01:00+00:00",
                "validation_flags": ["DUPLICATE_ROW"],
                "file_id": "file-1",
                "source_row_num": 2,
            },
            {
                "a_party_norm": "C",
                "b_party_norm": "D",
                "duration_sec": 20.0,
                "start_time_utc": "2024-01-01T00:02:00+00:00",
                "validation_flags": ["DUPLICATE_ROW"],
                "file_id": "file-2",
                "source_row_num": 1,
            },
        ]
    )

    result = top_contacts(cdr, "A")

    assert result["duplicates_excluded"] == 1
    assert result["contacts"][0]["contact"] == "B"
    assert result["contacts"][0]["record_count"] == 1
    assert result["contacts"][0]["total_duration_sec"] == 30.0
    assert result["contacts"][0]["source_refs"] == [
        {"file_id": "file-1", "source_row_num": 1}
    ]


def test_timeline_merges_sources_and_applies_aware_time_bounds():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "SUB",
                    "b_party_norm": "OTHER",
                    "start_time_utc": "2024-01-01T00:00:00+00:00",
                    "first_cell_id_norm": "CELL-1",
                    "validation_flags": [],
                    "file_id": "cdr-file",
                    "source_row_num": 1,
                }
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "SUB",
                    "session_start_utc": "2024-01-01T00:05:00+00:00",
                    "dst_ip": "192.0.2.1",
                    "validation_flags": [],
                    "file_id": "ipdr-file",
                    "source_row_num": 2,
                }
            ]
        ),
        "TOWER": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "SUB",
                    "event_time_utc": "2024-01-01T00:10:00+00:00",
                    "cell_id_norm": "CELL-2",
                    "validation_flags": [],
                    "file_id": "tower-file",
                    "source_row_num": 3,
                }
            ]
        ),
    }
    start = datetime(2024, 1, 1, 0, 4, tzinfo=timezone.utc)
    end = datetime(2024, 1, 1, 0, 11, tzinfo=timezone.utc)

    events, total = build_timeline(
        datasets,
        "SUB",
        start_utc=start,
        end_utc=end,
    )

    assert total == 2
    assert [event["dataset_type"] for event in events] == ["IPDR", "TOWER"]
    assert events[0]["source_ref"]["file_id"] == "ipdr-file"


def test_ipdr_destinations_exclude_invalid_and_duplicate_rows():
    ipdr = pl.DataFrame(
        [
            {
                "subscriber_id_norm": "SUB",
                "dst_ip": "192.0.2.1",
                "dst_port": 443,
                "protocol": "TCP",
                "bytes_uplink": 10,
                "bytes_downlink": 20,
                "validation_flags": [],
                "file_id": "ipdr-file",
                "source_row_num": 1,
            },
            {
                "subscriber_id_norm": "SUB",
                "dst_ip": "invalid",
                "dst_port": 443,
                "protocol": "TCP",
                "validation_flags": ["INVALID_IP_ADDRESS"],
                "file_id": "ipdr-file",
                "source_row_num": 2,
            },
            {
                "subscriber_id_norm": "SUB",
                "dst_ip": "192.0.2.1",
                "dst_port": 443,
                "protocol": "TCP",
                "validation_flags": ["DUPLICATE_ROW"],
                "file_id": "ipdr-file",
                "source_row_num": 3,
            },
        ]
    )

    result = top_ipdr_destinations(ipdr, "SUB")

    assert result["duplicates_excluded"] == 1
    assert result["invalid_destination_rows"] == 1
    assert result["destinations"][0]["session_count"] == 1
    assert result["destinations"][0]["total_bytes"] == 30


def test_tower_observations_explicitly_disclaim_exact_coordinates():
    tower = pl.DataFrame(
        [
            {
                "subscriber_id_norm": "SUB",
                "event_time_utc": "2024-01-01T00:00:00+00:00",
                "cell_id_norm": "CELL-1",
                "sector": 1,
                "validation_flags": [],
                "file_id": "tower-file",
                "source_row_num": 1,
            }
        ]
    )

    observations, total = tower_observations(tower, cell_id="CELL-1")

    assert total == 1
    assert observations[0]["sector"] == "1"
    assert "does not establish exact device coordinates" in observations[0]["interpretation"]


def test_imei_tracker_returns_shared_imei_with_source_filename_and_row():
    datasets = {
        "CDR": pl.DataFrame([
            {
                "a_party_norm": "+919801112233",
                "imei_norm": "356938035643809",
                "start_time_utc": "2024-06-15T16:00:00+00:00",
                "validation_flags": [],
                "file_id": "cdr-1",
                "source_row_num": 12,
            },
            {
                "a_party_norm": "+919804445566",
                "imei_norm": "356938035643809",
                "start_time_utc": "2024-06-15T16:01:00+00:00",
                "validation_flags": [],
                "file_id": "cdr-1",
                "source_row_num": 13,
            },
        ]),
        "TOWER": pl.DataFrame([
            {
                "subscriber_id_norm": "+919801112233",
                "imei_norm": "356938035643809",
                "event_time_utc": "2024-06-15T16:02:00+00:00",
                "validation_flags": ["DUPLICATE_ROW"],
                "file_id": "tower-1",
                "source_row_num": 9,
            }
        ]),
    }

    result = build_imei_tracker(datasets, [
        {"file_id": "cdr-1", "original_filename": "calls.csv"},
    ])

    assert len(result["links"]) == 2
    first = result["links"][0]
    assert first["finding_types"] == ["IMEI_SHARED_ACROSS_NUMBERS"]
    assert first["linked_subscribers"] == ["+919801112233", "+919804445566"]
    assert first["source_refs"][0]["original_filename"] == "calls.csv"
    assert first["source_refs"][0]["source_row_num"] in (12, 13)


def test_common_tower_dump_finder_intersects_selected_files_and_retains_rows():
    tower = pl.DataFrame([
        {
            "subscriber_id_norm": "+919801112233",
            "imei_norm": "356938035643809",
            "event_time_utc": "2024-06-15T16:00:00+00:00",
            "validation_flags": [],
            "file_id": "tower-1",
            "source_row_num": 10,
        },
        {
            "subscriber_id_norm": "+919801112233",
            "imei_norm": "356938035643809",
            "event_time_utc": "2024-06-15T16:08:00+00:00",
            "validation_flags": [],
            "file_id": "tower-2",
            "source_row_num": 20,
        },
        {
            "subscriber_id_norm": "+919804445566",
            "imei_norm": "356938035643810",
            "event_time_utc": "2024-06-15T16:08:00+00:00",
            "validation_flags": [],
            "file_id": "tower-2",
            "source_row_num": 21,
        },
    ])

    result = build_common_dump_identifiers(
        tower,
        ["tower-1", "tower-2"],
        [
            {"file_id": "tower-1", "original_filename": "scene-1.csv"},
            {"file_id": "tower-2", "original_filename": "scene-2.csv"},
        ],
    )

    assert [(item["identifier_type"], item["identifier"]) for item in result["identifiers"]] == [
        ("IMEI", "356938035643809"),
        ("MSISDN", "+919801112233"),
    ]
    msisdn = result["identifiers"][1]
    assert msisdn["first_observation_delta_seconds"] == 480
    assert msisdn["files"][0]["source_refs"][0]["source_row_num"] == 10


def test_analytics_views_apply_aware_time_filters_and_keep_source_references():
    start = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
    end = datetime(2024, 1, 1, 14, 0, tzinfo=timezone.utc)
    cdr = pl.DataFrame(
        [
            {
                "a_party_norm": "SUB",
                "b_party_norm": "OLD",
                "start_time_utc": "2024-01-01T11:00:00+00:00",
                "duration_sec": 30,
                "validation_flags": [],
                "file_id": "cdr-1",
                "source_row_num": 1,
            },
            {
                "a_party_norm": "SUB",
                "b_party_norm": "NEW",
                "start_time_utc": "2024-01-01T13:00:00+00:00",
                "duration_sec": 60,
                "validation_flags": [],
                "file_id": "cdr-1",
                "source_row_num": 2,
            },
        ]
    )
    ipdr = pl.DataFrame(
        [
            {
                "subscriber_id_norm": "SUB",
                "dst_ip": "192.0.2.1",
                "dst_port": 443,
                "protocol": "TCP",
                "bytes_uplink": 10,
                "bytes_downlink": 20,
                "session_start_utc": "2024-01-01T11:00:00+00:00",
                "validation_flags": [],
                "file_id": "ipdr-1",
                "source_row_num": 1,
            },
            {
                "subscriber_id_norm": "SUB",
                "dst_ip": "192.0.2.2",
                "dst_port": 443,
                "protocol": "TCP",
                "bytes_uplink": 20,
                "bytes_downlink": 40,
                "session_start_utc": "2024-01-01T13:00:00+00:00",
                "validation_flags": [],
                "file_id": "ipdr-1",
                "source_row_num": 2,
            },
        ]
    )
    tower = pl.DataFrame(
        [
            {
                "subscriber_id_norm": "SUB",
                "cell_id_norm": "CELL-OLD",
                "event_time_utc": "2024-01-01T11:00:00+00:00",
                "validation_flags": [],
                "file_id": "tower-1",
                "source_row_num": 1,
            },
            {
                "subscriber_id_norm": "SUB",
                "cell_id_norm": "CELL-NEW",
                "event_time_utc": "2024-01-01T13:00:00+00:00",
                "validation_flags": [],
                "file_id": "tower-1",
                "source_row_num": 2,
            },
        ]
    )

    contacts = top_contacts(cdr, "SUB", start_utc=start, end_utc=end)
    destinations = top_ipdr_destinations(ipdr, "SUB", start_utc=start, end_utc=end)
    observations, total = tower_observations(
        tower,
        subscriber_id="SUB",
        start_utc=start,
        end_utc=end,
    )

    assert [item["contact"] for item in contacts["contacts"]] == ["NEW"]
    assert contacts["contacts"][0]["source_refs"][0]["source_row_num"] == 2
    assert [item["destination_ip"] for item in destinations["destinations"]] == ["192.0.2.2"]
    assert destinations["destinations"][0]["source_refs"][0]["source_row_num"] == 2
    assert total == 1
    assert observations[0]["cell_id"] == "CELL-NEW"
    assert observations[0]["source_ref"]["source_row_num"] == 2


def test_correlations_are_deterministic_source_linked_and_caveated():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "A",
                    "b_party_norm": "COMMON",
                    "imei_norm": "IMEI-X",
                    "first_cell_id_norm": "CELL-1",
                    "last_cell_id_norm": None,
                    "start_time_utc": "2024-01-01T00:00:00+00:00",
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 1,
                },
                {
                    "a_party_norm": "B",
                    "b_party_norm": "COMMON",
                    "imei_norm": "IMEI-X",
                    "first_cell_id_norm": "CELL-1",
                    "last_cell_id_norm": None,
                    "start_time_utc": "2024-01-01T00:02:00+00:00",
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 2,
                },
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "A",
                    "dst_ip": "192.0.2.10",
                    "session_start_utc": "2024-01-01T00:01:00+00:00",
                    "validation_flags": [],
                    "file_id": "ipdr-1",
                    "source_row_num": 1,
                }
            ]
        ),
        "TOWER": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "A",
                    "cell_id_norm": "CELL-1",
                    "event_time_utc": "2024-01-01T00:01:00+00:00",
                    "validation_flags": [],
                    "file_id": "tower-1",
                    "source_row_num": 1,
                },
                {
                    "subscriber_id_norm": "B",
                    "cell_id_norm": "CELL-1",
                    "event_time_utc": "2024-01-01T00:03:00+00:00",
                    "validation_flags": [],
                    "file_id": "tower-1",
                    "source_row_num": 2,
                },
            ]
        ),
    }

    findings, stats = generate_candidate_findings(datasets)
    codes = {finding["rule_code"] for finding in findings}

    assert codes == {
        "CDR_TOWER_SYNC",
        "CDR_IPDR_BURST",
        "CO_LOCATION",
        "SIM_SWAP_CANDIDATE",
        "COMMON_CONTACT_BRIDGE",
    }
    assert stats["candidate_count"] == len(findings)
    assert all(finding["source_refs_json"]["evidence"] for finding in findings)
    assert all(finding["confidence_note"] for finding in findings)


def test_correlations_merge_multiple_matches_for_same_entity_pair():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "A",
                    "b_party_norm": "B",
                    "start_time_utc": "2024-01-01T00:00:00+00:00",
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 1,
                },
                {
                    "a_party_norm": "A",
                    "b_party_norm": "C",
                    "start_time_utc": "2024-01-01T00:01:00+00:00",
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 2,
                },
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "A",
                    "dst_ip": "192.0.2.10",
                    "session_start_utc": "2024-01-01T00:01:30+00:00",
                    "validation_flags": [],
                    "file_id": "ipdr-1",
                    "source_row_num": 1,
                }
            ]
        ),
        "TOWER": pl.DataFrame(),
    }

    findings, _ = generate_candidate_findings(datasets, window_seconds=300)

    burst = [f for f in findings if f["rule_code"] == "CDR_IPDR_BURST"]
    assert len(burst) == 1
    assert burst[0]["source_refs_json"]["source_ref_count"] == 3


def test_insights_detects_night_activity_silent_gaps_and_short_bursts():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "+919871234567",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 8,
                    "start_time_utc": "2024-11-15T17:00:00+00:00",  # 22:30 IST (night)
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 1,
                },
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "+919871234567",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 10,
                    "start_time_utc": "2024-11-15T17:05:00+00:00",
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 2,
                },
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "+919871234567",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 12,
                    "start_time_utc": "2024-11-15T17:10:00+00:00",
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 3,
                },
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "+919871234567",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 120,
                    "start_time_utc": "2024-11-16T12:00:00+00:00",  # > 18h later
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 4,
                },
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "+919876543210",
                    "protocol": "TCP",
                    "bytes_uplink": 100,
                    "bytes_downlink": 200,
                    "session_start_utc": "2024-11-15T17:15:00+00:00",
                    "validation_flags": [],
                    "file_id": "ipdr-1",
                    "source_row_num": 1,
                }
            ]
        ),
        "TOWER": pl.DataFrame(),
    }

    insights = build_insights(datasets, subscriber_id="+919876543210", gap_hours=12.0)

    assert insights["night_activity"]["night_cdr_count"] == 3
    assert insights["night_activity"]["total_cdr_count"] == 4
    assert len(insights["silent_periods"]) == 1
    assert insights["silent_periods"][0]["duration_hours"] > 18.0
    assert len(insights["short_duration_bursts"]) == 1
    assert insights["short_duration_bursts"][0]["call_count"] == 3


def test_link_graph_compare_and_trajectory():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "SUB-1",
                    "b_party_norm": "COMMON",
                    "imei_norm": "IMEI-99",
                    "first_cell_id_norm": "Cell_101",
                    "start_time_utc": "2024-11-15T10:00:00+00:00",
                    "duration_sec": 25,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 1,
                },
                {
                    "a_party_norm": "SUB-2",
                    "b_party_norm": "COMMON",
                    "imei_norm": "IMEI-99",
                    "first_cell_id_norm": "Cell_101",
                    "start_time_utc": "2024-11-15T10:02:00+00:00",
                    "duration_sec": 40,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 2,
                },
            ]
        ),
        "IPDR": pl.DataFrame(),
        "TOWER": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "SUB-1",
                    "cell_id_norm": "Cell_101",
                    "event_time_utc": "2024-11-15T10:01:00+00:00",
                    "validation_flags": [],
                    "file_id": "tower-1",
                    "source_row_num": 1,
                }
            ]
        ),
    }

    graph = build_link_graph(datasets)
    assert any(n["id"] == "IMEI:IMEI-99" and n["alert"] for n in graph["nodes"])
    assert any(e["kind"] == "CALL" and e["source_refs"] for e in graph["edges"])

    comparison = compare_subscribers(datasets, ["SUB-1", "SUB-2"])
    assert comparison["shared_contacts"][0]["contact"] == "COMMON"
    assert comparison["shared_cells"][0]["cell_id"] == "Cell_101"
    assert comparison["shared_cells"][0]["min_time_delta_sec"] == 60
    assert comparison["shared_imeis"][0]["imei"] == "IMEI-99"

    traj = build_trajectory(
        datasets,
        cell_sites=[
            {
                "cell_id_norm": "Cell_101",
                "latitude": 28.628,
                "longitude": 77.219,
                "azimuth_deg": 0,
                "beamwidth_deg": 120,
                "estimated_range_m": 1200,
                "verification_status": "VERIFIED",
            }
        ],
        subscriber_id="SUB-1",
    )
    assert traj["total_matching"] == 2
    assert traj["points"][0]["latitude"] == 28.628


def test_correlation_run_refuses_oversized_input_instead_of_truncating():
    cdr = pl.DataFrame(
        [
            {
                "start_time_utc": "2024-01-01T00:00:00+00:00",
                "validation_flags": [],
            }
        ]
    )
    empty = pl.DataFrame()
    datasets = {"CDR": cdr, "IPDR": empty, "TOWER": empty}

    import pytest

    with pytest.raises(ValueError, match="more than 10,000"):
        generate_candidate_findings(datasets, max_records=0)


def test_insights_and_link_graph_respect_time_range_filter():
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "SUB-1",
                    "b_party_norm": "EARLY",
                    "imei_norm": "IMEI-1",
                    "first_cell_id_norm": "Cell_1",
                    "start_time_utc": "2024-11-15T09:00:00+00:00",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 30,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 1,
                },
                {
                    "a_party_norm": "SUB-1",
                    "b_party_norm": "IN-WINDOW",
                    "imei_norm": "IMEI-1",
                    "first_cell_id_norm": "Cell_2",
                    "start_time_utc": "2024-11-15T12:30:00+00:00",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 45,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 2,
                },
                {
                    "a_party_norm": "SUB-1",
                    "b_party_norm": "LATE",
                    "imei_norm": "IMEI-1",
                    "first_cell_id_norm": "Cell_3",
                    "start_time_utc": "2024-11-15T18:00:00+00:00",
                    "call_type": "VOICE_MOC",
                    "duration_sec": 20,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 3,
                },
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "SUB-1",
                    "dst_ip": "1.1.1.1",
                    "protocol": "TCP",
                    "bytes_uplink": 50,
                    "bytes_downlink": 50,
                    "session_start_utc": "2024-11-15T12:45:00+00:00",
                    "validation_flags": [],
                    "file_id": "ipdr-1",
                    "source_row_num": 1,
                },
                {
                    "subscriber_id_norm": "SUB-1",
                    "dst_ip": "8.8.8.8",
                    "protocol": "UDP",
                    "bytes_uplink": 50,
                    "bytes_downlink": 50,
                    "session_start_utc": "2024-11-15T20:00:00+00:00",
                    "validation_flags": [],
                    "file_id": "ipdr-1",
                    "source_row_num": 2,
                },
            ]
        ),
        "TOWER": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "SUB-1",
                    "cell_id_norm": "Cell_2",
                    "event_time_utc": "2024-11-15T12:35:00+00:00",
                    "validation_flags": [],
                    "file_id": "tower-1",
                    "source_row_num": 1,
                }
            ]
        ),
    }

    start = datetime(2024, 11, 15, 12, 0, tzinfo=timezone.utc)
    end = datetime(2024, 11, 15, 13, 0, tzinfo=timezone.utc)

    insights = build_insights(
        datasets, subscriber_id="SUB-1", start_utc=start, end_utc=end
    )
    assert insights["night_activity"]["total_cdr_count"] == 1
    assert [p["protocol"] for p in insights["ipdr_protocols"]] == ["TCP"]

    graph = build_link_graph(
        datasets, subscriber_id="SUB-1", start_utc=start, end_utc=end
    )
    node_ids = {n["id"] for n in graph["nodes"]}
    assert "SUB:IN-WINDOW" in node_ids
    assert "SUB:EARLY" not in node_ids
    assert "SUB:LATE" not in node_ids
    assert "IP:1.1.1.1" in node_ids
    assert "IP:8.8.8.8" not in node_ids


def test_impossible_travel_flags_distant_fast_jumps_and_ignores_short_hops():
    cell_sites = [
        {"cell_id_norm": "CELL_DEL", "latitude": 28.6280, "longitude": 77.2190},
        {"cell_id_norm": "CELL_NOI", "latitude": 28.5355, "longitude": 77.3910},  # ~19.7 km
        {"cell_id_norm": "CELL_MUM", "latitude": 19.0760, "longitude": 72.8777},  # ~1,148 km
    ]
    datasets = {
        "CDR": pl.DataFrame(),
        "IPDR": pl.DataFrame(),
        "TOWER": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "+919876543210",
                    "cell_id_norm": "CELL_DEL",
                    "event_time_utc": "2024-11-15T10:00:00+00:00",
                    "validation_flags": [],
                    "file_id": "t-1",
                    "source_row_num": 1,
                },
                {
                    "subscriber_id_norm": "+919876543210",
                    "cell_id_norm": "CELL_NOI",
                    "event_time_utc": "2024-11-15T10:01:00+00:00",  # < 30 km threshold
                    "validation_flags": [],
                    "file_id": "t-1",
                    "source_row_num": 2,
                },
                {
                    "subscriber_id_norm": "+919876543210",
                    "cell_id_norm": "CELL_MUM",
                    "event_time_utc": "2024-11-15T10:25:00+00:00",  # > 1,100 km in 24 min
                    "validation_flags": [],
                    "file_id": "t-1",
                    "source_row_num": 3,
                },
            ]
        ),
    }

    findings, _ = generate_candidate_findings(datasets, cell_sites=cell_sites)
    travel = [f for f in findings if f["rule_code"] == "IMPOSSIBLE_TRAVEL"]
    assert len(travel) == 1
    assert travel[0]["primary_entity"] == "+919876543210"
    assert "CELL_NOI->CELL_MUM" in travel[0]["secondary_entity"]
    assert travel[0]["source_refs_json"]["source_ref_count"] == 2


def test_suspect_profile_infers_night_day_base_and_masks_shared_imeis():
    from app.core.privacy import mask_analytics_data

    cell_sites = [
        {
            "cell_id_norm": "CELL_HOME",
            "latitude": 28.5420,
            "longitude": 77.4010,
            "operator": "Jio",
            "site_address": "Sector 62 Noida",
            "verification_status": "VERIFIED",
        },
        {
            "cell_id_norm": "CELL_WORK",
            "latitude": 28.6280,
            "longitude": 77.2190,
            "operator": "Airtel",
            "site_address": "Connaught Place Delhi",
            "verification_status": "VERIFIED",
        },
    ]
    datasets = {
        "CDR": pl.DataFrame(
            [
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "+919811112222",
                    "imei_norm": "356938035643809",
                    "first_cell_id_norm": "CELL_HOME",
                    "start_time_utc": "2024-11-15T18:00:00+00:00",  # 23:30 IST (Night)
                    "duration_sec": 60,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 1,
                },
                {
                    "a_party_norm": "+919876543210",
                    "b_party_norm": "+919811112222",
                    "imei_norm": "356938035643809",
                    "first_cell_id_norm": "CELL_WORK",
                    "start_time_utc": "2024-11-16T06:00:00+00:00",  # 11:30 IST (Day)
                    "duration_sec": 45,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 2,
                },
                {
                    "a_party_norm": "+919999000011",
                    "b_party_norm": "+919811112222",
                    "imei_norm": "356938035643809",
                    "first_cell_id_norm": "CELL_WORK",
                    "start_time_utc": "2024-11-16T07:00:00+00:00",
                    "duration_sec": 15,
                    "validation_flags": [],
                    "file_id": "cdr-1",
                    "source_row_num": 3,
                },
            ]
        ),
        "IPDR": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "+919876543210",
                    "imei_norm": "356938035643809",
                    "cell_id_norm": "CELL_HOME",
                    "dst_ip": "142.250.193.14",
                    "dst_port": 443,
                    "protocol": "UDP",
                    "bytes_uplink": 2000,
                    "bytes_downlink": 5000,
                    "session_start_utc": "2024-11-15T18:10:00+00:00",  # 23:40 IST (Night)
                    "validation_flags": [],
                    "file_id": "ipdr-1",
                    "source_row_num": 1,
                }
            ]
        ),
        "TOWER": pl.DataFrame(
            [
                {
                    "subscriber_id_norm": "+919876543210",
                    "imei_norm": "356938035643809",
                    "cell_id_norm": "CELL_WORK",
                    "event_time_utc": "2024-11-16T07:15:00+00:00",  # 12:45 IST (Day)
                    "validation_flags": [],
                    "file_id": "tower-1",
                    "source_row_num": 1,
                }
            ]
        ),
    }

    profile = build_suspect_profile(datasets, cell_sites=cell_sites, subscriber_id="+919876543210")
    assert profile["night_base"]["primary_tower"]["cell_id"] == "CELL_HOME"
    assert profile["night_base"]["primary_tower"]["share_pct"] == 100.0
    assert profile["day_base"]["primary_tower"]["cell_id"] == "CELL_WORK"
    assert profile["imeis"][0]["imei"] == "356938035643809"
    assert profile["imeis"][0]["shared_with_subscribers"] == ["+919999000011"]
    assert profile["top_contacts"][0]["contact"] == "+919811112222"
    assert profile["top_ipdr_destinations"][0]["dst_ip"] == "142.250.193.14"

    masked = mask_analytics_data(profile, mask=True)
    assert masked["subscriber_id"] != "+919876543210"
    assert masked["imeis"][0]["shared_with_subscribers"] != ["+919999000011"]
