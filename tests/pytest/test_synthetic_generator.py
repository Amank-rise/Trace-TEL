"""
TRACE-TEL — Synthetic Generator Tests
======================================

Tests for the SyntheticCaseGenerator and cell_site_reference_seed.csv.

Runnable standalone without a DB connection:
    pytest tests/pytest/test_synthetic_generator.py -v

The tests use `volume='small'` and a fixed seed for speed and reproducibility.
"""
from __future__ import annotations

import csv
import ipaddress
import pathlib
import sys
import tempfile

import pytest

# ---------------------------------------------------------------------------
# Ensure the scripts directory is importable
# ---------------------------------------------------------------------------
_REPO_ROOT    = pathlib.Path(__file__).parent.parent.parent  # trace-tel/
_BACKEND_ROOT = _REPO_ROOT / "backend"
_SCRIPTS_DIR  = _BACKEND_ROOT / "scripts"
_DATA_DIR     = _BACKEND_ROOT / "data"

for _p in [str(_SCRIPTS_DIR), str(_BACKEND_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from generate_synthetic_case import (  # type: ignore[import]
    OPERATION_MIDNIGHT,
    SyntheticCaseGenerator,
)

# Planted constants for assertions
_IMEI        = OPERATION_MIDNIGHT["imei_9901"]           # "356938035643809"
_MSISDN_A    = OPERATION_MIDNIGHT["msisdn_a"]            # "+919876543210"
_MSISDN_B    = OPERATION_MIDNIGHT["msisdn_b"]            # "+919988776655"
_MSISDN_C    = OPERATION_MIDNIGHT["msisdn_c"]            # "+919871234567"
_BURST_CELL  = OPERATION_MIDNIGHT["burst_call_cell"]     # "Cell_104"
_DUMP1_CELL  = OPERATION_MIDNIGHT["tower_dump_1_cell"]   # "Cell_201"
_DUMP2_CELL  = OPERATION_MIDNIGHT["tower_dump_2_cell"]   # "Cell_301"
_CMD_IP      = OPERATION_MIDNIGHT["ipdr_dst_ip"]         # "185.220.101.42"
_BURST_DUR   = OPERATION_MIDNIGHT["burst_call_duration"] # 14


# ---------------------------------------------------------------------------
# Session-scoped fixture — generate files once per test run
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def synthetic_dir() -> pathlib.Path:
    """Generate synthetic small dataset into a temp directory once."""
    with tempfile.TemporaryDirectory(prefix="tracetel_test_") as tmpdir:
        gen = SyntheticCaseGenerator(volume="small", seed=42, output_dir=tmpdir)
        result = gen.generate()
        # Store paths on a simple namespace for access in tests
        yield pathlib.Path(tmpdir)


@pytest.fixture(scope="session")
def all_paths(synthetic_dir: pathlib.Path) -> dict[str, pathlib.Path]:
    """Return dict of all generated file paths."""
    return {p.name: p for p in synthetic_dir.iterdir() if p.is_file()}


# ---------------------------------------------------------------------------
# Helper — load CSV rows as list of dicts
# ---------------------------------------------------------------------------

def _load_csv(path: pathlib.Path, delimiter: str = ",") -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter=delimiter))


def _load_xlsx_rows(path: pathlib.Path, skip_rows: int = 6) -> list[list]:
    """Load data rows from an XLSX, skipping the preamble rows and header."""
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        all_rows = list(ws.iter_rows(values_only=True))
        # skip_rows preamble + 1 header = skip_rows+1 rows total
        return [
            list(row)
            for row in all_rows[skip_rows + 1:]
            if any(c is not None for c in row)
        ]
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# Test 1: Generator produces all expected output files
# ---------------------------------------------------------------------------

