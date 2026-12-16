"""Bounded-memory readers and normalization for large evidence uploads."""
from __future__ import annotations

import csv
import io
import math
import shutil
import sqlite3
import tempfile
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Iterator

import polars as pl
from fastapi import HTTPException
from openpyxl import load_workbook

from app.ingestion.file_validator import XLSX_MAGIC
from app.ingestion.fuzzy_mapper import ColumnMapping
from app.ingestion.normaliser import normalise_dataframe
from app.ingestion.parquet_writer import write_parquet_part
from app.ingestion.preamble_detector import (
    TELECOM_TOKENS,
    detect_header_row,
    normalize_token,
)

STREAM_BATCH_ROWS = 10_000
MAX_LEGACY_XLS_BYTES = 8 * 1024 * 1024
_HEADER_SAMPLE_BYTES = 2 * 1024 * 1024


def file_type_for_path(path: str | Path, original_filename: str) -> str:
    if original_filename.lower().endswith(".zip"):
        return "zip"
    with Path(path).open("rb") as source:
        magic = source.read(4)
    if magic == XLSX_MAGIC:
        return "xlsx"
    if magic == b"\xD0\xCF\x11\xE0":
        return "xls"
    return "csv"


def detect_header_row_from_path(
    path: str | Path,
    file_type: str,
) -> tuple[int, str]:
    path = Path(path)
    if file_type == "xlsx":
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            best_index = 0
            best_score = -1
            for index, row in enumerate(
                worksheet.iter_rows(max_row=30, values_only=True)
            ):
                score = sum(
                    1
                    for value in row
                    if value is not None
                    and normalize_token(str(value).strip()) in TELECOM_TOKENS
                )
                if score > best_score:
                    best_index = index
                    best_score = score
            return best_index, ","
        finally:
            workbook.close()

    if file_type == "xls":
        _ensure_legacy_xls_size(path)
        return detect_header_row(path.read_bytes())

    with path.open("rb") as source:
        sample = source.read(_HEADER_SAMPLE_BYTES)
    return detect_header_row(sample)


def source_headers_from_path(
    path: str | Path,
    file_type: str,
    header_row_index: int,
    delimiter: str,
) -> list[str]:
    path = Path(path)
    if file_type == "xlsx":
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            row = next(
                worksheet.iter_rows(
                    min_row=header_row_index + 1,
                    max_row=header_row_index + 1,
                    values_only=True,
                ),
                (),
            )
            if not row:
                raise HTTPException(
                    status_code=422,
                    detail="No header row found in evidence file.",
                )
            return _unique_headers(
                [str(value) if value is not None else "" for value in row]
            )
        finally:
            workbook.close()

    if file_type == "xls":
        _ensure_legacy_xls_size(path)
        frame = _load_legacy_xls(path, header_row_index)
        return [str(column) for column in frame.columns]

    encoding = _text_encoding(path)
    try:
        with path.open("rb") as binary:
            text = io.TextIOWrapper(binary, encoding=encoding, newline="")
            for _ in range(header_row_index):
                if text.readline() == "":
                    raise HTTPException(
                        status_code=422,
                        detail="No header row found in evidence file.",
                    )
            headers = next(csv.reader(text, delimiter=delimiter, strict=True), None)
    except csv.Error as exc:
        raise HTTPException(
            status_code=422,
            detail="The evidence header row is malformed.",
        ) from exc
    if not headers:
        raise HTTPException(status_code=422, detail="No header row found in evidence file.")
    return _unique_headers(headers)


def iter_source_dataframes(
    path: str | Path,
    file_type: str,
    headers: list[str],
    header_row_index: int,
    delimiter: str,
    batch_rows: int = STREAM_BATCH_ROWS,
) -> Iterator[pl.DataFrame]:
    if batch_rows < 1:
        raise ValueError("batch_rows must be greater than zero.")
    path = Path(path)

    if file_type == "xls":
        _ensure_legacy_xls_size(path)
        frame = _load_legacy_xls(path, header_row_index)
        for offset in range(0, frame.height, batch_rows):
            yield frame.slice(offset, batch_rows)
        return

    if file_type == "xlsx":
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            batch: list[list[str | None]] = []
            for row in worksheet.iter_rows(
                min_row=header_row_index + 2,
                values_only=True,
            ):
                values = list(row[: len(headers)])
                if len(values) < len(headers):
                    values.extend([None] * (len(headers) - len(values)))
                if not any(value is not None and str(value).strip() for value in values):
                    continue
                batch.append([
                    None if value is None else str(value)
                    for value in values
                ])
                if len(batch) >= batch_rows:
                    yield _string_frame(headers, batch)
                    batch = []
            if batch:
                yield _string_frame(headers, batch)
        finally:
            workbook.close()
        return

    encoding = _text_encoding(path)
    try:
        with path.open("rb") as binary:
            text = io.TextIOWrapper(binary, encoding=encoding, newline="")
            for _ in range(header_row_index):
                if text.readline() == "":
                    return
            reader = csv.reader(text, delimiter=delimiter, strict=True)
            parsed_headers = next(reader, None)
            if parsed_headers is None:
                return

            batch = []
            for row_number, row in enumerate(reader, start=1):
                if not row or not any(value.strip() for value in row):
                    continue
                if len(row) > len(headers):
                    raise HTTPException(
                        status_code=422,
                        detail=f"CSV data row {row_number} has more fields than its header.",
                    )
                row.extend([None] * (len(headers) - len(row)))
                batch.append(row)
                if len(batch) >= batch_rows:
                    yield _string_frame(headers, batch)
                    batch = []
            if batch:
                yield _string_frame(headers, batch)
    except csv.Error as exc:
        raise HTTPException(
            status_code=422,
            detail="The evidence contains a malformed CSV record.",
        ) from exc


