#!/usr/bin/env python3
"""
TRACE-TEL — Synthetic Forensic Dataset Generator
=================================================

Generates realistic Indian telecom records (CDR, IPDR, Tower Dump) across three
TSP formats with deliberately planted "Operation Midnight" forensic scenario.

Usage:
    python generate_synthetic_case.py [--volume small|medium|large] \
                                      [--seed 42] \
                                      [--output-dir ./data/synthetic]

Volume sizes:
    small  :  2,500 CDR   |   4,000 IPDR  |   3,000 Tower
    medium : 25,000 CDR   |  40,000 IPDR  | 30,000 Tower  (default)
    large  :100,000 CDR   | 160,000 IPDR  |120,000 Tower

Standalone — no DB connection required.
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import pathlib
import random
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

# ---------------------------------------------------------------------------
# Optional dependencies — provide helpful errors early
# ---------------------------------------------------------------------------
try:
    from faker import Faker
except ImportError:
    print("ERROR: 'faker' not installed. Run: pip install faker", file=sys.stderr)
    sys.exit(1)

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill
except ImportError:
    print("ERROR: 'openpyxl' not installed. Run: pip install openpyxl", file=sys.stderr)
    sys.exit(1)

# ---------------------------------------------------------------------------
# Volume config
# ---------------------------------------------------------------------------
VOLUME_CONFIG: dict[str, dict[str, int]] = {
    "small":  {"cdr": 2500,   "ipdr": 4000,   "tower": 3000},
    "medium": {"cdr": 25000,  "ipdr": 40000,  "tower": 30000},
    "large":  {"cdr": 100000, "ipdr": 160000, "tower": 120000},
}

# ---------------------------------------------------------------------------
# "Operation Midnight" constants — EXACT planted values
# ---------------------------------------------------------------------------
OPERATION_MIDNIGHT: dict[str, Any] = {
    "imei_9901": "356938035643809",
    "msisdn_a": "+919876543210",         # original SIM (swapped out)
    "msisdn_b": "+919988776655",         # burner SIM (swapped in 45 min before incident)
    "msisdn_c": "+919871234567",         # accomplice
    "incident_datetime":    datetime(2024, 11, 15, 22, 30, 0),
    "recon_datetime":       datetime(2024, 11, 14, 14,  0, 0),
    "swap_datetime":        datetime(2024, 11, 15, 21, 45, 0),
    "burst_call_datetime":  datetime(2024, 11, 15, 22, 28, 0),
    "burst_call_duration":  14,
    "burst_call_cell":      "Cell_104",
    "ipdr_session_start":   datetime(2024, 11, 15, 22, 28, 30),
    "ipdr_dst_ip":          "185.220.101.42",
    "ipdr_dst_port":        443,
    "tower_dump_1_cell":    "Cell_201",
    "tower_dump_2_cell":    "Cell_301",
    "tower_dump_1_window_start": datetime(2024, 11, 14, 13, 55, 0),
    "tower_dump_1_window_end":   datetime(2024, 11, 14, 14, 15, 0),
    "tower_dump_2_window_start": datetime(2024, 11, 15, 22, 25, 0),
    "tower_dump_2_window_end":   datetime(2024, 11, 15, 22, 35, 0),
}

# Reference CGNAT source IP base
CGNAT_SRC_IP = "172.18.{}.{}"

# Base date window for background traffic
BG_START = datetime(2024, 11, 10, 0, 0, 0)
BG_END   = datetime(2024, 11, 20, 23, 59, 59)

# Seed CSV location relative to this script
_SCRIPT_DIR = pathlib.Path(__file__).parent
_SEED_CSV = _SCRIPT_DIR.parent / "data" / "cell_site_reference_seed.csv"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _rand_datetime(rng: random.Random, start: datetime, end: datetime) -> datetime:
    delta = end - start
    return start + timedelta(seconds=rng.randint(0, int(delta.total_seconds())))


def _rand_msisdn(rng: random.Random, prefix: str = "+91") -> str:
    return f"{prefix}{rng.randint(7000000000, 9999999999)}"


def _rand_imei(rng: random.Random) -> str:
    return "".join(str(rng.randint(0, 9)) for _ in range(15))


def _rand_ip_private(rng: random.Random) -> str:
    return CGNAT_SRC_IP.format(rng.randint(0, 255), rng.randint(1, 254))


def _rand_ip_public(rng: random.Random) -> str:
    return f"{rng.randint(1,223)}.{rng.randint(0,255)}.{rng.randint(0,255)}.{rng.randint(1,254)}"


def _rand_port(rng: random.Random, ephemeral: bool = True) -> int:
    if ephemeral:
        return rng.randint(32768, 65535)
    return rng.choice([80, 443, 8080, 8443, 53, 25, 587, 993, 995, 22, 21])


def _rand_protocol(rng: random.Random) -> str:
    return rng.choice(["TCP", "UDP", "TCP", "TCP"])  # weighted toward TCP


def _rand_bytes(rng: random.Random, min_b: int = 500, max_b: int = 5_000_000) -> int:
    return rng.randint(min_b, max_b)


def _load_cell_sites() -> list[dict]:
    """Load cell_site_reference_seed.csv; falls back to minimal inline seed."""
    if _SEED_CSV.exists():
        rows = []
        with open(_SEED_CSV, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                rows.append(row)
        return rows
    # Fallback minimal seed so the script works without the CSV present
    return [
        {"cell_id_norm": "Cell_104", "latitude": "28.6139", "longitude": "77.2090", "operator": "Jio"},
        {"cell_id_norm": "Cell_105", "latitude": "28.6155", "longitude": "77.2100", "operator": "Jio"},
        {"cell_id_norm": "Cell_201", "latitude": "28.5355", "longitude": "77.3910", "operator": "Airtel"},
        {"cell_id_norm": "Cell_301", "latitude": "28.4595", "longitude": "77.0266", "operator": "Vi"},
    ]


# ---------------------------------------------------------------------------
# Phone prefix variant generator (for defect injection)
# ---------------------------------------------------------------------------
def _phone_prefix_variants(rng: random.Random, msisdn_e164: str) -> str:
    """Return msisdn in one of four prefix formats, chosen randomly."""
    # Strip leading + or country code for manipulation
    digits = msisdn_e164.lstrip("+")
    if digits.startswith("91"):
        ten = digits[2:]
    else:
        ten = digits[-10:]
    choice = rng.randint(0, 3)
    if choice == 0:
        return f"+91{ten}"
    elif choice == 1:
        return f"91{ten}"
    elif choice == 2:
        return f"0{ten}"
    else:
        return ten


# ---------------------------------------------------------------------------
# Timestamp format variants (for defect injection)
# ---------------------------------------------------------------------------
def _timestamp_variant(rng: random.Random, dt: datetime) -> str:
    """Return dt as one of three timestamp formats."""
    slot = rng.randint(0, 2)
    if slot == 0:
        return dt.strftime("%d/%m/%Y %H:%M:%S")
    elif slot == 1:
        return str(int(dt.replace(tzinfo=timezone.utc).timestamp()))
    else:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Main generator class
# ---------------------------------------------------------------------------

class SyntheticCaseGenerator:
    """
    Generates synthetic Indian telecom forensic data with planted "Operation Midnight"
    scenario. Fully reproducible via seed parameter.
    """

    def __init__(
        self,
        volume: str = "medium",
        seed: int = 42,
        output_dir: str = "./data/synthetic",
    ) -> None:
        if volume not in VOLUME_CONFIG:
            raise ValueError(f"volume must be one of {list(VOLUME_CONFIG.keys())}")
        self.volume = volume
        self.seed = seed
        self.output_dir = pathlib.Path(output_dir)
        self.rng = random.Random(seed)
        self.fake = Faker("en_IN")
        self.fake.seed_instance(seed)

        self.vol = VOLUME_CONFIG[volume]
        self.cell_sites = _load_cell_sites()
        self.cell_ids = [c["cell_id_norm"] for c in self.cell_sites]

        # Pre-generate MSISDN pools (background traffic)
        self._bg_msisdn_pool = [_rand_msisdn(self.rng) for _ in range(5000)]
        # Dedicated bystander pools for the two tower dumps (non-overlapping)
        self._dump1_bystanders = [_rand_msisdn(self.rng) for _ in range(30000)]
        self._dump2_bystanders = [_rand_msisdn(self.rng) for _ in range(30000)]
        # Control MSISDN_X — appears in BOTH dumps
        self._control_msisdn_x = _rand_msisdn(self.rng)
        # IMEI pool for background traffic
        self._bg_imei_pool = [_rand_imei(self.rng) for _ in range(2000)]

    # ------------------------------------------------------------------ #
    # Public entry point                                                   #
    # ------------------------------------------------------------------ #

    def generate(self) -> dict[str, str]:
        """
        Orchestrate all generation steps. Returns dict mapping output file keys
        to absolute file paths.
        """
        self.output_dir.mkdir(parents=True, exist_ok=True)

        print(f"[TRACE-TEL] Generating {self.volume} dataset (seed={self.seed}) …")
        print(f"[TRACE-TEL] Output directory: {self.output_dir.resolve()}")

        # Step 1: Generate background data
        print("[TRACE-TEL] 1/5  Generating background CDR records …")
        bg_cdr = self._generate_background_cdr(self.vol["cdr"])

        print("[TRACE-TEL] 2/5  Generating background IPDR records …")
        bg_ipdr = self._generate_background_ipdr(self.vol["ipdr"])

        # Tower dump counts (split roughly 50/25/25 across 3 tower groups)
        td_n = self.vol["tower"]
        bg_tower1 = self._generate_background_tower_dump(
            td_n // 2, [OPERATION_MIDNIGHT["tower_dump_1_cell"]], dump_id=1
        )
        bg_tower2 = self._generate_background_tower_dump(
            td_n - td_n // 2, [OPERATION_MIDNIGHT["tower_dump_2_cell"]], dump_id=2
        )

        # Step 2: Inject defects into background data (planted records added AFTER)
        print("[TRACE-TEL] 3/5  Injecting data quality defects …")
        bg_cdr   = self._inject_data_quality_defects(bg_cdr)
        bg_ipdr  = self._inject_data_quality_defects(bg_ipdr, field_map="ipdr")
        bg_tower1 = self._inject_data_quality_defects(bg_tower1, field_map="tower")
        bg_tower2 = self._inject_data_quality_defects(bg_tower2, field_map="tower")

        # Step 3: Plant scenario records (NOT defect-injected)
        print("[TRACE-TEL] 4/5  Planting Operation Midnight scenario …")
        planted = self._plant_operation_midnight()

        # Merge planted records into background (planted records appended LAST)
        final_cdr    = bg_cdr    + planted["cdr_records"]
        final_ipdr   = bg_ipdr   + planted["ipdr_records"]
        final_tower1 = bg_tower1 + planted["tower_dump_1"]
        final_tower2 = bg_tower2 + planted["tower_dump_2"]

        # Step 4: Write all three operator formats
        print("[TRACE-TEL] 5/5  Writing operator-format output files …")
        paths: dict[str, str] = {}

        # Format A — Jio-style CSV
        paths.update(
            self._write_format_a_jio_csv(final_cdr, final_ipdr, final_tower1, self.output_dir)
        )
        # Format B — Airtel-style XLSX with preamble
        paths.update(
            self._write_format_b_airtel_xlsx(final_cdr, final_ipdr, final_tower2, self.output_dir)
        )
        # Format C — Vi/BSNL pipe-delimited CSV
        paths.update(
            self._write_format_c_vi_bsnl_pipe_csv(final_cdr, final_ipdr, final_tower1, self.output_dir)
        )

        # Print summary
        self._print_summary(paths, final_cdr, final_ipdr, final_tower1, final_tower2)

        return paths

    # ------------------------------------------------------------------ #
    # Background data generators                                           #
    # ------------------------------------------------------------------ #

    def _generate_background_cdr(self, n: int) -> list[dict]:
        """Generate n rows of benign CDR traffic."""
        records = []
        call_types = ["VOICE_MOC", "VOICE_MTC", "SMS_MO", "SMS_MT", "VOICE_MOC", "VOICE_MOC"]
        for _ in range(n):
            a_party = self.rng.choice(self._bg_msisdn_pool)
            b_party = self.rng.choice(self._bg_msisdn_pool)
            while b_party == a_party:
                b_party = self.rng.choice(self._bg_msisdn_pool)
            call_type = self.rng.choice(call_types)
            start_dt = _rand_datetime(self.rng, BG_START, BG_END)
            duration = self.rng.randint(5, 1800) if "VOICE" in call_type else 0
            imei = self.rng.choice(self._bg_imei_pool)
            imsi = "404" + str(self.rng.randint(10, 70)).zfill(2) + str(self.rng.randint(10**9, 10**10 - 1))
            first_cell = self.rng.choice(self.cell_ids)
            last_cell  = self.rng.choice(self.cell_ids)
            records.append({
                "_a_party":    a_party,
                "_b_party":    b_party,
                "_call_type":  call_type,
                "_start_dt":   start_dt,
                "_duration":   duration,
                "_imei":       imei,
                "_imsi":       imsi,
                "_first_cell": first_cell,
                "_last_cell":  last_cell,
            })
        return records

    def _generate_background_ipdr(self, n: int) -> list[dict]:
        """Generate n rows of benign IPDR session records."""
        records = []
        for _ in range(n):
            subscriber = self.rng.choice(self._bg_msisdn_pool)
            session_start = _rand_datetime(self.rng, BG_START, BG_END)
            session_end   = session_start + timedelta(seconds=self.rng.randint(10, 7200))
            src_ip    = _rand_ip_private(self.rng)
            src_port  = _rand_port(self.rng, ephemeral=True)
            dst_ip    = _rand_ip_public(self.rng)
            dst_port  = _rand_port(self.rng, ephemeral=False)
            proto     = _rand_protocol(self.rng)
            up_bytes  = _rand_bytes(self.rng)
            dn_bytes  = _rand_bytes(self.rng)
            imei      = self.rng.choice(self._bg_imei_pool)
            records.append({
                "_subscriber":     subscriber,
                "_session_start":  session_start,
                "_session_end":    session_end,
                "_src_ip":         src_ip,
                "_src_port":       src_port,
                "_dst_ip":         dst_ip,
                "_dst_port":       dst_port,
                "_proto":          proto,
                "_up_bytes":       up_bytes,
                "_dn_bytes":       dn_bytes,
                "_imei":           imei,
            })
        return records

    def _generate_background_tower_dump(
        self, n: int, tower_cells: list[str], dump_id: int
    ) -> list[dict]:
        """Generate n rows of bystander tower events at specified cells."""
        records = []
        event_types = ["CALL_ATTEMPT", "CALL_CONNECT", "LOCATION_UPDATE", "HANDOVER", "SMS"]
        bystanders = self._dump1_bystanders if dump_id == 1 else self._dump2_bystanders

        # Time window for the dump
        if dump_id == 1:
            start = OPERATION_MIDNIGHT["tower_dump_1_window_start"] - timedelta(hours=2)
            end   = OPERATION_MIDNIGHT["tower_dump_1_window_end"]   + timedelta(hours=2)
        else:
            start = OPERATION_MIDNIGHT["tower_dump_2_window_start"] - timedelta(hours=2)
            end   = OPERATION_MIDNIGHT["tower_dump_2_window_end"]   + timedelta(hours=2)

        for i in range(n):
            msisdn = bystanders[i % len(bystanders)]
            cell   = self.rng.choice(tower_cells)
            evt_dt = _rand_datetime(self.rng, start, end)
            imei   = self.rng.choice(self._bg_imei_pool)
            imsi   = "404" + str(self.rng.randint(10, 70)).zfill(2) + str(self.rng.randint(10**9, 10**10 - 1))
            records.append({
                "_msisdn":     msisdn,
                "_event_dt":   evt_dt,
                "_cell":       cell,
                "_sector":     self.rng.randint(1, 3),
                "_event_type": self.rng.choice(event_types),
                "_imei":       imei,
                "_imsi":       imsi,
            })

        # Inject control MSISDN_X into dump1 only (at this call site)
        if dump_id == 1:
            records.append({
                "_msisdn":     self._control_msisdn_x,
                "_event_dt":   OPERATION_MIDNIGHT["tower_dump_1_window_start"] + timedelta(minutes=5),
                "_cell":       tower_cells[0],
                "_sector":     1,
                "_event_type": "LOCATION_UPDATE",
                "_imei":       self.rng.choice(self._bg_imei_pool),
                "_imsi":       "404030000000001",
            })

        return records

    # ------------------------------------------------------------------ #
    # Operation Midnight planted records                                   #
    # ------------------------------------------------------------------ #

    def _plant_operation_midnight(self) -> dict:
        """Plant exact forensic records for the Operation Midnight scenario."""
        sc = OPERATION_MIDNIGHT
        imei   = sc["imei_9901"]
        msisdn_a = sc["msisdn_a"]
        msisdn_b = sc["msisdn_b"]
        msisdn_c = sc["msisdn_c"]

        cdr_records: list[dict] = []
        ipdr_records: list[dict] = []
        tower_dump_1: list[dict] = []
        tower_dump_2: list[dict] = []

        # --- CDR: MSISDN_A on IMEI_9901 (Day-5 to swap_datetime) ---
        base_start = sc["swap_datetime"] - timedelta(days=5)
        for i in range(12):
            call_dt = base_start + timedelta(hours=i * 10)
            if call_dt >= sc["swap_datetime"]:
                break
            cdr_records.append({
                "_a_party":    msisdn_a,
                "_b_party":    self.rng.choice(self._bg_msisdn_pool),
                "_call_type":  "VOICE_MOC",
                "_start_dt":   call_dt,
                "_duration":   self.rng.randint(60, 600),
                "_imei":       imei,
                "_imsi":       "404030987654321",
                "_first_cell": self.rng.choice(self.cell_ids),
                "_last_cell":  self.rng.choice(self.cell_ids),
            })

        # --- CDR: last record of MSISDN_A on IMEI_9901 at swap_datetime ---
        cdr_records.append({
            "_a_party":    msisdn_a,
            "_b_party":    self.rng.choice(self._bg_msisdn_pool),
            "_call_type":  "SMS_MO",
            "_start_dt":   sc["swap_datetime"],
            "_duration":   0,
            "_imei":       imei,
            "_imsi":       "404030987654321",
            "_first_cell": "Cell_101",
            "_last_cell":  "Cell_101",
        })

        # --- CDR: MSISDN_B on IMEI_9901 after swap ---
        for i in range(5):
            call_dt = sc["swap_datetime"] + timedelta(minutes=10 * (i + 1))
            if call_dt >= sc["burst_call_datetime"]:
                break
            cdr_records.append({
                "_a_party":    msisdn_b,
                "_b_party":    self.rng.choice(self._bg_msisdn_pool),
                "_call_type":  "VOICE_MOC",
                "_start_dt":   call_dt,
                "_duration":   self.rng.randint(30, 180),
                "_imei":       imei,
                "_imsi":       "404030111222333",
                "_first_cell": "Cell_104",
                "_last_cell":  "Cell_104",
            })

        # --- CDR: 14-sec burst call MSISDN_B → MSISDN_C on Cell_104 ---
        cdr_records.append({
            "_a_party":    msisdn_b,
            "_b_party":    msisdn_c,
            "_call_type":  "VOICE_MOC",
            "_start_dt":   sc["burst_call_datetime"],
            "_duration":   sc["burst_call_duration"],
            "_imei":       imei,
            "_imsi":       "404030111222333",
            "_first_cell": sc["burst_call_cell"],
            "_last_cell":  sc["burst_call_cell"],
        })

        # --- IPDR: recurring sessions to 185.220.101.42 (Day-3 and Day-1) ---
        for days_before in [3, 1]:
            earlier_dt = sc["incident_datetime"] - timedelta(days=days_before, hours=2)
            ipdr_records.append({
                "_subscriber":    msisdn_b,
                "_session_start": earlier_dt,
                "_session_end":   earlier_dt + timedelta(seconds=240),
                "_src_ip":        "172.18.11.42",
                "_src_port":      self.rng.randint(40000, 60000),
                "_dst_ip":        sc["ipdr_dst_ip"],
                "_dst_port":      sc["ipdr_dst_port"],
                "_proto":         "TCP",
                "_up_bytes":      12000,
                "_dn_bytes":      34000,
                "_imei":          imei,
            })

        # --- IPDR: post-burst-call session (30s after burst call) ---
        ipdr_records.append({
            "_subscriber":    msisdn_b,
            "_session_start": sc["ipdr_session_start"],
            "_session_end":   sc["ipdr_session_start"] + timedelta(seconds=300),
            "_src_ip":        "2409:40e4:2010:66d6::1",
            "_src_port":      51234,
            "_dst_ip":        sc["ipdr_dst_ip"],
            "_dst_port":      sc["ipdr_dst_port"],
            "_proto":         "TCP",
            "_up_bytes":      45000,
            "_dn_bytes":      5000,
            "_imei":          imei,
        })

        # --- Tower Dump 1 (Recon site, Cell_201, Day-1) ---
        # MSISDN_B at recon_datetime
        tower_dump_1.append({
            "_msisdn":     msisdn_b,
            "_event_dt":   sc["recon_datetime"],
            "_cell":       sc["tower_dump_1_cell"],
            "_sector":     1,
            "_event_type": "LOCATION_UPDATE",
            "_imei":       imei,
            "_imsi":       "404030111222333",
        })
        # MSISDN_C at recon_datetime + 5 min
        tower_dump_1.append({
            "_msisdn":     msisdn_c,
            "_event_dt":   sc["recon_datetime"] + timedelta(minutes=5),
            "_cell":       sc["tower_dump_1_cell"],
            "_sector":     2,
            "_event_type": "CALL_ATTEMPT",
            "_imei":       _rand_imei(self.rng),
            "_imsi":       "404030999888777",
        })
        # Control MSISDN_X also injected into dump 2 (for both-dump intersection test)
        tower_dump_1.append({
            "_msisdn":     self._control_msisdn_x,
            "_event_dt":   sc["tower_dump_1_window_start"] + timedelta(minutes=7),
            "_cell":       sc["tower_dump_1_cell"],
            "_sector":     3,
            "_event_type": "SMS",
            "_imei":       self.rng.choice(self._bg_imei_pool),
            "_imsi":       "404030000000001",
        })

        # --- Tower Dump 2 (Incident site, Cell_301, Day-0) ---
        # MSISDN_B at window_start + 2 min
        tower_dump_2.append({
            "_msisdn":     msisdn_b,
            "_event_dt":   sc["tower_dump_2_window_start"] + timedelta(minutes=2),
            "_cell":       sc["tower_dump_2_cell"],
            "_sector":     1,
            "_event_type": "LOCATION_UPDATE",
            "_imei":       imei,
            "_imsi":       "404030111222333",
        })
        # MSISDN_C at window_start + 3 min
        tower_dump_2.append({
            "_msisdn":     msisdn_c,
            "_event_dt":   sc["tower_dump_2_window_start"] + timedelta(minutes=3),
            "_cell":       sc["tower_dump_2_cell"],
            "_sector":     2,
            "_event_type": "CALL_CONNECT",
            "_imei":       _rand_imei(self.rng),
            "_imsi":       "404030999888777",
        })
        # Control MSISDN_X also injected into dump 2
        tower_dump_2.append({
            "_msisdn":     self._control_msisdn_x,
            "_event_dt":   sc["tower_dump_2_window_start"] + timedelta(minutes=4),
            "_cell":       sc["tower_dump_2_cell"],
            "_sector":     3,
            "_event_type": "LOCATION_UPDATE",
            "_imei":       self.rng.choice(self._bg_imei_pool),
            "_imsi":       "404030000000001",
        })

        # --- Ping-pong sequences (5 sequences, 8-10 records each, innocent bystanders) ---
        ping_pong_records = self._generate_ping_pong_sequences()
        tower_dump_1.extend(ping_pong_records)

        return {
            "cdr_records":  cdr_records,
            "ipdr_records": ipdr_records,
            "tower_dump_1": tower_dump_1,
            "tower_dump_2": tower_dump_2,
        }

    def _generate_ping_pong_sequences(self) -> list[dict]:
        """Generate 5 ping-pong sequences of innocent bystander MSISDNs."""
        records = []
        for _ in range(5):
            msisdn = _rand_msisdn(self.rng)
            start_dt = _rand_datetime(
                self.rng,
                OPERATION_MIDNIGHT["tower_dump_1_window_start"] - timedelta(hours=1),
                OPERATION_MIDNIGHT["tower_dump_1_window_end"] + timedelta(hours=1),
            )
            sequence_len = self.rng.randint(8, 10)
            current_dt = start_dt
            cells = ["Cell_104", "Cell_105"]
            cell_idx = 0
            for _ in range(sequence_len):
                interval = self.rng.randint(60, 90)
                records.append({
                    "_msisdn":     msisdn,
                    "_event_dt":   current_dt,
                    "_cell":       cells[cell_idx % 2],
                    "_sector":     (cell_idx % 2) + 1,
                    "_event_type": "LOCATION_UPDATE",
                    "_imei":       self.rng.choice(self._bg_imei_pool),
                    "_imsi":       "404030" + str(self.rng.randint(10**9, 10**10 - 1)),
                })
                current_dt = current_dt + timedelta(seconds=interval)
                cell_idx += 1
        return records

    # ------------------------------------------------------------------ #
    # Data quality defect injection                                        #
    # ------------------------------------------------------------------ #

    def _inject_data_quality_defects(
        self,
        records: list[dict],
        defect_rate_dupe: float = 0.02,
        defect_rate_blank: float = 0.01,
        field_map: str = "cdr",
    ) -> list[dict]:
        """
        Inject deliberate defects into background records.
        Operates on the internal _-prefixed canonical keys.
        """
        if not records:
            return records

        mutated: list[dict] = []

        # Determine field names based on record type
        if field_map == "cdr":
            ts_field  = "_start_dt"
            party_field = "_a_party"
        elif field_map == "ipdr":
            ts_field  = "_session_start"
            party_field = "_subscriber"
        else:  # tower
            ts_field  = "_event_dt"
            party_field = "_msisdn"

        total = len(records)
        blank_count = max(1, int(total * defect_rate_blank))
        blank_indices = set(self.rng.sample(range(total), min(blank_count, total)))

        for i, rec in enumerate(records):
            r = dict(rec)  # shallow copy so we don't mutate planted records

            # Timestamp format variation (applied to all)
            if ts_field in r and isinstance(r[ts_field], datetime):
                r[ts_field] = _timestamp_variant(self.rng, r[ts_field])

            # Malformed timestamp (0.5%)
            if ts_field in r and self.rng.random() < 0.005:
                r[ts_field] = self.rng.choice(["N/A", "--", "0000-00-00"])

            # Phone prefix variant
            if party_field in r and isinstance(r[party_field], str):
                r[party_field] = _phone_prefix_variants(self.rng, r[party_field])

            # Blank mandatory field
            if i in blank_indices:
                r[party_field] = ""

            mutated.append(r)

        # Duplicate rows: select 2% and append verbatim
        dupe_count = max(1, int(total * defect_rate_dupe))
        dupe_indices = self.rng.sample(range(total), min(dupe_count, total))
        for idx in dupe_indices:
            mutated.append(dict(mutated[idx]))

        return mutated

    # ------------------------------------------------------------------ #
    # Format A — Jio-style CSV                                             #
    # ------------------------------------------------------------------ #

    def _write_format_a_jio_csv(
        self,
        cdr_records: list[dict],
        ipdr_records: list[dict],
        tower_records: list[dict],
        output_dir: pathlib.Path,
    ) -> dict[str, str]:
        paths: dict[str, str] = {}

        # -- CDR --
        cdr_path = output_dir / "format_a_jio_cdr.csv"
        with open(cdr_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow([
                "JIO_MSISDN_A", "JIO_MSISDN_B", "CALL_TYPE", "CALL_START_TIME",
                "DURATION_SECS", "IMEI", "IMSI", "FIRST_CGI", "LAST_CGI",
            ])
            for r in cdr_records:
                writer.writerow([
                    r.get("_a_party", ""),
                    r.get("_b_party", ""),
                    r.get("_call_type", ""),
                    r.get("_start_dt", ""),
                    r.get("_duration", ""),
                    r.get("_imei", ""),
                    r.get("_imsi", ""),
                    r.get("_first_cell", ""),
                    r.get("_last_cell", ""),
                ])
        paths["format_a_jio_cdr"] = str(cdr_path)

        # -- IPDR --
        ipdr_path = output_dir / "format_a_jio_ipdr.csv"
        with open(ipdr_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow([
                "JIO_SUBSCRIBER_ID", "SESSION_START", "SESSION_END",
                "SRC_IP", "SRC_PORT", "DEST_IP", "DEST_PORT",
                "PROTO", "UP_BYTES", "DOWN_BYTES", "IMEI",
            ])
            for r in ipdr_records:
                writer.writerow([
                    r.get("_subscriber", ""),
                    r.get("_session_start", ""),
                    r.get("_session_end", ""),
                    r.get("_src_ip", ""),
                    r.get("_src_port", ""),
                    r.get("_dst_ip", ""),
                    r.get("_dst_port", ""),
                    r.get("_proto", ""),
                    r.get("_up_bytes", ""),
                    r.get("_dn_bytes", ""),
                    r.get("_imei", ""),
                ])
        paths["format_a_jio_ipdr"] = str(ipdr_path)

        # -- Tower Dump --
        tower_path = output_dir / "format_a_jio_tower.csv"
        with open(tower_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow([
                "JIO_MSISDN", "EVENT_TIME", "CGI", "SECTOR", "EVENT_TYPE",
            ])
            for r in tower_records:
                writer.writerow([
                    r.get("_msisdn", ""),
                    r.get("_event_dt", ""),
                    r.get("_cell", ""),
                    r.get("_sector", ""),
                    r.get("_event_type", ""),
                ])
        paths["format_a_jio_tower"] = str(tower_path)

        return paths

    # ------------------------------------------------------------------ #
    # Format B — Airtel-style XLSX with 6 preamble rows                   #
    # ------------------------------------------------------------------ #

    def _write_format_b_airtel_xlsx(
        self,
        cdr_records: list[dict],
        ipdr_records: list[dict],
        tower_records: list[dict],
        output_dir: pathlib.Path,
    ) -> dict[str, str]:
        paths: dict[str, str] = {}
        generated_on = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        preamble = [
            ["Circle: Delhi"],
            ["Generated By: Airtel Network Ops"],
            [f"Generated On: {generated_on}"],
            ["Reference: AIRTEL-CDR-REF-2024"],
            ["Classification: Restricted"],
            [],  # blank row
        ]
        header_fill = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)

        def _apply_header_style(ws, header_row_num: int, num_cols: int) -> None:
            for col in range(1, num_cols + 1):
                cell = ws.cell(row=header_row_num, column=col)
                cell.fill = header_fill
                cell.font = header_font

        def _write_sheet(wb, sheet_name: str, preamble_rows: list, header: list, data: list[list]) -> None:
            ws = wb.create_sheet(title=sheet_name)
            for row in preamble_rows:
                ws.append(row)
            ws.append(header)
            _apply_header_style(ws, len(preamble_rows) + 1, len(header))
            for row in data:
                ws.append(row)

        # -- CDR XLSX --
        wb_cdr = openpyxl.Workbook()
        wb_cdr.remove(wb_cdr.active)  # remove default sheet
        cdr_header = [
            "CALLING_NUMBER", "CALLED_NUMBER", "CALL_TYPE", "START_DATETIME",
            "DURATION", "DEVICE_IMEI", "SUBSCRIBER_IMSI", "FIRST_CELL_ID", "LAST_CELL_ID",
        ]
        cdr_data = [
            [
                r.get("_a_party", ""), r.get("_b_party", ""), r.get("_call_type", ""),
                str(r.get("_start_dt", "")), r.get("_duration", ""), r.get("_imei", ""),
                r.get("_imsi", ""), r.get("_first_cell", ""), r.get("_last_cell", ""),
            ]
            for r in cdr_records
        ]
        _write_sheet(wb_cdr, "CDR_DATA", preamble, cdr_header, cdr_data)
        cdr_path = output_dir / "format_b_airtel_cdr.xlsx"
        wb_cdr.save(str(cdr_path))
        paths["format_b_airtel_cdr"] = str(cdr_path)

        # -- IPDR XLSX --
        wb_ipdr = openpyxl.Workbook()
        wb_ipdr.remove(wb_ipdr.active)
        ipdr_header = [
            "SUBSCRIBER_MSISDN", "SESSION_BEGIN", "SESSION_END", "PUBLIC_IP",
            "PORT_NUM", "DEST_IP_ADDR", "DEST_PORT", "PROTOCOL", "BYTES_UL", "BYTES_DL",
        ]
        ipdr_data = [
            [
                r.get("_subscriber", ""), str(r.get("_session_start", "")), str(r.get("_session_end", "")),
                r.get("_src_ip", ""), r.get("_src_port", ""), r.get("_dst_ip", ""),
                r.get("_dst_port", ""), r.get("_proto", ""), r.get("_up_bytes", ""), r.get("_dn_bytes", ""),
            ]
            for r in ipdr_records
        ]
        _write_sheet(wb_ipdr, "IPDR_DATA", preamble, ipdr_header, ipdr_data)
        ipdr_path = output_dir / "format_b_airtel_ipdr.xlsx"
        wb_ipdr.save(str(ipdr_path))
        paths["format_b_airtel_ipdr"] = str(ipdr_path)

        # -- Tower XLSX --
        wb_tower = openpyxl.Workbook()
        wb_tower.remove(wb_tower.active)
        tower_header = ["MSISDN", "RECORD_TIME", "CELL_CGI", "AZIMUTH_SECTOR", "RECORD_TYPE"]
        tower_data = [
            [
                r.get("_msisdn", ""), str(r.get("_event_dt", "")), r.get("_cell", ""),
                r.get("_sector", ""), r.get("_event_type", ""),
            ]
            for r in tower_records
        ]
        _write_sheet(wb_tower, "TOWER_DUMP", preamble, tower_header, tower_data)
        tower_path = output_dir / "format_b_airtel_tower.xlsx"
        wb_tower.save(str(tower_path))
        paths["format_b_airtel_tower"] = str(tower_path)

        return paths

    # ------------------------------------------------------------------ #
    # Format C — Vi/BSNL pipe-delimited CSV                               #
    # ------------------------------------------------------------------ #

    def _write_format_c_vi_bsnl_pipe_csv(
        self,
        cdr_records: list[dict],
        ipdr_records: list[dict],
        tower_records: list[dict],
        output_dir: pathlib.Path,
    ) -> dict[str, str]:
        paths: dict[str, str] = {}

        # -- CDR --
        cdr_path = output_dir / "format_c_vi_bsnl_cdr.csv"
        with open(cdr_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh, delimiter="|")
            writer.writerow([
                "A_PARTY", "B_PARTY", "DIRECTION", "TIMESTAMP", "DURATION_SEC",
                "HANDSET_IMEI", "SUBSCRIBER_IMSI", "TOWER_CGI_A", "TOWER_CGI_B",
            ])
            for r in cdr_records:
                # derive DIRECTION from call type
                call_type = r.get("_call_type", "VOICE_MOC")
                direction = "MO" if "MO" in call_type else "MT"
                writer.writerow([
                    r.get("_a_party", ""),
                    r.get("_b_party", ""),
                    direction,
                    r.get("_start_dt", ""),
                    r.get("_duration", ""),
                    r.get("_imei", ""),
                    r.get("_imsi", ""),
                    r.get("_first_cell", ""),
                    r.get("_last_cell", ""),
                ])
        paths["format_c_vi_bsnl_cdr"] = str(cdr_path)

        # -- IPDR --
        ipdr_path = output_dir / "format_c_vi_bsnl_ipdr.csv"
        with open(ipdr_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh, delimiter="|")
            writer.writerow([
                "SUB_ID", "IMSI", "IMEI", "SRC_PUBLIC_IP", "SOURCE_PORT",
                "DST_IP", "DST_PORT", "L4_PROTO", "TX_BYTES", "RX_BYTES",
                "SESSION_TS_START", "SESSION_TS_END", "TOWER_CGI",
            ])
            for r in ipdr_records:
                writer.writerow([
                    r.get("_subscriber", ""),
                    "",  # IMSI not stored in IPDR internal record
                    r.get("_imei", ""),
                    r.get("_src_ip", ""),
                    r.get("_src_port", ""),
                    r.get("_dst_ip", ""),
                    r.get("_dst_port", ""),
                    r.get("_proto", ""),
                    r.get("_up_bytes", ""),
                    r.get("_dn_bytes", ""),
                    r.get("_session_start", ""),
                    r.get("_session_end", ""),
                    "",  # tower CGI not always present in IPDR
                ])
        paths["format_c_vi_bsnl_ipdr"] = str(ipdr_path)

        # -- Tower --
        tower_path = output_dir / "format_c_vi_bsnl_tower.csv"
        with open(tower_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh, delimiter="|")
            writer.writerow([
                "SUBSCRIBER", "IMEI", "IMSI", "TS", "CGI", "SECTOR_ID", "EVT_TYPE",
            ])
            for r in tower_records:
                writer.writerow([
                    r.get("_msisdn", ""),
                    r.get("_imei", ""),
                    r.get("_imsi", ""),
                    r.get("_event_dt", ""),
                    r.get("_cell", ""),
                    r.get("_sector", ""),
                    r.get("_event_type", ""),
                ])
        paths["format_c_vi_bsnl_tower"] = str(tower_path)

        return paths

    # ------------------------------------------------------------------ #
    # Progress summary                                                     #
    # ------------------------------------------------------------------ #

    def _print_summary(
        self,
        paths: dict[str, str],
        cdr: list[dict],
        ipdr: list[dict],
        tower1: list[dict],
        tower2: list[dict],
    ) -> None:
        print("\n" + "=" * 60)
        print("TRACE-TEL Synthetic Dataset Generation Complete")
        print("=" * 60)
        print(f"  CDR records   : {len(cdr):>8,}")
        print(f"  IPDR records  : {len(ipdr):>8,}")
        print(f"  Tower Dump 1  : {len(tower1):>8,}")
        print(f"  Tower Dump 2  : {len(tower2):>8,}")
        print(f"  Total records : {len(cdr)+len(ipdr)+len(tower1)+len(tower2):>8,}")
        print()
        print("Output files:")
        for key, path in sorted(paths.items()):
            try:
                size_kb = os.path.getsize(path) / 1024
                print(f"  [{key}]")
                print(f"    {path}")
                print(f"    Size: {size_kb:,.1f} KB")
            except FileNotFoundError:
                print(f"  [{key}] — FILE NOT FOUND: {path}")
        print("=" * 60)
        print()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="TRACE-TEL Synthetic Forensic Dataset Generator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python generate_synthetic_case.py
  python generate_synthetic_case.py --volume small --seed 123
  python generate_synthetic_case.py --volume large --output-dir /tmp/trace_data
        """,
    )
    parser.add_argument(
        "--volume",
        choices=["small", "medium", "large"],
        default="medium",
        help="Dataset size (default: medium)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for reproducibility (default: 42)",
    )
    parser.add_argument(
        "--output-dir",
        default=str(pathlib.Path(__file__).parent.parent / "data" / "synthetic"),
        help="Output directory for generated files (default: ../data/synthetic)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    gen = SyntheticCaseGenerator(
        volume=args.volume,
        seed=args.seed,
        output_dir=args.output_dir,
    )
    result = gen.generate()
    if not result:
        print("ERROR: No files were generated.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