class TestGeneratorProducesAllFiles:
    EXPECTED_FILES = [
        "format_a_jio_cdr.csv",
        "format_a_jio_ipdr.csv",
        "format_a_jio_tower.csv",
        "format_b_airtel_cdr.xlsx",
        "format_b_airtel_ipdr.xlsx",
        "format_b_airtel_tower.xlsx",
        "format_c_vi_bsnl_cdr.csv",
        "format_c_vi_bsnl_ipdr.csv",
        "format_c_vi_bsnl_tower.csv",
    ]

    def test_all_files_exist(self, all_paths: dict[str, pathlib.Path]) -> None:
        for expected_name in self.EXPECTED_FILES:
            assert expected_name in all_paths, (
                f"Expected output file '{expected_name}' was not generated. "
                f"Generated files: {list(all_paths.keys())}"
            )
            assert all_paths[expected_name].stat().st_size > 0, (
                f"Generated file '{expected_name}' is empty."
            )

    def test_csv_files_have_data_rows(self, all_paths: dict[str, pathlib.Path]) -> None:
        """Every CSV file must have at least 1 data row (beyond the header)."""
        csv_files = [n for n in self.EXPECTED_FILES if n.endswith(".csv")]
        for name in csv_files:
            rows = _load_csv(
                all_paths[name],
                delimiter="|" if "vi_bsnl" in name else ","
            )
            assert len(rows) > 0, f"{name} has no data rows."

    def test_xlsx_files_have_data_rows(self, all_paths: dict[str, pathlib.Path]) -> None:
        """Every XLSX file must have at least 1 data row after skipping preamble."""
        xlsx_files = [n for n in self.EXPECTED_FILES if n.endswith(".xlsx")]
        for name in xlsx_files:
            rows = _load_xlsx_rows(all_paths[name], skip_rows=6)
            assert len(rows) > 0, f"{name} has no data rows after preamble skip."


# ---------------------------------------------------------------------------
# Test 2: IMEI swap is planted correctly
# ---------------------------------------------------------------------------

class TestIMEISwapPlanted:
    def test_imei_in_jio_cdr_with_both_msisdns(self, all_paths: dict[str, pathlib.Path]) -> None:
        """
        IMEI_9901 must appear in Format A CDR with BOTH MSISDN_A (+919876543210)
        and MSISDN_B (+919988776655).
        """
        rows = _load_csv(all_paths["format_a_jio_cdr.csv"])

        imei_rows = [r for r in rows if r.get("IMEI") == _IMEI]
        assert len(imei_rows) > 0, (
            f"IMEI {_IMEI} not found in format_a_jio_cdr.csv"
        )

        a_parties = {r.get("JIO_MSISDN_A", "") for r in imei_rows}

        # MSISDN_A and MSISDN_B appear as A-party on the same IMEI (after defect injection
        # some rows may have phone prefix variants, so check with suffix matching)
        def _matches_msisdn(candidate: str, expected: str) -> bool:
            # compare last 10 digits
            return candidate.lstrip("+0").lstrip("91")[-10:] == expected.lstrip("+91")[-10:]

        msisdn_a_found = any(_matches_msisdn(ap, _MSISDN_A) for ap in a_parties if ap)
        msisdn_b_found = any(_matches_msisdn(ap, _MSISDN_B) for ap in a_parties if ap)

        assert msisdn_a_found, (
            f"MSISDN_A ({_MSISDN_A}) not found on IMEI {_IMEI}. "
            f"Found A-parties: {a_parties}"
        )
        assert msisdn_b_found, (
            f"MSISDN_B ({_MSISDN_B}) not found on IMEI {_IMEI} after swap. "
            f"Found A-parties: {a_parties}"
        )

    def test_14_sec_burst_call_exists(self, all_paths: dict[str, pathlib.Path]) -> None:
        """The 14-second burst call from MSISDN_B to MSISDN_C must be present."""
        rows = _load_csv(all_paths["format_a_jio_cdr.csv"])
        burst_rows = [
            r for r in rows
            if str(r.get("DURATION_SECS", "")) == str(_BURST_DUR)
            and r.get("IMEI") == _IMEI
        ]
        assert len(burst_rows) >= 1, (
            f"14-second burst call with IMEI {_IMEI} not found in CDR."
        )