def iter_source_rows_from_path(
    path: str | Path,
    file_type: str,
    headers: list[str],
    header_row_index: int,
    delimiter: str,
) -> Iterator[tuple[int, int, list[Any]]]:
    """Yield physical source line, logical data row, and original cell values."""
    path = Path(path)
    if file_type == "xlsx":
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            row_number = 0
            for line_number, row in enumerate(
                worksheet.iter_rows(
                    min_row=header_row_index + 2,
                    values_only=True,
                ),
                start=header_row_index + 2,
            ):
                values = list(row[: len(headers)])
                if len(values) < len(headers):
                    values.extend([None] * (len(headers) - len(values)))
                if not any(value is not None and value != "" for value in values):
                    continue
                row_number += 1
                yield line_number, row_number, [
                    _json_safe_cell(value) for value in values
                ]
        finally:
            workbook.close()
        return

    if file_type == "xls":
        frame = _load_legacy_xls(path, header_row_index)
        row_number = 0
        for line_number, row in enumerate(frame.iter_rows(), start=header_row_index + 2):
            values = list(row)
            if not any(value is not None and value != "" for value in values):
                continue
            row_number += 1
            yield line_number, row_number, [
                _json_safe_cell(value) for value in values
            ]
        return

    encoding = _text_encoding(path)
    try:
        with path.open("rb") as binary:
            text = io.TextIOWrapper(binary, encoding=encoding, newline="")
            for _ in range(header_row_index):
                if text.readline() == "":
                    return
            reader = csv.reader(text, delimiter=delimiter, strict=True)
            next(reader, None)
            row_number = 0
            for row in reader:
                if not row or not any(value != "" for value in row):
                    continue
                if len(row) > len(headers):
                    raise HTTPException(
                        status_code=422,
                        detail="The evidence contains a malformed CSV row.",
                    )
                row.extend([None] * (len(headers) - len(row)))
                row_number += 1
                yield (
                    header_row_index + reader.line_num,
                    row_number,
                    row,
                )
    except csv.Error as exc:
        raise HTTPException(
            status_code=422,
            detail="The evidence contains a malformed CSV row.",
        ) from exc


def process_evidence_in_batches(
    source_path: str | Path,
    file_type: str,
    headers: list[str],
    header_row_index: int,
    delimiter: str,
    column_mappings: list[ColumnMapping],
    dataset_type: str,
    file_id: str,
    case_id: str,
    timezone_default: str,
    staging_directory: str | Path,
    batch_rows: int = STREAM_BATCH_ROWS,
) -> tuple[dict[str, Any], list[dict[str, Any]], int, Path]:
    parts_directory = Path(staging_directory)
    if parts_directory.exists():
        raise FileExistsError(f"Parquet parts already exist for file {file_id}.")

    quality = _QualitySummary(column_mappings)
    sample_rows: list[dict[str, Any]] = []
    total_rows = 0
    parts_directory.mkdir(parents=True, exist_ok=False)

    try:
        with tempfile.TemporaryDirectory(prefix="trace-tel-duplicates-") as temp_dir:
            with DiskBackedDuplicateTracker(
                Path(temp_dir) / "seen.sqlite3"
            ) as duplicate_tracker:
                for raw_frame in iter_source_dataframes(
                    source_path,
                    file_type,
                    headers,
                    header_row_index,
                    delimiter,
                    batch_rows,
                ):
                    if raw_frame.is_empty():
                        continue
                    normalized, batch_quality = normalise_dataframe(
                        df=raw_frame,
                        column_mappings=column_mappings,
                        dataset_type=dataset_type,
                        file_id=file_id,
                        timezone_default=timezone_default,
                        source_row_offset=total_rows,
                        is_duplicate=duplicate_tracker.is_duplicate,
                    )
                    first_row = total_rows + 1
                    total_rows += raw_frame.height
                    write_parquet_part(
                        normalized,
                        case_id,
                        dataset_type,
                        file_id,
                        first_row,
                        total_rows,
                        parts_directory=parts_directory,
                    )
                    quality.add(batch_quality)
                    if len(sample_rows) < 10:
                        sample_rows.extend(
                            raw_frame.head(10 - len(sample_rows)).to_dicts()
                        )

        if total_rows == 0:
            raise HTTPException(
                status_code=422,
                detail="The uploaded file contains no data rows after preamble detection.",
            )
        return quality.to_dict(total_rows), sample_rows, total_rows, parts_directory
    except Exception:
        shutil.rmtree(parts_directory, ignore_errors=True)
        raise


