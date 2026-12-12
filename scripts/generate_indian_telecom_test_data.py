#!/usr/bin/env python3
"""Generate deterministic, synthetic Indian telecom test CSVs for TRACE-TEL."""
from __future__ import annotations

import argparse
import csv
import ipaddress
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path


INCIDENT = datetime(2024, 6, 15, 22, 9, 48, tzinfo=timezone.utc)
SUSPECTS = (
    "+919801112233",
    "+919804445566",
    "+919807778899",
)
SHARED_IMEI = "356938035643809"
SHARED_IMSI = "404100000000001"
CDR_FIELDS = [
    "Calling No", "Called No", "Date", "Time", "Dur(s)", "Call Type",
    "First Cell ID", "Last Cell ID", "IMEI", "IMSI",
]
TOWER_FIELDS = [
    "MSISDN", "IMEI", "IMSI", "Event Time", "Cell ID", "Sector",
]
IPDR_FIELDS = [
    "MSISDN", "IMEI", "IMSI", "Source IP", "Source Port", "Destination IP",
    "Destination Port", "Protocol", "Bytes Uplink", "Bytes Downlink",
    "Session Start", "Session End",
]


def _write_rows(path: Path, fields: list[str], rows: list[dict[str, object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _format_date(value: datetime, style: int) -> str:
    formats = ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y")
    return value.strftime(formats[style % len(formats)])


def _cdr_row(
    calling: str,
    called: str,
    when: datetime,
    duration: int,
    imei: str,
    imsi: str,
    first_cell: str = "PAT-001",
    last_cell: str = "PAT-002",
    style: int = 0,
) -> dict[str, object]:
    return {
        "Calling No": calling,
        "Called No": called,
        "Date": _format_date(when, style),
        "Time": when.strftime("%H:%M:%S"),
        "Dur(s)": duration,
        "Call Type": "MO",
        "First Cell ID": first_cell,
        "Last Cell ID": last_cell,
        "IMEI": imei,
        "IMSI": imsi,
    }


def _cell_sites() -> tuple[list[str], list[dict[str, object]]]:
    fields = [
        "cell_id_norm", "global_cell_id", "mcc", "mnc", "lac_tac",
        "cell_number", "latitude", "longitude", "azimuth_deg",
        "beamwidth_deg", "estimated_range_m", "operator", "site_address",
        "source_provenance", "verification_status", "verified_date",
    ]
    rng = random.Random(1604)
    rows = []
    for index in range(50):
        city = "Patna" if index < 25 else "Bhagalpur"
        center_lat, center_lon = (
            (25.6093, 85.1376) if city == "Patna" else (25.2425, 86.9842)
        )
        cell_number = index + 1
        mcc = "404" if index % 2 == 0 else "405"
        mnc = "10" if index % 2 == 0 else "03"
        lac = 12000 + index
        rows.append({
            "cell_id_norm": f"{city[:3].upper()}-{cell_number:03d}",
            "global_cell_id": f"{mcc}{mnc}{lac:05d}{cell_number:07d}",
            "mcc": mcc,
            "mnc": mnc,
            "lac_tac": lac,
            "cell_number": cell_number,
            "latitude": f"{center_lat + rng.uniform(-0.035, 0.035):.6f}",
            "longitude": f"{center_lon + rng.uniform(-0.035, 0.035):.6f}",
            "azimuth_deg": (index % 3) * 120,
            "beamwidth_deg": 120,
            "estimated_range_m": 1200,
            "operator": "Airtel" if index % 2 == 0 else "Jio",
            "site_address": f"Synthetic reference area, {city}, Bihar",
            "source_provenance": "SYNTHETIC_TEST_DATA",
            "verification_status": "VERIFIED",
            "verified_date": "2024-06-01",
        })
    return fields, rows


def _write_cell_sites(path: Path) -> None:
    fields, rows = _cell_sites()
    _write_rows(path, fields, rows)


def _make_cdr(rng: random.Random) -> list[dict[str, object]]:
    phones = list(SUSPECTS) + [f"+9198{rng.randrange(100000000):08d}" for _ in range(60)]
    device_ids = [SHARED_IMEI, "356938035643810", "356938035643811"]
    imsis = [SHARED_IMSI, "404100000000002", "404100000000003"]
    rows = []
    for index in range(2446):
        when = INCIDENT - timedelta(days=rng.randrange(1, 21), minutes=rng.randrange(1, 1200))
        caller = phones[rng.randrange(len(phones))]
        called = phones[rng.randrange(len(phones))]
        while called == caller:
            called = phones[rng.randrange(len(phones))]
        device_index = rng.randrange(len(device_ids))
        rows.append(_cdr_row(
            caller, called, when, rng.randrange(1, 900),
            device_ids[device_index], imsis[device_index],
            style=index % 3,
        ))

    switch_time = INCIDENT - timedelta(minutes=40)
    rows.extend([
        _cdr_row(SUSPECTS[0], SUSPECTS[2], switch_time, 35, SHARED_IMEI, SHARED_IMSI, style=0),
        _cdr_row(SUSPECTS[1], SUSPECTS[2], switch_time + timedelta(seconds=12), 21, SHARED_IMEI, SHARED_IMSI, style=1),
        _cdr_row(SUSPECTS[1], SUSPECTS[2], INCIDENT - timedelta(minutes=8), 45, "356938035643810", "404100000000002", style=2),
        _cdr_row(SUSPECTS[0], SUSPECTS[1], INCIDENT, 12, SHARED_IMEI, SHARED_IMSI, style=0),
    ])
    unique_rows = rows[:2450]
    return unique_rows + [dict(row) for row in unique_rows[:50]]


def _write_cdr(path: Path, rng: random.Random) -> None:
    rows = _make_cdr(rng)
    with path.open("w", newline="", encoding="utf-8") as handle:
        handle.write(
            "Airtel Communications Ltd\n"
            "Synthetic test data only\n"
            "Report: Call Detail Records\n"
            "Circle: Bihar\n"
            "Period: 15/06/2024\n"
            "All subscriber values are fictional\n"
        )
        writer = csv.DictWriter(handle, fieldnames=CDR_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _tower_row(
    subscriber: str,
    imei: str,
    when: datetime,
    cell: str,
    sector: int,
    imsi: str,
) -> dict[str, object]:
    return {
        "MSISDN": subscriber,
        "IMEI": imei,
        "IMSI": imsi,
        "Event Time": when.isoformat().replace("+00:00", "Z"),
        "Cell ID": cell,
        "Sector": sector,
    }


def _write_tower_dump(path: Path, scene: int, rng: random.Random) -> None:
    scene_time = INCIDENT.replace(minute=0, second=0, microsecond=0)
    if scene == 2:
        scene_time += timedelta(minutes=8)
    first_cell = "PAT-001" if scene == 1 else "BHA-026"
    second_cell = "PAT-002" if scene == 1 else "BHA-027"
    rows = [
        _tower_row(SUSPECTS[0], SHARED_IMEI, scene_time, first_cell, 0, SHARED_IMSI),
        _tower_row(SUSPECTS[1], SHARED_IMEI, scene_time + timedelta(minutes=1), second_cell, 120, SHARED_IMSI),
        _tower_row(SUSPECTS[2], "356938035643811", scene_time + timedelta(minutes=2), first_cell, 240, "404100000000003"),
        _tower_row(SUSPECTS[0], SHARED_IMEI, scene_time + timedelta(minutes=3), second_cell, 120, SHARED_IMSI),
    ]
    for index in range(4996):
        subscriber_index = rng.randrange(len(SUSPECTS))
        when = scene_time + timedelta(minutes=rng.randrange(1, 360), seconds=rng.randrange(60))
        rows.append(_tower_row(
            SUSPECTS[subscriber_index],
            SHARED_IMEI if subscriber_index < 2 else "356938035643811",
            when,
            first_cell if rng.randrange(2) == 0 else second_cell,
            (index % 3) * 120,
            SHARED_IMSI if subscriber_index < 2 else "404100000000003",
        ))
    _write_rows(path, TOWER_FIELDS, rows)


def _write_ipdr(path: Path, rng: random.Random) -> None:
    ipv6_start = int(ipaddress.IPv6Address("2409:40e4:2010:66d6::1"))
    destinations = (
        ("2001:4860:4860::8888", 443, "TCP"),
        ("198.51.100.24", 3478, "UDP"),
        ("2001:db8:5222::1", 5222, "TCP"),
    )
    rows = []
    for index in range(3000):
        subscriber = SUSPECTS[index % len(SUSPECTS)]
        session_time = (
            INCIDENT + timedelta(seconds=42)
            if index == 0
            else INCIDENT - timedelta(days=rng.randrange(1, 21), minutes=rng.randrange(1, 1200))
        )
        destination_ip, destination_port, protocol = destinations[index % len(destinations)]
        source_ip = ipaddress.IPv6Address(ipv6_start + index).exploded
        rows.append({
            "MSISDN": subscriber,
            "IMEI": SHARED_IMEI if subscriber == SUSPECTS[0] else "356938035643810",
            "IMSI": SHARED_IMSI if subscriber != SUSPECTS[2] else "404100000000003",
            "Source IP": source_ip,
            "Source Port": rng.randrange(1024, 65536),
            "Destination IP": destination_ip,
            "Destination Port": destination_port,
            "Protocol": protocol,
            "Bytes Uplink": rng.randrange(100, 2_000_000),
            "Bytes Downlink": rng.randrange(100, 8_000_000),
            "Session Start": session_time.isoformat().replace("+00:00", "Z"),
            "Session End": (session_time + timedelta(seconds=rng.randrange(1, 600))).isoformat().replace("+00:00", "Z"),
        })
    _write_rows(path, IPDR_FIELDS, rows)


def generate(output_dir: Path, seed: int = 20240615) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    outputs = [
        output_dir / "cell_site_reference_bihar.csv",
        output_dir / "7320853597_airtel_cdr.csv",
        output_dir / "Spot_Jio_Scene1_TowerDump.csv",
        output_dir / "Spot_Jio_Scene2_TowerDump.csv",
        output_dir / "21048283_Jio_IPV6_IPDR.csv",
    ]
    _write_cell_sites(outputs[0])
    _write_cdr(outputs[1], rng)
    _write_tower_dump(outputs[2], 1, rng)
    _write_tower_dump(outputs[3], 2, rng)
    _write_ipdr(outputs[4], rng)
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "sample_data",
        help="Output directory (default: repository/sample_data)",
    )
    parser.add_argument("--seed", type=int, default=20240615)
    args = parser.parse_args()
    for path in generate(args.output_dir, args.seed):
        print(f"Wrote {path}")


if __name__ == "__main__":
    main()
