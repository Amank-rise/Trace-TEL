#!/usr/bin/env python3
"""Generate synthetic, messy telecom fixtures for local ingestion testing."""
from __future__ import annotations

import argparse
import csv
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "sample_data" / "chaos_test"
PREAMBLE_ROWS = (
    "Airtel / Jio sample export - synthetic test records only",
    "Report category: subscriber activity extract",
    "Circle reference: generated locally",
    "Export timestamp: generated at runtime",
    "Confidentiality label: synthetic test data",
    "Timezone note: timestamps include mixed local and UTC forms",
    "Column note: empty fields are intentionally retained",
    "End of operator metadata; column names follow",
)


def _write_table(
    path: Path,
    delimiter: str,
    headers: list[str],
    rows: list[list[object]],
) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        for line in PREAMBLE_ROWS:
            file.write(f"{line}\n")
        writer = csv.writer(file, delimiter=delimiter)
        writer.writerow(headers)
        writer.writerows(rows)


def _phone(rng: random.Random) -> str:
    return f"{rng.randint(6, 9)}{rng.randint(0, 999999999):09d}"


def _format_phone(number: str, variant: int) -> str:
    if variant % 4 == 0:
        return f"+91 {number[:5]}-{number[5:]}"
    if variant % 4 == 1:
        return f"91{number}"
    if variant % 4 == 2:
        return f"0{number}"
    return number


def _date_parts(value: datetime, variant: int) -> tuple[str, str]:
    if variant % 4 == 0:
        return value.strftime("%d/%m/%Y"), value.strftime("%H:%M:%S")
    if variant % 4 == 1:
        return value.strftime("%d-%m-%Y"), value.strftime("%H:%M")
    if variant % 4 == 2:
        return value.strftime("%Y-%m-%d"), value.strftime("%H:%M:%S")
    return value.strftime("%Y/%m/%d"), value.strftime("%H:%M:%S")