def _string_frame(headers: list[str], rows: list[list[Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema=[(header, pl.Utf8) for header in headers],
        orient="row",
        infer_schema_length=None,
    )


def _json_safe_cell(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _unique_headers(headers: list[str]) -> list[str]:
    names: list[str] = []
    counts: dict[str, int] = {}
    for index, header in enumerate(headers):
        base = header or f"column_{index + 1}"
        count = counts.get(base, 0)
        names.append(f"{base}_duplicated_{count}" if count else base)
        counts[base] = count + 1
    return names


def _text_encoding(path: Path) -> str:
    with path.open("rb") as source:
        sample = source.read(4096)
    try:
        sample.decode("utf-8-sig", errors="strict")
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "latin-1"


def _ensure_legacy_xls_size(path: Path) -> None:
    if path.stat().st_size > MAX_LEGACY_XLS_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                "Legacy XLS files larger than 8 MB cannot be processed safely. "
                "Convert the workbook to XLSX or CSV and upload it again."
            ),
        )


def _load_legacy_xls(path: Path, header_row_index: int) -> pl.DataFrame:
    _ensure_legacy_xls_size(path)
    return pl.read_excel(
        io.BytesIO(path.read_bytes()),
        engine="calamine",
        read_options={"header_row": header_row_index},
    )

class DiskBackedDuplicateTracker:
    def __init__(self, path: Path) -> None:
        self._connection = sqlite3.connect(path)
        self._connection.execute(
            "CREATE TABLE seen_rows (digest TEXT PRIMARY KEY) WITHOUT ROWID"
        )
        self._pending = 0

    def __enter__(self) -> DiskBackedDuplicateTracker:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self._connection.close()

    def is_duplicate(self, digest: str) -> bool:
        cursor = self._connection.execute(
            "INSERT OR IGNORE INTO seen_rows (digest) VALUES (?)",
            (digest,),
        )
        self._pending += 1
        if self._pending >= STREAM_BATCH_ROWS:
            self._connection.commit()
            self._pending = 0
        return cursor.rowcount == 0


class _QualitySummary:
    def __init__(self, mappings: list[ColumnMapping]) -> None:
        self.valid_rows = 0
        self.duplicate_rows = 0
        self.error_rows = 0
        self.flag_counts: dict[str, int] = {}
        self.sample_errors: list[dict[str, Any]] = []
        self.unmapped_columns = [
            mapping.source_col
            for mapping in mappings
            if mapping.match_method == "unmatched"
        ]
        self.ambiguous_columns = [
            {
                "source_col": mapping.source_col,
                "candidate_fields": mapping.candidate_fields,
            }
            for mapping in mappings
            if mapping.match_method == "ambiguous"
        ]

    def add(self, summary: dict[str, Any]) -> None:
        self.valid_rows += summary["valid_rows"]
        self.duplicate_rows += summary["duplicate_rows"]
        self.error_rows += summary["error_rows"]
        for flag, count in summary["flag_counts"].items():
            self.flag_counts[flag] = self.flag_counts.get(flag, 0) + count
        remaining = 10 - len(self.sample_errors)
        if remaining > 0:
            self.sample_errors.extend(summary["sample_errors"][:remaining])

    def to_dict(self, total_rows: int) -> dict[str, Any]:
        return {
            "total_rows": total_rows,
            "valid_rows": self.valid_rows,
            "duplicate_rows": self.duplicate_rows,
            "error_rows": self.error_rows,
            "flag_counts": self.flag_counts,
            "sample_errors": self.sample_errors,
            "unmapped_columns": self.unmapped_columns,
            "ambiguous_columns": self.ambiguous_columns,
        }