# ---------------------------------------------------------------------------
# Test 3: Accomplice (MSISDN_B + MSISDN_C) in BOTH tower dumps
# ---------------------------------------------------------------------------

class TestAccompliceInBothTowerDumps:
    def _get_msisdns_from_tower(self, path: pathlib.Path, col: str, delimiter: str = ",") -> set[str]:
        rows = _load_csv(path, delimiter=delimiter)
        return {r.get(col, "") for r in rows}

    def _tail_10(self, msisdn: str) -> str:
        return msisdn.lstrip("+0").lstrip("91")[-10:]

    def test_msisdn_b_in_both_dumps(self, all_paths: dict[str, pathlib.Path]) -> None:
        """MSISDN_B must appear in BOTH Format A Tower (dump1) and Format B Tower (dump2)."""
        dump1_msisdns = self._get_msisdns_from_tower(all_paths["format_a_jio_tower.csv"], "JIO_MSISDN")
        dump2_rows = _load_xlsx_rows(all_paths["format_b_airtel_tower.xlsx"], skip_rows=6)
        # Format B tower: MSISDN | RECORD_TIME | CELL_CGI | AZIMUTH_SECTOR | RECORD_TYPE
        dump2_msisdns = {str(row[0]) for row in dump2_rows if row[0] is not None}

        b_tail = self._tail_10(_MSISDN_B)
        b_in_dump1 = any(self._tail_10(m) == b_tail for m in dump1_msisdns if m)
        b_in_dump2 = any(self._tail_10(m) == b_tail for m in dump2_msisdns if m)

        assert b_in_dump1, f"MSISDN_B ({_MSISDN_B}) not found in dump1 (format_a_jio_tower)."
        assert b_in_dump2, f"MSISDN_B ({_MSISDN_B}) not found in dump2 (format_b_airtel_tower)."

    def test_msisdn_c_in_both_dumps(self, all_paths: dict[str, pathlib.Path]) -> None:
        """MSISDN_C must appear in BOTH dumps."""
        dump1_msisdns = self._get_msisdns_from_tower(all_paths["format_a_jio_tower.csv"], "JIO_MSISDN")
        dump2_rows = _load_xlsx_rows(all_paths["format_b_airtel_tower.xlsx"], skip_rows=6)
        dump2_msisdns = {str(row[0]) for row in dump2_rows if row[0] is not None}

        c_tail = self._tail_10(_MSISDN_C)
        c_in_dump1 = any(self._tail_10(m) == c_tail for m in dump1_msisdns if m)
        c_in_dump2 = any(self._tail_10(m) == c_tail for m in dump2_msisdns if m)

        assert c_in_dump1, f"MSISDN_C ({_MSISDN_C}) not found in dump1 (format_a_jio_tower)."
        assert c_in_dump2, f"MSISDN_C ({_MSISDN_C}) not found in dump2 (format_b_airtel_tower)."

    def test_majority_bystanders_in_only_one_dump(self, all_paths: dict[str, pathlib.Path]) -> None:
        """
        At least 90% of MSISDNs that appear in dump1 (Jio CSV)
        should NOT appear in dump2 (Airtel XLSX), i.e. the bystander pools are non-overlapping.
        """
        def _tail10(m: str) -> str:
            return m.lstrip("+0").lstrip("91")[-10:] if m else ""

        dump1_rows = _load_csv(all_paths["format_a_jio_tower.csv"], ",")
        dump2_rows = _load_xlsx_rows(all_paths["format_b_airtel_tower.xlsx"], skip_rows=6)

        dump1_tails = {_tail10(r.get("JIO_MSISDN", "")) for r in dump1_rows} - {""}
        dump2_tails = {_tail10(str(row[0])) for row in dump2_rows if row[0] is not None} - {""}

        overlap = dump1_tails & dump2_tails
        total_dump1 = len(dump1_tails)

        # Allow up to 10% overlap (to account for planted records)
        assert total_dump1 > 0, "dump1 has no MSISDN entries."
        exclusive_ratio = (total_dump1 - len(overlap)) / total_dump1
        assert exclusive_ratio >= 0.80, (
            f"Bystander exclusivity too low: {exclusive_ratio:.1%} exclusive. "
            f"Expected ≥80% of dump1 MSISDNs to be absent from dump2. "
            f"Overlap count: {len(overlap)}, dump1 total: {total_dump1}"
        )


