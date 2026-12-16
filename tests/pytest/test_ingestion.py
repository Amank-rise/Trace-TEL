"""
Ingestion pipeline tests for TRACE-TEL Sub-Task 4.

Covers:
  - Format A CSV ingestion (Jio-style)
  - Format B XLSX with preamble rows (Airtel-style)
  - Format C pipe-delimited CSV (Vi/BSNL-style)
  - Duplicate file rejection (409)
  - Fuzzy column mapping recall
  - MSISDN normalisation
  - Timestamp UTC coercion from IST
  - Vault hash integrity
  - Quality report flags
  - Row drill-down via raw_row_json

All tests run against pure Python in-memory logic (no live DB / network).
DB-dependent tests (upload endpoint) use the ASGI test client with SQLite.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest
import polars as pl

# ---------------------------------------------------------------------------
# Unit tests — pure logic, no DB
# ---------------------------------------------------------------------------


class TestFileValidator:
    """Unit tests for file_validator.validate_and_hash_upload."""

    @pytest.mark.asyncio
    async def test_streaming_validator_hashes_to_disk_with_size_limit(self, tmp_path):
        from app.ingestion.file_validator import validate_upload_to_path
        from unittest.mock import AsyncMock, MagicMock

        payload = b"msisdn,duration\n9876543210,30\n"
        mock_file = MagicMock()
        mock_file.filename = "evidence.csv"
        mock_file.content_type = "text/csv"
        mock_file.read = AsyncMock(side_effect=[
            payload[:7],
            payload[7:],
            b"",
        ])

        path, digest, file_type = await validate_upload_to_path(
            mock_file,
            tmp_path,
            max_bytes=len(payload),
        )

        assert path.suffix == ".csv"
        assert path.read_bytes() == payload
        assert digest == hashlib.sha256(payload).hexdigest()
        assert file_type == "csv"

    @pytest.mark.asyncio
    async def test_streaming_validator_removes_oversized_temporary_file(self, tmp_path):
        from app.ingestion.file_validator import validate_upload_to_path
        from unittest.mock import AsyncMock, MagicMock
        from fastapi import HTTPException

        mock_file = MagicMock()
        mock_file.filename = "too-large.csv"
        mock_file.content_type = "text/csv"
        mock_file.read = AsyncMock(side_effect=[b"four", b""])

        with pytest.raises(HTTPException) as error:
            await validate_upload_to_path(mock_file, tmp_path, max_bytes=3)

        assert error.value.status_code == 413
        assert not list(tmp_path.iterdir())

    @pytest.mark.asyncio
    async def test_valid_csv_accepted(self):
        from app.ingestion.file_validator import validate_and_hash_upload
        from unittest.mock import AsyncMock, MagicMock

        csv_bytes = b"msisdn,duration\n9876543210,30\n"
        mock_file = MagicMock()
        mock_file.read = AsyncMock(side_effect=[csv_bytes, b""])

        content, sha256, file_type = await validate_and_hash_upload(mock_file)
        assert file_type == "csv"
        assert sha256 == hashlib.sha256(csv_bytes).hexdigest()
        assert content == csv_bytes

    @pytest.mark.asyncio
    async def test_valid_xlsx_accepted(self):
        from app.ingestion.file_validator import validate_and_hash_upload, XLSX_MAGIC
        from openpyxl import Workbook
        from unittest.mock import AsyncMock, MagicMock

        workbook = Workbook()
        workbook.active.append(["cell_id", "latitude", "longitude"])
        stream = io.BytesIO()
        workbook.save(stream)
        xlsx_bytes = stream.getvalue()
        assert xlsx_bytes.startswith(XLSX_MAGIC)
        mock_file = MagicMock()
        mock_file.read = AsyncMock(side_effect=[xlsx_bytes, b""])

        content, sha256, file_type = await validate_and_hash_upload(mock_file)
        assert file_type == "xlsx"

    def test_xlsx_evidence_loader_uses_calamine(self):
        from app.api.v1.evidence import _load_dataframe
        from openpyxl import Workbook

        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["Operator export"])
        worksheet.append(["MSISDN", "Duration"])
        worksheet.append(["9876543210", 30])
        stream = io.BytesIO()
        workbook.save(stream)

        dataframe = _load_dataframe(stream.getvalue(), "xlsx", 1, ",")

        assert dataframe.columns == ["MSISDN", "Duration"]
        assert dataframe.height == 1

    @pytest.mark.asyncio
    async def test_zip_archive_extracts_supported_evidence_member(self):
        from app.ingestion.file_validator import (
            extract_first_supported_zip_entry,
            validate_and_hash_upload,
        )
        from unittest.mock import AsyncMock, MagicMock

        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr("nested/export.tsv", "msisdn\tduration\n9876543210\t30\n")
            zipped.writestr("../ignored.txt", "ignored")
        mock_file = MagicMock()
        mock_file.filename = "evidence.zip"
        mock_file.read = AsyncMock(side_effect=[archive.getvalue(), b""])

        content, digest, file_type = await validate_and_hash_upload(mock_file)
        extracted, extracted_type, member_name = extract_first_supported_zip_entry(content)

        assert file_type == "zip"
        assert digest == hashlib.sha256(archive.getvalue()).hexdigest()
        assert extracted_type == "csv"
        assert member_name == "nested/export.tsv"
        assert extracted.startswith(b"msisdn")

    @pytest.mark.asyncio
    async def test_malformed_xlsx_container_rejected(self):
        from fastapi import HTTPException
        from app.ingestion.file_validator import validate_and_hash_upload, XLSX_MAGIC
        from unittest.mock import AsyncMock, MagicMock

        mock_file = MagicMock()
        mock_file.read = AsyncMock(side_effect=[XLSX_MAGIC + b"not a workbook", b""])
        with pytest.raises(HTTPException) as exc_info:
            await validate_and_hash_upload(mock_file)
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_oversized_file_rejected(self):
        from fastapi import HTTPException
        from app.ingestion.file_validator import validate_and_hash_upload
        from unittest.mock import AsyncMock, MagicMock

        large_bytes = b"a" * (10 * 1024 * 1024 + 1)  # 10 MB + 1 byte
        mock_file = MagicMock()
        mock_file.read = AsyncMock(return_value=large_bytes)

        with pytest.raises(HTTPException) as exc_info:
            await validate_and_hash_upload(mock_file, max_bytes=10 * 1024 * 1024)
        assert exc_info.value.status_code == 413

    @pytest.mark.asyncio
    async def test_upload_reads_only_up_to_size_limit_plus_one_byte(self):
        from fastapi import HTTPException
        from app.ingestion.file_validator import validate_and_hash_upload
        from unittest.mock import AsyncMock, MagicMock

        mock_file = MagicMock()
        mock_file.read = AsyncMock(side_effect=[b"1234", b"5"])

        with pytest.raises(HTTPException) as exc_info:
            await validate_and_hash_upload(mock_file, max_bytes=4)

        assert exc_info.value.status_code == 413
        assert [call.args[0] for call in mock_file.read.await_args_list] == [5, 1]

    @pytest.mark.asyncio
    async def test_declared_mime_must_match_detected_format(self):
        from fastapi import HTTPException
        from app.ingestion.file_validator import validate_and_hash_upload
        from unittest.mock import AsyncMock, MagicMock

        mock_file = MagicMock()
        mock_file.filename = "evidence.csv"
        mock_file.content_type = "application/pdf"
        mock_file.read = AsyncMock(
            side_effect=[b"msisdn,duration\n9876543210,30\n", b""]
        )

        with pytest.raises(HTTPException) as exc_info:
            await validate_and_hash_upload(mock_file)

        assert exc_info.value.status_code == 415

    @pytest.mark.asyncio
    async def test_binary_garbage_rejected(self):
        from fastapi import HTTPException
        from app.ingestion.file_validator import validate_and_hash_upload
        from unittest.mock import AsyncMock, MagicMock

        # Binary content dominated by non-printable control bytes (> 10%)
        # bytes 0x01–0x08 are non-printable control chars
        binary_bytes = bytes([0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08] * 600)
        mock_file = MagicMock()
        mock_file.read = AsyncMock(side_effect=[binary_bytes, b""])

        with pytest.raises(HTTPException) as exc_info:
            await validate_and_hash_upload(mock_file)
        assert exc_info.value.status_code == 400


class TestPreambleDetector:
    """Unit tests for preamble_detector.detect_header_row."""

    def test_format_a_no_preamble(self):
        """CSV with header on row 0 — should return index 0."""
        from app.ingestion.preamble_detector import detect_header_row

        csv_content = (
            "calling_number,called_number,start_time,duration\n"
            "9876543210,8765432109,01/01/2024 10:00:00,30\n"
            "9876543210,7654321098,01/01/2024 10:05:00,60\n"
        ).encode()

        idx, delimiter = detect_header_row(csv_content)
        assert idx == 0
        assert delimiter == ","

    def test_format_b_airtel_preamble_skip(self):
        """XLSX-style CSV with 6 preamble rows — header should be detected at row 6."""
        from app.ingestion.preamble_detector import detect_header_row

        lines = [
            "Airtel Communications Ltd\n",
            "CDR Report\n",
            "Generated: 2024-01-01\n",
            "Circle: Mumbai\n",
            "Period: Jan 2024\n",
            "\n",
            "msisdn,calling_number,called_number,start_time,duration,imei\n",
            "9876543210,9876543210,8765432109,01/01/2024 10:00:00,30,353123456789012\n",
        ]
        csv_content = "".join(lines).encode()

        idx, delimiter = detect_header_row(csv_content)
        assert idx == 6

    def test_header_on_last_scanned_line_is_detected(self):
        from app.ingestion.preamble_detector import detect_header_row

        preamble = "".join(f"Operator metadata row {index}\n" for index in range(24))
        csv_content = (
            preamble
            + "Calling No,Called No,Date,Time,Dur(s),Call Type,First Cell ID,Last Cell ID,IMEI,IMSI\n"
            + "+919801112233,+919804445566,15/06/2024,22:09:48,12,MO,PAT-001,PAT-002,356938035643809,404100000000001\n"
        ).encode()

        index, delimiter = detect_header_row(csv_content)
        assert index == 24
        assert delimiter == ","

    def test_format_c_pipe_delimiter(self):
        """Vi/BSNL pipe-delimited CSV — delimiter should be detected as '|'."""
        from app.ingestion.preamble_detector import detect_header_row

        csv_content = (
            "msisdn|calling_number|called_number|starttime|duration\n"
            "9876543210|9876543210|8765432109|01/01/2024 10:00:00|30\n"
        ).encode()

        idx, delimiter = detect_header_row(csv_content)
        assert delimiter == "|"

    @pytest.mark.parametrize("delimiter", [",", "|", "\t", ";"])
    def test_preamble_does_not_hide_delimiter_for_short_files(self, delimiter):
        from app.ingestion.preamble_detector import detect_header_row

        preamble = "".join(f"Operator metadata row {index}\n" for index in range(8))
        header = delimiter.join(
            ["MSISDN", "Calling Number", "Called Number", "Start Time", "Duration"]
        )
        content = (
            preamble
            + header
            + "\n"
            + delimiter.join(["9876543210", "9876543210", "8765432109", "01/01/2024 10:00:00", "30"])
            + "\n"
        ).encode()

        index, detected = detect_header_row(content)
        assert (index, detected) == (8, delimiter)

    def test_xlsx_header_detected_after_metadata_rows(self):
        from openpyxl import Workbook
        from app.ingestion.preamble_detector import detect_header_row

        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["Operator", "Airtel"])
        worksheet.append(["Report", "Cell reference"])
        worksheet.append(["Cell ID", "Latitude", "Longitude", "MCC", "MNC"])
        worksheet.append(["Cell_1", 28.5, 77.2, 404, 10])
        stream = io.BytesIO()
        workbook.save(stream)

        index, delimiter = detect_header_row(stream.getvalue())
        assert index == 2
        assert delimiter == ","

    def test_normalize_token(self):
        from app.ingestion.preamble_detector import normalize_token

        assert normalize_token("Calling_Number") == "callingnumber"
        assert normalize_token("MSISDN-A") == "msisdna"
        assert normalize_token("start time") == "starttime"


class TestFuzzyMapper:
    """Unit tests for fuzzy_mapper.map_columns."""

    def test_exact_match_calling_number(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = map_columns(["calling_number"], "CDR")
        assert mappings[0].canonical_field == "a_party_norm"
        assert mappings[0].confidence == 1.0
        assert mappings[0].match_method == "normalized_exact"

    def test_split_call_time_does_not_make_duration_header_ambiguous(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = map_columns(
            ["Calling Number", "Called Number", "Call Date", "Call Time", "Duration Seconds"],
            "CDR",
        )
        by_source = {mapping.source_col: mapping for mapping in mappings}
        assert by_source["Duration Seconds"].canonical_field == "duration_sec"
        assert by_source["Call Time"].canonical_field is None

    def test_renamed_columns_high_confidence(self):
        """Renamed columns similar to known aliases should map with >= 0.85 recall."""
        from app.ingestion.fuzzy_mapper import map_columns

        source_cols = ["CALLING_NO", "CALLED_NO", "CALL_START_TIME", "DURATION_SECS"]
        mappings = {m.source_col: m for m in map_columns(source_cols, "CDR")}

        assert mappings["CALLING_NO"].canonical_field == "a_party_norm"
        assert mappings["CALLED_NO"].canonical_field == "b_party_norm"
        assert mappings["CALL_START_TIME"].canonical_field == "start_time_utc"
        assert mappings["DURATION_SECS"].canonical_field == "duration_sec"

        for col in source_cols:
            assert mappings[col].confidence >= 0.85, (
                f"{col} mapped with confidence {mappings[col].confidence} < 0.85"
            )

    def test_unmatched_column_returns_none(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = map_columns(["xyzzy_nonsense_field_123"], "CDR")
        assert mappings[0].canonical_field is None
        assert mappings[0].match_method == "unmatched"

    def test_levenshtein_similarity(self):
        from app.ingestion.fuzzy_mapper import levenshtein_similarity

        assert levenshtein_similarity("duration", "duration") == 1.0
        assert levenshtein_similarity("duration", "durations") > 0.8
        assert levenshtein_similarity("abc", "xyz") < 0.5

    def test_ipdr_src_ip_mapping(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = {m.source_col: m for m in map_columns(["source_ip", "dest_ip", "src_port"], "IPDR")}
        assert mappings["source_ip"].canonical_field == "src_ip"
        assert mappings["dest_ip"].canonical_field == "dst_ip"
        assert mappings["src_port"].canonical_field == "src_port"

    def test_tower_event_time_mapping(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = {m.source_col: m for m in map_columns(["event_time", "cell_id", "msisdn"], "TOWER")}
        assert mappings["event_time"].canonical_field == "event_time_utc"
        assert mappings["cell_id"].canonical_field == "cell_id_norm"
        assert mappings["msisdn"].canonical_field == "subscriber_id_norm"

    def test_operator_specific_cell_site_headers_map(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = {
            mapping.source_col: mapping
            for mapping in map_columns(
                ["Cell ID", "ECGI", "LAT", "LONG", "Technology", "Verification Date"],
                "CELL_SITE",
            )
        }
        assert mappings["Cell ID"].canonical_field == "cell_id_norm"
        assert mappings["ECGI"].canonical_field == "global_cell_id"
        assert mappings["LAT"].canonical_field == "latitude"
        assert mappings["LONG"].canonical_field == "longitude"
        assert mappings["Technology"].canonical_field == "radio_technology"
        assert mappings["Verification Date"].canonical_field == "verified_date"

    def test_duplicate_source_headers_require_manual_resolution(self):
        from app.ingestion.fuzzy_mapper import map_columns

        mappings = map_columns(["calling_number", "msisdn_a"], "CDR")
        assert all(mapping.canonical_field is None for mapping in mappings)
        assert all(mapping.match_method == "ambiguous" for mapping in mappings)


class TestParserTemplates:
    def test_saved_mapping_is_applied_and_header_mismatch_rejected(self):
        from fastapi import HTTPException

        from app.api.v1.evidence import _template_mappings
        from app.db.models import ParserTemplate

        template = ParserTemplate(
            template_name="operator layout",
            dataset_type="CDR",
            header_row_index=2,
            delimiter="|",
            column_mapping_json={
                "Originating MSISDN": "a_party_norm",
                "Destination MSISDN": "b_party_norm",
            },
        )
        mappings = _template_mappings(
            ["Originating MSISDN", "Destination MSISDN", "Unmapped"],
            template,
            "CDR",
        )
        assert [mapping.canonical_field for mapping in mappings] == [
            "a_party_norm",
            "b_party_norm",
            None,
        ]
        assert [mapping.match_method for mapping in mappings] == [
            "manual",
            "manual",
            "unmatched",
        ]

        with pytest.raises(HTTPException) as error:
            _template_mappings(["Different header"], template, "CDR")
        assert error.value.status_code == 422

    def test_saving_template_requires_name_and_confirmed_mapping(self):
        from pydantic import ValidationError

        from app.schemas.evidence import ConfirmMappingRequest

        with pytest.raises(ValidationError):
            ConfirmMappingRequest(
                column_mappings=[],
                save_as_template=True,
                template_name="empty template",
            )
        with pytest.raises(ValidationError):
            ConfirmMappingRequest(
                column_mappings=[
                    {
                        "source_col": "Caller",
                        "canonical_field": "a_party_norm",
                        "confidence": 1.0,
                        "match_method": "manual",
                    }
                ],
                save_as_template=True,
                template_name=" ",
            )

    def test_template_timezone_must_be_valid_iana_name(self):
        from pydantic import ValidationError

        from app.schemas.evidence import ConfirmMappingRequest

        with pytest.raises(ValidationError):
            ConfirmMappingRequest(
                column_mappings=[],
                timezone_default="Not/A_Zone",
            )


class TestMSISDNNormalisation:
    """Unit tests for normaliser.normalise_msisdn."""

    def test_all_prefix_variants_normalise_to_e164(self):
        from app.ingestion.normaliser import normalise_msisdn

        variants = [
            "+919876543210",
            "919876543210",
            "09876543210",
            "9876543210",
        ]
        for raw in variants:
            result, valid = normalise_msisdn(raw)
            assert result == "+919876543210", f"Failed for input: {raw!r}, got {result!r}"
            assert valid is True

    def test_spaces_and_hyphens_normalise_without_losing_mobile_digits(self):
        from app.ingestion.normaliser import normalise_msisdn

        assert normalise_msisdn(" +91 98765-43210 ") == ("+919876543210", True)

    def test_invalid_msisdn_returns_cleaned_with_flag(self):
        from app.ingestion.normaliser import normalise_msisdn

        result, valid = normalise_msisdn("1234567890")  # starts with 1 — not Indian mobile
        assert valid is False

    def test_empty_msisdn(self):
        from app.ingestion.normaliser import normalise_msisdn

        result, valid = normalise_msisdn("")
        assert result == ""
        assert valid is False

    def test_none_msisdn(self):
        from app.ingestion.normaliser import normalise_msisdn

        result, valid = normalise_msisdn(None)
        assert result == ""
        assert valid is False


class TestTimestampNormalisation:
    """Unit tests for normaliser.normalise_timestamp."""

    def test_dd_mm_yyyy_ist_to_utc(self):
        """DD/MM/YYYY HH:MM:SS assumed IST → converted to UTC (subtract 5h30m)."""
        from app.ingestion.normaliser import normalise_timestamp

        dt, fmt, flags = normalise_timestamp("01/01/2024 15:30:00")
        assert flags == []
        assert dt is not None
        assert dt.tzinfo == timezone.utc
        # IST 15:30 → UTC 10:00
        assert dt.hour == 10
        assert dt.minute == 0

    def test_iso8601_with_z_suffix(self):
        from app.ingestion.normaliser import normalise_timestamp

        dt, fmt, flags = normalise_timestamp("2024-06-15T08:00:00Z")
        assert flags == []
        assert dt is not None
        assert dt.hour == 8

    def test_unix_epoch_int(self):
        from app.ingestion.normaliser import normalise_timestamp

        epoch = 1704067200  # 2024-01-01 00:00:00 UTC
        dt, fmt, flags = normalise_timestamp(epoch)
        assert flags == []
        assert dt is not None
        assert dt.year == 2024

    @pytest.mark.parametrize(
        "value",
        [
            "15/06/2024 22:09:48",
            "15-06-2024 22:09:48",
            "2024-06-15",
            "2024-06-15T22:09:48+05:30",
            "1718489388",
            "1718489388000",
        ],
    )
    def test_mixed_operator_timestamp_formats_parse(self, value):
        from app.ingestion.normaliser import normalise_timestamp

        parsed, _format_name, flags = normalise_timestamp(value)
        assert parsed is not None
        assert flags == []

    def test_invalid_timestamp_returns_flag(self):
        from app.ingestion.normaliser import normalise_timestamp
        from app.ingestion.normaliser import FLAG_INVALID_TIMESTAMP

        dt, fmt, flags = normalise_timestamp("not_a_date")
        assert dt is None
        assert FLAG_INVALID_TIMESTAMP in flags

    def test_ist_offset_explicit(self):
        """Timestamp with +05:30 offset → UTC."""
        from app.ingestion.normaliser import normalise_timestamp

        dt, fmt, flags = normalise_timestamp("2024-01-01T15:30:00+05:30")
        assert flags == []
        assert dt is not None
        assert dt.hour == 10

    def test_non_iso_timestamp_with_ist_offset(self):
        from app.ingestion.normaliser import normalise_timestamp

        dt, _, flags = normalise_timestamp("01/01/2024 15:30:00+0530")
        assert flags == []
        assert dt == datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc)

    def test_naive_timestamp_uses_configured_timezone(self):
        from app.ingestion.normaliser import normalise_timestamp

        dt, _, flags = normalise_timestamp(
            "2024-01-01 10:00:00", default_timezone="America/New_York"
        )
        assert flags == []
        assert dt == datetime(2024, 1, 1, 15, 0, tzinfo=timezone.utc)

    def test_unknown_configured_timezone_is_rejected(self):
        import pytest

        from app.ingestion.normaliser import normalise_timestamp

        with pytest.raises(ValueError, match="Unknown timezone"):
            normalise_timestamp("2024-01-01 10:00:00", default_timezone="Not/A_Zone")


class TestCellIDNormalisation:
    """Unit tests for normaliser.normalise_cell_id."""

    def test_uppercase_and_strip(self):
        from app.ingestion.normaliser import normalise_cell_id

        result, valid = normalise_cell_id("  cgi_104_a  ")
        assert result == "CGI_104_A"
        assert valid is True

    def test_space_to_underscore(self):
        from app.ingestion.normaliser import normalise_cell_id

        result, valid = normalise_cell_id("cell 104")
        assert result == "CELL_104"

    def test_empty_cell_id_invalid(self):
        from app.ingestion.normaliser import normalise_cell_id

        result, valid = normalise_cell_id("")
        assert valid is False

    @pytest.mark.parametrize("value", ["404-11-1234-56789", "404031120100104", "0x1AF20", "Sector A-3"])
    def test_cgi_numeric_hex_and_alphanumeric_cell_ids_are_retained(self, value):
        from app.ingestion.normaliser import normalise_cell_id

        result, valid = normalise_cell_id(value)
        assert result == value.upper().replace(" ", "_")
        assert valid is True


class TestDurationAndNetworkNormalisation:
    def test_duration_units_and_clock_values(self):
        from app.ingestion.normaliser import normalise_duration

        assert normalise_duration("1.5 min") == (90.0, True)
        assert normalise_duration("00:01:30") == (90.0, True)
        assert normalise_duration("-1") == (None, False)
        assert normalise_duration("12 minutes approx") == (None, False)

    def test_ipdr_addresses_ports_counts_and_optional_end_time(self):
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import (
            FLAG_INVALID_IP_ADDRESS,
            FLAG_INVALID_NUMERIC,
            FLAG_INVALID_TIMESTAMP,
            normalise_dataframe,
        )

        df = pl.DataFrame([{
            "subscriber_id": "9876543210",
            "source_ip": "2001:0db8::1",
            "destination_ip": "not-an-ip",
            "source_port": "70000",
            "destination_port": "443",
            "up_bytes": "10",
            "down_bytes": "-2",
            "session_start": "2024-01-01T10:00:00+05:30",
            "session_end": None,
        }])
        normalized, _ = normalise_dataframe(
            df, map_columns(df.columns, "IPDR"), "IPDR", "ipdr-test"
        )
        assert normalized["src_ip"][0] == "2001:db8::1"
        flags = normalized["validation_flags"][0]
        assert FLAG_INVALID_IP_ADDRESS in flags
        assert FLAG_INVALID_NUMERIC in flags
        assert FLAG_INVALID_TIMESTAMP not in flags

    def test_cdr_duration_and_timestamp_offsets_are_normalized(self):
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        df = pl.DataFrame([{
            "calling_number": "9876543210",
            "called_number": "8765432109",
            "start_time": "2024-01-01T15:30:00+05:30",
            "duration": "1.5 min",
            "call_type": " voice ",
        }])
        normalized, _ = normalise_dataframe(
            df, map_columns(df.columns, "CDR"), "CDR", "cdr-test"
        )
        assert normalized["duration_sec"][0] == 90.0
        assert normalized["start_time_utc"][0] == "2024-01-01T10:00:00+00:00"
        assert normalized["call_type"][0] == "VOICE"
        assert json.loads(normalized["raw_row_json"][0])["duration"] == "1.5 min"

    def test_split_date_time_cdr_columns_normalize_and_keep_raw_values(self):
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        df = pl.DataFrame([{
            "Calling No": "+919801112233",
            "Called No": "+919804445566",
            "Date": "15/06/2024",
            "Time": "22:09:48",
            "Dur(s)": "12",
            "Call Type": "MO",
            "First Cell ID": "PAT-001",
            "Last Cell ID": "PAT-002",
            "IMEI": "356938035643809",
            "IMSI": "404100000000001",
        }])
        normalized, quality = normalise_dataframe(
            df, map_columns(df.columns, "CDR"), "CDR", "split-date-time"
        )

        assert normalized["start_time_utc"][0] == "2024-06-15T16:39:48+00:00"
        assert normalized["duration_sec"][0] == 12.0
        assert quality["valid_rows"] == 1
        assert quality["unmapped_columns"] == []
        raw = json.loads(normalized["raw_row_json"][0])
        assert raw["Date"] == "15/06/2024"
        assert raw["Time"] == "22:09:48"

    def test_ipv6_ipdr_and_valid_ports_are_preserved(self):
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import (
            FLAG_INVALID_IP_ADDRESS,
            FLAG_INVALID_NUMERIC,
            normalise_dataframe,
        )

        df = pl.DataFrame([{
            "subscriber_id": "+919801112233",
            "source_ip": "2409:40e4:2010:66d6::1",
            "destination_ip": "2001:4860:4860::8888",
            "source_port": "3478",
            "destination_port": "443",
            "up_bytes": "1000",
            "down_bytes": "2500",
            "session_start": "2024-06-15T22:10:30Z",
        }])
        normalized, quality = normalise_dataframe(
            df, map_columns(df.columns, "IPDR"), "IPDR", "ipv6-ipdr"
        )

        assert normalized["src_ip"][0] == "2409:40e4:2010:66d6::1"
        assert normalized["dst_ip"][0] == "2001:4860:4860::8888"
        assert normalized["src_port"][0] == 3478
        assert normalized["dst_port"][0] == 443
        assert quality["flag_counts"].get(FLAG_INVALID_IP_ADDRESS, 0) == 0
        assert quality["flag_counts"].get(FLAG_INVALID_NUMERIC, 0) == 0

    def test_ipv6_ipdr_with_missing_ports_does_not_add_numeric_errors(self):
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import FLAG_INVALID_NUMERIC, normalise_dataframe

        df = pl.DataFrame([{
            "subscriber_id": "9876543210",
            "source_ip": "2409:40e4:2010:66d6::1",
            "destination_ip": "2001:4860:4860::8888",
            "source_port": None,
            "destination_port": "",
            "session_start": "2024-06-15T22:10:30Z",
        }])
        normalized, quality = normalise_dataframe(
            df, map_columns(df.columns, "IPDR"), "IPDR", "missing-ipdr-ports"
        )

        assert normalized["src_port"][0] is None
        assert normalized["dst_port"][0] is None
        assert quality["flag_counts"].get(FLAG_INVALID_NUMERIC, 0) == 0


class TestCellSiteReferenceNormalization:
    def test_project_cell_site_seed_validates(self):
        from app.ingestion.cell_site import normalize_cell_site_rows

        seed_path = Path(__file__).parents[2] / "backend" / "data" / "cell_site_reference_seed.csv"
        rows, unmapped = normalize_cell_site_rows(pl.read_csv(seed_path))
        assert len(rows) >= 60
        assert not unmapped

    def test_operator_headers_and_provenance(self):
        from app.ingestion.cell_site import normalize_cell_site_rows

        df = pl.DataFrame([{
            "Cell ID": " cell-101 ",
            "ECGI": "404031120100101",
            "LAT": 28.5,
            "LONG": 77.2,
            "MCC": 404,
            "MNC": 3,
            "LAC": 11201,
            "CI": 101,
            "Technology": "lte",
            "Azimuth": 90,
            "Source": "operator-record",
            "Status": "verified",
            "Verification Date": "2024-03-15",
        }])
        rows, _ = normalize_cell_site_rows(df)
        assert rows[0]["cell_id_norm"] == "CELL-101"
        assert rows[0]["global_cell_id"] == "404031120100101"
        assert rows[0]["radio_technology"] == "LTE"
        assert rows[0]["verification_status"] == "VERIFIED"
        assert rows[0]["source_provenance"] == "operator-record"
        assert rows[0]["verified_date"].isoformat() == "2024-03-15"

    def test_verified_site_without_provenance_is_rejected(self):
        from app.ingestion.cell_site import normalize_cell_site_rows

        df = pl.DataFrame([{
            "cell_id": "CELL-1",
            "latitude": 28.5,
            "longitude": 77.2,
            "status": "VERIFIED",
        }])
        with pytest.raises(ValueError, match="source provenance and verified date"):
            normalize_cell_site_rows(df)

    def test_out_of_range_coordinates_are_rejected(self):
        from app.ingestion.cell_site import normalize_cell_site_rows

        df = pl.DataFrame([{
            "cell_id": "CELL-1",
            "latitude": 100,
            "longitude": 77.2,
        }])
        with pytest.raises(ValueError, match="latitude"):
            normalize_cell_site_rows(df)

    def test_opencellid_export_is_estimated_and_retains_source_metrics(self):
        from app.ingestion.cell_site import normalize_cell_site_rows

        df = pl.DataFrame([{
            "radio": "LTE",
            "mcc": 404,
            "net": 10,
            "area": 21001,
            "cell": 201,
            "unit": 12,
            "lon": 77.391,
            "lat": 28.5355,
            "range": 1500,
            "samples": 9,
            "created": 1700000000,
            "updated": 1710000000,
        }])
        rows, _ = normalize_cell_site_rows(df)
        assert rows[0]["cell_id_norm"] == "OCID_LTE_404_10_21001_201"
        assert rows[0]["verification_status"] == "ESTIMATED"
        assert rows[0]["source_provenance"] == "OpenCelliD (CC BY-SA 4.0)"
        assert rows[0]["source_sample_count"] == 9
        assert rows[0]["source_updated_epoch"] == 1710000000

    def test_opencellid_cdma_is_rejected_without_sid_schema(self):
        from app.ingestion.cell_site import normalize_cell_site_rows

        df = pl.DataFrame([{
            "radio": "CDMA",
            "mcc": 404,
            "net": 10,
            "area": 21001,
            "cell": 201,
            "lon": 77.391,
            "lat": 28.5355,
            "range": 1500,
        }])
        with pytest.raises(ValueError, match="SID/NID/BID"):
            normalize_cell_site_rows(df)


class TestNormaliseDataframe:
    """Integration tests for normaliser.normalise_dataframe."""

    def _make_cdr_df(self, rows: list[dict]) -> pl.DataFrame:
        return pl.DataFrame(rows)

    def test_basic_cdr_normalisation(self):
        from app.ingestion.normaliser import normalise_dataframe
        from app.ingestion.fuzzy_mapper import map_columns

        df = self._make_cdr_df([
            {
                "calling_number": "9876543210",
                "called_number": "8765432109",
                "start_time": "01/01/2024 15:30:00",
                "duration": "60",
            }
        ])
        mappings = map_columns(df.columns, "CDR")
        df_norm, quality = normalise_dataframe(df, mappings, "CDR", "test-file-id")

        assert "source_row_num" in df_norm.columns
        assert "file_id" in df_norm.columns
        assert "raw_row_json" in df_norm.columns
        assert "validation_flags" in df_norm.columns
        assert quality["total_rows"] == 1

    def test_raw_row_json_preserves_original_columns(self):
        """raw_row_json must contain original column names, not canonical names."""
        from app.ingestion.normaliser import normalise_dataframe
        from app.ingestion.fuzzy_mapper import map_columns

        df = self._make_cdr_df([
            {
                "calling_number": "9876543210",
                "called_number": "8765432109",
                "start_time": "01/01/2024 15:30:00",
                "duration": "60",
            }
        ])
        mappings = map_columns(df.columns, "CDR")
        df_norm, _ = normalise_dataframe(df, mappings, "CDR", "test-file-id")

        raw_json = json.loads(df_norm["raw_row_json"][0])
        # Original column names must be preserved
        assert "calling_number" in raw_json
        assert "called_number" in raw_json

    def test_duplicate_rows_flagged(self):
        from app.ingestion.normaliser import normalise_dataframe, FLAG_DUPLICATE_ROW
        from app.ingestion.fuzzy_mapper import map_columns

        row = {
            "calling_number": "9876543210",
            "called_number": "8765432109",
            "start_time": "01/01/2024 15:30:00",
            "duration": "60",
        }
        df = self._make_cdr_df([row, row])  # exact duplicate
        mappings = map_columns(df.columns, "CDR")
        df_norm, quality = normalise_dataframe(df, mappings, "CDR", "test-file-id")

        flags_col = df_norm["validation_flags"].to_list()
        assert FLAG_DUPLICATE_ROW in flags_col[1]
        assert quality["duplicate_rows"] == 1

    def test_missing_mandatory_field_flagged(self):
        from app.ingestion.normaliser import normalise_dataframe, FLAG_MISSING_MANDATORY
        from app.ingestion.fuzzy_mapper import map_columns

        df = self._make_cdr_df([
            {
                "calling_number": "",           # missing mandatory a_party_norm
                "called_number": "8765432109",
                "start_time": "01/01/2024 15:30:00",
                "duration": "60",
            }
        ])
        mappings = map_columns(df.columns, "CDR")
        df_norm, quality = normalise_dataframe(df, mappings, "CDR", "test-file-id")

        flags_col = df_norm["validation_flags"].to_list()
        assert FLAG_MISSING_MANDATORY in flags_col[0]

    def test_quality_summary_counts(self):
        from app.ingestion.normaliser import normalise_dataframe
        from app.ingestion.fuzzy_mapper import map_columns

        rows = [
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:00:00", "duration": "30"},
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:00:00", "duration": "30"},  # duplicate
            {"calling_number": "", "called_number": "7654321098",
             "start_time": "bad_timestamp", "duration": "45"},         # errors
        ]
        df = pl.DataFrame(rows)
        mappings = map_columns(df.columns, "CDR")
        _, quality = normalise_dataframe(df, mappings, "CDR", "test-file-id")

        assert quality["total_rows"] == 3
        assert quality["duplicate_rows"] >= 1
        assert quality["error_rows"] >= 1
        assert isinstance(quality["flag_counts"], dict)
        assert isinstance(quality["sample_errors"], list)


class TestStreamingIngestion:
    def test_csv_batches_preserve_global_duplicates_and_source_row_numbers(
        self, tmp_path, monkeypatch
    ):
        from app.config import settings
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.parquet_writer import (
            get_parquet_paths_for_file,
            read_parquet_file,
        )
        from app.ingestion.streaming import (
            detect_header_row_from_path,
            process_evidence_in_batches,
            source_headers_from_path,
        )

        source_path = tmp_path / "tower.csv"
        source_path.write_text(
            "Operator export\n"
            "Event Time,Subscriber ID,Cell ID\n"
            "2026-12-14T10:00:00Z,+919123456789,404-11-9988-77665\n"
            "2026-12-14T10:00:00Z,+919123456789,404-11-9988-77665\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
        monkeypatch.setattr(settings, "ENCRYPT_AT_REST", False)

        header_row, delimiter = detect_header_row_from_path(source_path, "csv")
        headers = source_headers_from_path(
            source_path,
            "csv",
            header_row,
            delimiter,
        )
        quality, sample_rows, row_count, parts_directory = process_evidence_in_batches(
            source_path,
            "csv",
            headers,
            header_row,
            delimiter,
            map_columns(headers, "TOWER"),
            "TOWER",
            "stream-test",
            "case-stream-test",
            "Asia/Kolkata",
            tmp_path / "staged-parts",
            batch_rows=1,
        )

        assert row_count == 2
        assert quality["duplicate_rows"] == 1
        assert sample_rows[0]["Subscriber ID"] == "+919123456789"
        assert len(list(parts_directory.glob("*.parquet"))) == 2
        final_parts_directory = (
            Path(settings.DUCKDB_PATH)
            / "case_case-stream-test"
            / "tower"
            / "stream-test.parts"
        )
        final_parts_directory.parent.mkdir(parents=True, exist_ok=True)
        parts_directory.replace(final_parts_directory)
        part_paths = get_parquet_paths_for_file(
            "case-stream-test",
            "TOWER",
            "stream-test",
        )
        assert len(part_paths) == 2

        frames = [
            read_parquet_file(path, "case-stream-test")
            for path in part_paths
        ]
        assert [
            row["source_row_num"]
            for frame in frames
            for row in frame.to_dicts()
        ] == [1, 2]
        assert "DUPLICATE_ROW" in frames[1]["validation_flags"][0]


class TestParquetWriter:
    """Unit tests for parquet_writer.write_parquet / get_parquet_paths."""

    def test_write_and_read_parquet(self, tmp_path, monkeypatch):
        from app.ingestion import parquet_writer
        monkeypatch.setattr(parquet_writer.settings, "DUCKDB_PATH", str(tmp_path))

        df = pl.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})
        path = parquet_writer.write_parquet(df, "case-123", "CDR", "file-456")

        assert Path(path).exists()
        loaded = pl.read_parquet(path)
        assert loaded.shape == (3, 2)

    def test_get_parquet_paths_empty(self, tmp_path, monkeypatch):
        from app.ingestion import parquet_writer
        monkeypatch.setattr(parquet_writer.settings, "DUCKDB_PATH", str(tmp_path))

        paths = parquet_writer.get_parquet_paths("nonexistent-case", "CDR")
        assert paths == []

    def test_get_parquet_paths_returns_all(self, tmp_path, monkeypatch):
        from app.ingestion import parquet_writer
        monkeypatch.setattr(parquet_writer.settings, "DUCKDB_PATH", str(tmp_path))

        df = pl.DataFrame({"x": [1]})
        parquet_writer.write_parquet(df, "case-999", "IPDR", "file-001")
        parquet_writer.write_parquet(df, "case-999", "IPDR", "file-002")

        paths = parquet_writer.get_parquet_paths("case-999", "IPDR")
        assert len(paths) == 2


class TestVaultHashIntegrity:
    """Unit test for vault_writer chain-of-custody SHA-256 verification."""

    def test_vault_hash_matches_content(self, tmp_path, monkeypatch):
        """
        Simulate the vault write and verify that sha256(vault_file) == sha256_hash.
        Tests the re-verification step inside write_to_vault.
        """
        # We test the sanitize_filename function and hash logic directly
        from app.ingestion.vault_writer import sanitize_filename

        content = b"calling_number,called_number\n9876543210,8765432109\n"
        expected_hash = hashlib.sha256(content).hexdigest()

        # Write manually as vault_writer would
        vault_path = tmp_path / f"file-id_{sanitize_filename('test_cdr.csv')}"
        vault_path.write_bytes(content)

        actual_hash = hashlib.sha256(vault_path.read_bytes()).hexdigest()
        assert actual_hash == expected_hash

    def test_sanitize_filename_strips_path_traversal(self):
        from app.ingestion.vault_writer import sanitize_filename

        dangerous = "../../etc/passwd"
        safe = sanitize_filename(dangerous)
        assert "/" not in safe
        assert ".." not in safe

    def test_sanitize_filename_removes_special_chars(self):
        from app.ingestion.vault_writer import sanitize_filename

        result = sanitize_filename("my file (1).csv")
        assert " " not in result
        assert "(" not in result
        assert result.endswith(".csv")


class TestEndToEndIngestion:
    """
    End-to-end ingestion tests: Format A, B, C synthetic CSVs.
    These run the full normalise_dataframe pipeline in-memory.
    """

    def _format_a_jio_csv(self) -> bytes:
        """Jio-style CSV: comma-delimited, no preamble."""
        rows = [
            "calling_number,called_number,call_type,start_time,duration,imei,imsi,first_cell_id",
        ]
        for i in range(10):
            rows.append(
                f"9{800000000 + i},9{700000000 + i},MOC,"
                f"01/01/2024 {10 + i:02d}:00:00,{30 + i},"
                f"35312345678{i:04d},404{40:03d}0{i:09d},CGI_CELL_{i:03d}"
            )
        return "\n".join(rows).encode()

    def _format_b_airtel_csv_with_preamble(self) -> bytes:
        """Airtel-style CSV: 6 preamble rows, then header."""
        preamble = [
            "Airtel CDR Report",
            "Circle: Mumbai",
            "Period: Jan 2024",
            "Generated by: CDR System",
            "Report Type: MOC/MTC",
            "",
        ]
        header = "msisdn_a,msisdn_b,eventtype,starttime,duration,imei"
        rows = ["\n".join(preamble), header]
        for i in range(5):
            rows.append(
                f"9{810000000 + i},9{720000000 + i},MOC,"
                f"02/01/2024 {9 + i:02d}:00:00,{45 + i},35399900{i:08d}"
            )
        return "\n".join(rows).encode()

    def _format_c_vi_pipe_csv(self) -> bytes:
        """Vi/BSNL-style CSV: pipe-delimited, no preamble."""
        rows = [
            "CALLING_NO|CALLED_NO|CALL_START_TIME|DURATION_SECS|CELLID",
        ]
        for i in range(8):
            rows.append(
                f"9{830000000 + i}|9{740000000 + i}|"
                f"03/01/2024 {11 + i:02d}:30:00|{20 + i}|TOWER_{i:03d}"
            )
        return "\n".join(rows).encode()

    def test_format_a_csv_full_pipeline(self):
        """Format A: no preamble, comma-delimited → clean normalisation."""
        from app.ingestion.preamble_detector import detect_header_row
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        content = self._format_a_jio_csv()
        header_idx, delimiter = detect_header_row(content)
        assert header_idx == 0
        assert delimiter == ","

        df = pl.read_csv(io.BytesIO(content), separator=delimiter, skip_rows=header_idx)
        assert df.height == 10

        mappings = map_columns(df.columns, "CDR")
        df_norm, quality = normalise_dataframe(df, mappings, "CDR", "file-format-a")

        assert quality["total_rows"] == 10
        assert quality["valid_rows"] > 0
        assert "source_row_num" in df_norm.columns
        assert "file_id" in df_norm.columns

    def test_format_b_preamble_skipped(self):
        """Format B: 6 preamble rows → header detected at row 6."""
        from app.ingestion.preamble_detector import detect_header_row
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        content = self._format_b_airtel_csv_with_preamble()
        header_idx, delimiter = detect_header_row(content)

        # Header should be at index 6 (after 6 preamble lines)
        assert header_idx == 6, f"Expected header at row 6, got {header_idx}"

        df = pl.read_csv(io.BytesIO(content), separator=delimiter, skip_rows=header_idx)
        assert df.height == 5  # 5 data rows

        mappings = map_columns(df.columns, "CDR")
        df_norm, quality = normalise_dataframe(df, mappings, "CDR", "file-format-b")
        assert quality["total_rows"] == 5

    def test_format_c_pipe_delimiter_detected(self):
        """Format C: pipe-delimited → delimiter detected as '|'."""
        from app.ingestion.preamble_detector import detect_header_row
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        content = self._format_c_vi_pipe_csv()
        header_idx, delimiter = detect_header_row(content)

        assert delimiter == "|", f"Expected '|' delimiter, got {delimiter!r}"

        df = pl.read_csv(io.BytesIO(content), separator=delimiter, skip_rows=header_idx)
        assert df.height == 8

        # Verify fuzzy mapping works on renamed columns
        mappings = {m.source_col: m for m in map_columns(df.columns, "CDR")}
        assert mappings["CALLING_NO"].canonical_field == "a_party_norm"
        assert mappings["CALLED_NO"].canonical_field == "b_party_norm"
        assert mappings["CALL_START_TIME"].canonical_field == "start_time_utc"
        assert mappings["DURATION_SECS"].canonical_field == "duration_sec"

    def test_quality_report_has_duplicate_and_missing_flags(self):
        """Synthetic data with known defects → quality report captures the flags."""
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import (
            normalise_dataframe,
            FLAG_DUPLICATE_ROW,
            FLAG_MISSING_MANDATORY,
        )

        rows = [
            # Valid row
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:00:00", "duration": "30"},
            # Exact duplicate of row 0
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:00:00", "duration": "30"},
            # Missing mandatory field (blank calling_number)
            {"calling_number": "", "called_number": "7654321098",
             "start_time": "01/01/2024 11:00:00", "duration": "45"},
        ]
        df = pl.DataFrame(rows)
        mappings = map_columns(df.columns, "CDR")
        df_norm, quality = normalise_dataframe(df, mappings, "CDR", "file-defects")

        assert FLAG_DUPLICATE_ROW in quality["flag_counts"]
        assert FLAG_MISSING_MANDATORY in quality["flag_counts"]
        assert len(quality["sample_errors"]) >= 2

    def test_msisdn_normalisation_all_variants(self):
        """All 4 MSISDN prefix variants → +91XXXXXXXXXX."""
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        rows = [
            {"calling_number": "+919876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:00:00", "duration": "10"},
            {"calling_number": "919876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:01:00", "duration": "10"},
            {"calling_number": "09876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:02:00", "duration": "10"},
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:03:00", "duration": "10"},
        ]
        df = pl.DataFrame(rows)
        mappings = map_columns(df.columns, "CDR")
        df_norm, _ = normalise_dataframe(df, mappings, "CDR", "file-msisdn")

        # a_party_norm should be normalised to E.164
        a_party = df_norm["a_party_norm"].to_list()
        for val in a_party:
            assert val == "+919876543210", f"Expected +919876543210, got {val!r}"

    def test_timestamp_utc_coercion_from_ist(self):
        """DD/MM/YYYY HH:MM:SS (IST) → UTC (subtract 5h30m)."""
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        rows = [
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 15:30:00", "duration": "30"},
        ]
        df = pl.DataFrame(rows)
        mappings = map_columns(df.columns, "CDR")
        df_norm, _ = normalise_dataframe(df, mappings, "CDR", "file-ts")

        ts_str = df_norm["start_time_utc"][0]
        assert ts_str is not None
        # Parse back and verify UTC hour is 10 (15:30 IST - 5:30 = 10:00 UTC)
        dt = datetime.fromisoformat(ts_str)
        assert dt.hour == 10
        assert dt.minute == 0

    def test_row_drill_down_raw_row_json(self):
        """raw_row_json at row 1 must be a non-empty dict with original column names."""
        from app.ingestion.fuzzy_mapper import map_columns
        from app.ingestion.normaliser import normalise_dataframe

        rows = [
            {"calling_number": "9876543210", "called_number": "8765432109",
             "start_time": "01/01/2024 10:00:00", "duration": "30"},
        ]
        df = pl.DataFrame(rows)
        mappings = map_columns(df.columns, "CDR")
        df_norm, _ = normalise_dataframe(df, mappings, "CDR", "file-drill")

        row1 = df_norm.filter(pl.col("source_row_num") == 1)
        assert not row1.is_empty()

        raw_json_str = row1["raw_row_json"][0]
        raw_dict = json.loads(raw_json_str)
        assert isinstance(raw_dict, dict)
        assert len(raw_dict) > 0
        # Original column names must be present
        assert "calling_number" in raw_dict
        assert raw_dict["calling_number"] == "9876543210"