def generate(output_dir: Path, seed: int | None = None) -> dict[str, int]:
    rng = random.Random(seed if seed is not None else random.SystemRandom().randrange(2**63))
    output_dir.mkdir(parents=True, exist_ok=True)

    subscribers = [_phone(rng) for _ in range(18)]
    cells = [f"404-11-{rng.randint(1000, 9999)}-{rng.randint(10000, 99999)}" for _ in range(8)]
    base_time = datetime(2026, 9, 18, 8, 0)

    cdr_rows: list[list[object]] = []
    for index in range(48):
        when = base_time + timedelta(minutes=index * 17)
        date_value, time_value = _date_parts(when, index)
        cdr_rows.append([
            _format_phone(subscribers[index % len(subscribers)], index),
            _format_phone(subscribers[(index * 5 + 3) % len(subscribers)], index + 1),
            date_value,
            time_value,
            rng.choice([0, 12, 46, 135, "1.5 min", ""]),
            rng.choice(["MO", "MT", "SMS", ""]),
            cells[index % len(cells)],
            cells[(index + 1) % len(cells)] if index % 9 else "",
            f"{rng.randint(100000000000000, 999999999999999)}",
            f"{rng.randint(100000000000000, 999999999999999)}",
        ])
    cdr_rows.insert(16, cdr_rows[5].copy())
    cdr_rows[22][0] = ""

    _write_table(
        output_dir / "CDR_RealWorld.csv",
        "|",
        [
            "Calling Number", "Called Number", "Call Date", "Call Time",
            "Duration Seconds", "Call Type", "First Cell ID", "Last Cell ID",
            "IMEI", "IMSI",
        ],
        cdr_rows,
    )

    ipdr_rows: list[list[object]] = []
    for index in range(36):
        when = base_time + timedelta(minutes=index * 23)
        if index % 4 == 0:
            start_value: object = when.replace(tzinfo=timezone.utc).isoformat()
        elif index % 4 == 1:
            start_value = str(int(when.replace(tzinfo=timezone.utc).timestamp()))
        elif index % 4 == 2:
            start_value = str(int(when.replace(tzinfo=timezone.utc).timestamp() * 1000))
        else:
            start_value = when.strftime("%d/%m/%Y %H:%M:%S")
        ipdr_rows.append([
            _format_phone(subscribers[index % len(subscribers)], index + 2),
            "2409:40e4:2010:66d6::" + format(index + 1, "x"),
            "" if index % 7 == 0 else str(rng.randint(40000, 65000)),
            "2001:4860:4860::8888",
            rng.choice(["443", "3478", "5222", ""]),
            "TCP" if index % 2 else "UDP",
            start_value,
            "" if index % 8 == 0 else rng.randint(100, 100000),
            rng.randint(100, 500000),
        ])
    ipdr_rows.insert(10, ipdr_rows[3].copy())
    ipdr_rows[19][0] = ""
    _write_table(
        output_dir / "IPDR_RealWorld.csv",
        "\t",
        [
            "Subscriber ID", "Source IP", "Source Port", "Destination IP",
            "Destination Port", "Protocol", "Session Start", "Bytes Uplink",
            "Bytes Downlink",
        ],
        ipdr_rows,
    )

    tower_counts: dict[str, int] = {}
    for direction, delimiter, offset in (("North", "|", 0), ("South", ";", 4)):
        tower_rows: list[list[object]] = []
        for index in range(40):
            when = base_time + timedelta(minutes=index * 11 + offset)
            phone = subscribers[index % 12] if index % 3 else subscribers[(index + 4) % 18]
            if index % 3 == 0:
                time_value = when.strftime("%Y-%m-%dT%H:%M:%S")
            elif index % 3 == 1:
                time_value = when.strftime("%d-%m-%Y %H:%M:%S")
            else:
                time_value = when.strftime("%d/%m/%Y %H:%M")
            tower_rows.append([
                _format_phone(phone, index + offset),
                time_value,
                cells[(index + offset) % len(cells)],
                rng.choice(["LOCATION_UPDATE", "CALL_ATTEMPT", "DATA_SESSION", ""]),
                "" if index % 10 == 0 else rng.randint(1, 3),
            ])
        tower_rows.insert(12, tower_rows[2].copy())
        tower_rows[20][0] = ""
        filename = f"Tower_Dump_{direction}.csv"
        _write_table(
            output_dir / filename,
            delimiter,
            ["Subscriber ID", "Event Time", "CGI", "Event Type", "Sector"],
            tower_rows,
        )
        tower_counts[filename] = len(tower_rows)

    site_rows = []
    for cell in cells:
        site_rows.append([
            cell,
            round(rng.uniform(8.0, 35.0), 6),
            round(rng.uniform(68.0, 97.0), 6),
            rng.choice([0, 120, 240]),
            120,
            rng.randint(500, 3000),
            rng.choice(["Airtel", "Jio"]),
            "ESTIMATED",
            "SYNTHETIC_CHAOS_FIXTURE",
        ])
    _write_table(
        output_dir / "Cell_Sites_Synthetic.csv",
        ",",
        [
            "Cell ID", "Latitude", "Longitude", "Azimuth Deg", "Beamwidth Deg",
            "Estimated Range M", "Operator", "Verification Status", "Source Provenance",
        ],
        site_rows,
    )

    return {
        "cdr_rows": len(cdr_rows),
        "ipdr_rows": len(ipdr_rows),
        **{f"{name.lower()}_rows": count for name, count in tower_counts.items()},
        "cell_sites": len(site_rows),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--seed", type=int, default=None, help="Optional seed for repeatable fixtures")
    args = parser.parse_args()
    counts = generate(args.output_dir, args.seed)
    print(f"Generated synthetic chaos fixtures in {args.output_dir.resolve()}")
    for name, count in counts.items():
        print(f"  {name}: {count}")


if __name__ == "__main__":
    main()