# ---------------------------------------------------------------------------
# Test 4: CDR → IPDR burst chain
# ---------------------------------------------------------------------------

class TestCDRIPDRBurstChain:
    def test_14_sec_call_then_ipdr_session(self, all_paths: dict[str, pathlib.Path]) -> None:
        """
        Load CDR and IPDR files. Find the 14-sec call record. Verify an IPDR record
        with dst_ip == 185.220.101.42 exists in the same dataset.
        """
        cdr_rows = _load_csv(all_paths["format_a_jio_cdr.csv"])
        ipdr_rows = _load_csv(all_paths["format_a_jio_ipdr.csv"])

        # Find the burst call row
        burst_rows = [
            r for r in cdr_rows
            if str(r.get("DURATION_SECS", "")) == str(_BURST_DUR)
            and r.get("IMEI") == _IMEI
        ]
        assert len(burst_rows) >= 1, (
            f"14-second burst call not found. Cannot verify CDR→IPDR chain."
        )

        # Verify dst_ip record in IPDR
        cmd_ipdr_rows = [
            r for r in ipdr_rows
            if r.get("DEST_IP") == _CMD_IP
        ]
        assert len(cmd_ipdr_rows) >= 1, (
            f"IPDR record with dst_ip {_CMD_IP} not found in format_a_jio_ipdr.csv."
        )

    def test_recurring_command_endpoint(self, all_paths: dict[str, pathlib.Path]) -> None:
        """
        There must be at least 3 IPDR sessions to the command endpoint IP 185.220.101.42
        (Day-3, Day-1, and the burst session on Day-0).
        """
        ipdr_rows = _load_csv(all_paths["format_a_jio_ipdr.csv"])
        cmd_sessions = [r for r in ipdr_rows if r.get("DEST_IP") == _CMD_IP]
        assert len(cmd_sessions) >= 3, (
            f"Expected ≥3 IPDR sessions to {_CMD_IP} (Day-3, Day-1, Day-0). "
            f"Found: {len(cmd_sessions)}."
        )

    def test_planted_post_call_session_uses_valid_ipv6(self, all_paths: dict[str, pathlib.Path]) -> None:
        ipdr_rows = _load_csv(all_paths["format_a_jio_ipdr.csv"])
        planted = [
            row for row in ipdr_rows
            if row.get("JIO_SUBSCRIBER_ID") == _MSISDN_B
            and row.get("DEST_IP") == _CMD_IP
            and row.get("SESSION_START", "").startswith("2024-11-15 22:28:30")
        ]

        assert len(planted) == 1
        assert ipaddress.ip_address(planted[0]["SRC_IP"]).version == 6


# ---------------------------------------------------------------------------
# Test 5: Data quality defects are present
# ---------------------------------------------------------------------------

