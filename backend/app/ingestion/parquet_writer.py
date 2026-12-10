"""
Parquet store writer for normalised TRACE-TEL ingestion output.

Writes a normalised Polars DataFrame to a partitioned Parquet file at:
  {DUCKDB_PATH}/case_{case_id}/{dataset_type.lower()}/{file_id}.parquet

Compression: Snappy (fast decompression, good ratio — optimised for DuckDB reads).
Directories are created on first use.
"""
from __future__ import annotations

import os
from pathlib import Path
import uuid

import polars as pl

from app.config import settings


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
        df.write_parquet(str(temporary_path), compression="snappy")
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
    return sorted(str(p) for p in parquet_dir.glob("*.parquet"))
