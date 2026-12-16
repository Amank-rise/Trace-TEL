"""
Parquet store writer for normalised TRACE-TEL ingestion output.

Writes a normalised Polars DataFrame to a partitioned Parquet file at:
  {DUCKDB_PATH}/case_{case_id}/{dataset_type.lower()}/{file_id}.parquet

Compression: Snappy (fast decompression, good ratio — optimised for DuckDB reads).
Directories are created on first use.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
import re
import shutil
import uuid

import polars as pl

from app.config import settings
from app.core.crypto import decrypt_at_rest, encrypt_at_rest


def write_parquet(
    df: pl.DataFrame,
    case_id: str,
    dataset_type: str,
    file_id: str,
) -> str:
    """
    Write *df* to the canonical Parquet path and return the path string.

    Path pattern:
        {DUCKDB_PATH}/case_{case_id}/{dataset_type.lower()}/{file_id}.parquet

    Parameters
    ----------
    df:           Normalised Polars DataFrame (output of ``normalise_dataframe``).
    case_id:      UUID string of the owning case.
    dataset_type: 'CDR', 'IPDR', or 'TOWER' (case-insensitive; stored lowercase).
    file_id:      UUID string of the EvidenceFile record.

    Returns
    -------
    Absolute path of the written Parquet file as a string.
    """
    output_path = (
        Path(settings.DUCKDB_PATH)
        / f"case_{case_id}"
        / dataset_type.lower()
        / f"{file_id}.parquet"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_name(
        f".{output_path.name}.{uuid.uuid4().hex}.tmp"
    )
    try:
        buffer = io.BytesIO()
        df.write_parquet(buffer, compression="snappy")
        payload = encrypt_at_rest(buffer.getvalue(), aad=str(case_id).encode("utf-8"))
        with temporary_path.open("xb") as out_file:
            out_file.write(payload)
            out_file.flush()
            os.fsync(out_file.fileno())
        os.replace(temporary_path, output_path)
    except Exception as exc:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            exc.add_note(
                f"Failed to remove incomplete Parquet file {temporary_path}: "
                f"{cleanup_error}"
            )
        raise
    return str(output_path)


def get_parquet_paths(case_id: str, dataset_type: str) -> list[str]:
    """
    Return all Parquet file paths for a (case_id, dataset_type) combination.

    Scans the directory on disk — does not query the database.  Returns an
    empty list if the directory does not exist yet (no files ingested).
    """
    parquet_dir = (
        Path(settings.DUCKDB_PATH)
        / f"case_{case_id}"
        / dataset_type.lower()
    )
    if not parquet_dir.exists():
        return []
    return sorted(str(p) for p in parquet_dir.rglob("*.parquet"))


def write_parquet_part(
    df: pl.DataFrame,
    case_id: str,
    dataset_type: str,
    file_id: str,
    first_row: int,
    last_row: int,
    parts_directory: str | Path | None = None,
) -> str:
    """Write one bounded row range for a large evidence file."""
    if first_row < 1 or last_row < first_row:
        raise ValueError("Invalid Parquet part row range.")
    parts_dir = Path(parts_directory) if parts_directory is not None else (
        Path(settings.DUCKDB_PATH)
        / f"case_{case_id}"
        / dataset_type.lower()
        / f"{file_id}.parts"
    )
    parts_dir.mkdir(parents=True, exist_ok=True)
    output_path = parts_dir / f"rows_{first_row:012d}_{last_row:012d}.parquet"
    temporary_path = output_path.with_name(
        f".{output_path.name}.{uuid.uuid4().hex}.tmp"
    )
    try:
        buffer = io.BytesIO()
        df.write_parquet(buffer, compression="snappy")
        payload = encrypt_at_rest(buffer.getvalue(), aad=str(case_id).encode("utf-8"))
        with temporary_path.open("xb") as out_file:
            out_file.write(payload)
            out_file.flush()
            os.fsync(out_file.fileno())
        os.replace(temporary_path, output_path)
    except Exception as exc:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            exc.add_note(
                f"Failed to remove incomplete Parquet part {temporary_path}: "
                f"{cleanup_error}"
            )
        raise
    return str(output_path)


def get_parquet_paths_for_file(
    case_id: str,
    dataset_type: str,
    file_id: str,
) -> list[Path]:
    """Return one legacy Parquet file or all row parts for an evidence file."""
    dataset_dir = (
        Path(settings.DUCKDB_PATH)
        / f"case_{case_id}"
        / dataset_type.lower()
    )
    legacy_path = dataset_dir / f"{file_id}.parquet"
    if legacy_path.is_file():
        return [legacy_path]
    parts_dir = dataset_dir / f"{file_id}.parts"
    if not parts_dir.is_dir():
        return []
    return sorted(parts_dir.glob("rows_*.parquet"))


def read_parquet_rows(
    case_id: str,
    dataset_type: str,
    file_id: str,
    row_numbers: list[int],
) -> pl.DataFrame:
    """Read only the row parts intersecting a requested source-row set."""
    requested = set(row_numbers)
    if not requested:
        return pl.DataFrame()
    frames: list[pl.DataFrame] = []
    for path in get_parquet_paths_for_file(case_id, dataset_type, file_id):
        match = re.fullmatch(r"rows_(\d{12})_(\d{12})\.parquet", path.name)
        if match and not any(
            int(match.group(1)) <= row <= int(match.group(2))
            for row in requested
        ):
            continue
        frame = read_parquet_file(path, case_id)
        if "source_row_num" in frame.columns:
            frame = frame.filter(pl.col("source_row_num").is_in(row_numbers))
        if not frame.is_empty():
            frames.append(frame)
    return (
        pl.concat(frames, how="diagonal_relaxed", rechunk=True)
        if frames
        else pl.DataFrame()
    )


def remove_parquet_parts(case_id: str, dataset_type: str, file_id: str) -> None:
    """Remove obsolete row parts after a replacement Parquet file is committed."""
    parts_dir = (
        Path(settings.DUCKDB_PATH)
        / f"case_{case_id}"
        / dataset_type.lower()
        / f"{file_id}.parts"
    )
    if parts_dir.is_dir():
        shutil.rmtree(parts_dir)


def read_parquet_file(parquet_path: str | Path, case_id: uuid.UUID | str) -> pl.DataFrame:
    """Read and transparently decrypt a case-scoped Parquet file into a DataFrame."""
    blob = Path(parquet_path).read_bytes()
    plaintext = decrypt_at_rest(blob, aad=str(case_id).encode("utf-8"))
    return pl.read_parquet(io.BytesIO(plaintext))