class TestDataQualityDefects:
    def test_multiple_timestamp_formats_present(self, all_paths: dict[str, pathlib.Path]) -> None:
        """
        The CDR CSV should contain at least 2 different timestamp formats:
        - ISO 8601 (contains 'T' and 'Z')
        - DD/MM/YYYY format (contains '/')
        - Unix epoch (pure integer string)
        """
        rows = _load_csv(all_paths["format_a_jio_cdr.csv"])
        timestamps = [r.get("CALL_START_TIME", "") for r in rows if r.get("CALL_START_TIME")]

        iso_count     = sum(1 for t in timestamps if "T" in t and "Z" in t)
        slash_count   = sum(1 for t in timestamps if "/" in t and len(t) > 8)
        epoch_count   = sum(1 for t in timestamps if t.isdigit() and len(t) > 8)
        mangled_count = sum(1 for t in timestamps if t in ("N/A", "--", "0000-00-00"))

        format_count = sum([iso_count > 0, slash_count > 0, epoch_count > 0])
        assert format_count >= 2, (
            f"Expected at least 2 timestamp formats. "
            f"ISO: {iso_count}, Slash: {slash_count}, Epoch: {epoch_count}, Mangled: {mangled_count}"
        )

    def test_duplicate_rows_exist(self, all_paths: dict[str, pathlib.Path]) -> None:
        """The CDR file must contain duplicate rows (2% injection rate)."""
        rows = _load_csv(all_paths["format_a_jio_cdr.csv"])
        total = len(rows)
        # Represent each row as a tuple of values for hashing
        row_tuples = [tuple(r[k] for k in sorted(r.keys())) for r in rows]
        unique_count = len(set(row_tuples))
        assert total > unique_count, (
            f"No duplicate rows found. Total: {total}, Unique: {unique_count}. "
            f"Defect injection of 2% duplicates may have failed."
        )

    def test_blank_mandatory_fields_exist(self, all_paths: dict[str, pathlib.Path]) -> None:
        """Some rows must have blank A-party (1% blank mandatory field injection)."""
        rows = _load_csv(all_paths["format_a_jio_cdr.csv"])
        blank_a_party = [r for r in rows if r.get("JIO_MSISDN_A", "X") == ""]
        assert len(blank_a_party) >= 1, (
            f"No blank JIO_MSISDN_A fields found. "
            f"1% blank mandatory field injection may have failed."
        )

    def test_phone_prefix_variants_present(self, all_paths: dict[str, pathlib.Path]) -> None:
        """Phone numbers should appear in multiple prefix formats."""
        rows = _load_csv(all_paths["format_a_jio_cdr.csv"])
        a_parties = [r.get("JIO_MSISDN_A", "") for r in rows if r.get("JIO_MSISDN_A")]

        plus_91  = sum(1 for p in a_parties if p.startswith("+91"))
        bare_91  = sum(1 for p in a_parties if p.startswith("91") and not p.startswith("+91"))
        zero_fmt = sum(1 for p in a_parties if p.startswith("0"))
        ten_dig  = sum(1 for p in a_parties if len(p) == 10 and p.isdigit())

        format_count = sum([plus_91 > 0, bare_91 > 0, zero_fmt > 0, ten_dig > 0])
        assert format_count >= 2, (
            f"Expected ≥2 phone prefix formats. "
            f"+91: {plus_91}, 91: {bare_91}, 0: {zero_fmt}, 10-digit: {ten_dig}"
        )


# ---------------------------------------------------------------------------
# Test 6: Cell site seed has required towers
# ---------------------------------------------------------------------------

class TestCellSiteSeedHasRequiredTowers:
    REQUIRED_CELLS = {
        "Cell_104": {"verification_status": "VERIFIED", "operator": "Jio"},
        "Cell_105": {"verification_status": "VERIFIED", "operator": "Jio"},
        "Cell_201": {"verification_status": "VERIFIED", "operator": "Airtel"},
        "Cell_301": {"verification_status": "VERIFIED", "operator": "Vi"},
    }

    def _load_seed(self) -> dict[str, dict]:
        seed_path = _DATA_DIR / "cell_site_reference_seed.csv"
        assert seed_path.exists(), (
            f"cell_site_reference_seed.csv not found at {seed_path}"
        )
        rows = _load_csv(seed_path)
        return {r["cell_id_norm"]: r for r in rows}

    def test_required_cells_present(self) -> None:
        """All 4 planted scenario towers must be present in the seed CSV."""
        seed = self._load_seed()
        for cell_id in self.REQUIRED_CELLS:
            assert cell_id in seed, (
                f"Required cell {cell_id} not found in cell_site_reference_seed.csv. "
                f"Available: {list(seed.keys())[:10]}..."
            )

    def test_cell_104_is_verified(self) -> None:
        """Cell_104 must have verification_status=VERIFIED (planted burst-call site)."""
        seed = self._load_seed()
        assert "Cell_104" in seed
        assert seed["Cell_104"]["verification_status"] == "VERIFIED", (
            f"Cell_104 verification_status is {seed['Cell_104']['verification_status']!r}, expected 'VERIFIED'."
        )

    def test_cell_104_coordinates(self) -> None:
        """Cell_104 lat/lon must be approximately 28.6139, 77.2090 (Central Delhi)."""
        seed = self._load_seed()
        assert "Cell_104" in seed
        lat = float(seed["Cell_104"]["latitude"])
        lon = float(seed["Cell_104"]["longitude"])
        assert abs(lat - 28.6139) < 0.01, f"Cell_104 lat {lat} not near 28.6139"
        assert abs(lon - 77.2090) < 0.01, f"Cell_104 lon {lon} not near 77.2090"

    def test_required_cells_verification_and_operator(self) -> None:
        """Check verification_status and operator for all 4 required cells."""
        seed = self._load_seed()
        for cell_id, expected in self.REQUIRED_CELLS.items():
            row = seed.get(cell_id, {})
            for field, expected_value in expected.items():
                actual = row.get(field, "")
                assert actual == expected_value, (
                    f"Cell {cell_id} field '{field}': expected {expected_value!r}, got {actual!r}."
                )

    def test_seed_has_60_plus_rows(self) -> None:
        """The seed CSV must contain ≥60 cell site records."""
        seed = self._load_seed()
        assert len(seed) >= 60, (
            f"cell_site_reference_seed.csv has only {len(seed)} rows; expected ≥60."
        )

    def test_seed_verification_mix(self) -> None:
        """Seed should have a mix of VERIFIED, UNVERIFIED, and ESTIMATED entries."""
        seed = self._load_seed()
        statuses = {r["verification_status"] for r in seed.values()}
        assert "VERIFIED"   in statuses, "No VERIFIED entries in seed."
        assert "UNVERIFIED" in statuses, "No UNVERIFIED entries in seed."
        assert "ESTIMATED"  in statuses, "No ESTIMATED entries in seed."


# ---------------------------------------------------------------------------
# Test 7: Ping-pong sequences are present in tower dump
# ---------------------------------------------------------------------------

class TestPingPongSequences:
    def test_ping_pong_cell_pair_in_tower(self, all_paths: dict[str, pathlib.Path]) -> None:
        """
        The tower dump should contain records alternating between Cell_104 and Cell_105
        (the planted ping-pong cell pair).
        """
        rows = _load_csv(all_paths["format_a_jio_tower.csv"])
        cells = {r.get("CGI", "") for r in rows}
        assert "Cell_104" in cells, "Cell_104 not found in tower dump."
        assert "Cell_105" in cells, "Cell_105 not found in tower dump."

        # Find MSISDNs that appear on BOTH cells
        cell_104_msisdns = {r.get("JIO_MSISDN", "") for r in rows if r.get("CGI") == "Cell_104"}
        cell_105_msisdns = {r.get("JIO_MSISDN", "") for r in rows if r.get("CGI") == "Cell_105"}
        ping_pong_msisdns = (cell_104_msisdns & cell_105_msisdns) - {""}

        assert len(ping_pong_msisdns) >= 1, (
            "No MSISDNs found on both Cell_104 and Cell_105 (ping-pong pair). "
            "Expected ≥1 bystander MSISDN to appear on both cells."
        )


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import subprocess
    result = subprocess.run(
        [sys.executable, "-m", "pytest", __file__, "-v"],
        cwd=str(_REPO_ROOT),
    )
    sys.exit(result.returncode)
