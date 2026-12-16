"""
Preamble auto-detector for telecom file imports.

Scans the first 25 lines of a CSV/XLSX file and scores each line by the
density of known telecom field tokens.  The line with the highest score is
declared the header row.  This handles operator-specific files that prefix
their data with metadata lines (e.g. Airtel XLSX with 6 preamble rows).
"""
from __future__ import annotations

import csv
import io
import itertools
import re
from typing import Optional

import polars as pl
from openpyxl import load_workbook

from app.ingestion.file_validator import XLSX_MAGIC

# ---------------------------------------------------------------------------
# Canonical telecom token dictionary
# Token = lowercase string, all spaces/underscores/hyphens stripped
# ---------------------------------------------------------------------------
TELECOM_TOKENS: frozenset[str] = frozenset({
    # CDR — A/B party
    "msisdn", "callingnumber", "callednumber", "callingno", "calledno",
    "originatingnumber", "terminatingnumber", "originatingmsisdn",
    "terminatingmsisdn", "callingparty", "calledparty", "aparty", "bparty",
    "anumber", "bnumber", "msisdna", "msisdnb", "calltype", "eventtype",
    "caller", "callee", "fromnumber", "tonumber",
    # CDR — time & duration
    "duration", "durationseconds", "durationminutes", "starttime", "endtime",
    "timestamp", "callstart",
    "callend", "begindatetime", "startdatetime",
    # CDR — network identity
    "imei", "imsi", "cellid", "cgi", "ecgi", "lac", "rac", "lacid",
    # IPDR
    "srcip", "dstip", "sourceip", "destip", "destinationip",
    "srcport", "dstport", "sourceport", "destinationport",
    "protocol", "bytes", "upbytes", "downbytes", "rxbytes", "txbytes",
    "sessionstart", "sessionend", "sessionid", "upbytes", "downbytes",
    "bytesuplink", "bytesdownlink",
    # Tower dump
    "subscriberid", "eventtime", "towerid", "sector", "azimuth",
    "recordtime",
    # Generic telco
    "subscriber", "operator", "circle", "number", "phone", "mobile",
    "networkelement", "firstcellid", "lastcellid", "origincell",
    "terminatingcell", "originatingcellid", "servingcellid",
    # Cell-site reference
    "cellidnorm", "globalcellid", "cgegi", "mcc", "mnc", "lactac",
    "latitude", "longitude", "azimuthdeg", "beamwidthdeg",
    "estimatedrangem", "verificationstatus", "verifieddate",
    "sourceprovenance", "radiotechnology",
    "date", "time", "durs",
    # OpenCelliD database export
    "radio", "net", "area", "cell", "unit", "range", "samples", "created",
    "updated",
})

# Maximum lines to scan when searching for the header
_MAX_SCAN_LINES = 30
_MAX_SCAN_LINE_CHARS = 64 * 1024


def detect_header_row(
    content: bytes,
    delimiter: Optional[str] = None,
) -> tuple[int, str]:
    """
    Scan the first *_MAX_SCAN_LINES* lines and return the index of the
    line with the highest telecom token density.

    Returns:
        (header_row_index, detected_delimiter)

    ``header_row_index`` is 0-based; pass it to the relevant CSV or XLSX reader.
    """
    if content[:4] == b"\xD0\xCF\x11\xE0":
        frame = pl.read_excel(
            io.BytesIO(content),
            engine="calamine",
            has_header=False,
            infer_schema_length=_MAX_SCAN_LINES,
            drop_empty_rows=False,
            drop_empty_cols=False,
        )
        best_index = 0
        best_score = -1
        for idx, row in enumerate(frame.head(_MAX_SCAN_LINES).iter_rows()):
            score = sum(
                1
                for value in row
                if value is not None
                and normalize_token(str(value).strip()) in TELECOM_TOKENS
            )
            if score > best_score:
                best_index = idx
                best_score = score
        return best_index, ","

    if content[:4] == XLSX_MAGIC:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            best_index = 0
            best_score = -1
            for idx, row in enumerate(worksheet.iter_rows(max_row=_MAX_SCAN_LINES, values_only=True)):
                score = sum(
                    1 for value in row
                    if value is not None
                    and normalize_token(str(value).strip()) in TELECOM_TOKENS
                )
                if score > best_score:
                    best_index = idx
                    best_score = score
            return best_index, ","
        finally:
            workbook.close()

    # Decode content; try UTF-8 first, fall back to Latin-1
    try:
        text = content.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        text = content.decode("latin-1", errors="replace")

    lines = list(itertools.islice(io.StringIO(text), _MAX_SCAN_LINES))
    if any(len(line) > _MAX_SCAN_LINE_CHARS for line in lines):
        raise ValueError("Evidence contains an oversized preamble or header line.")

    if not lines:
        return 0, ","

    if delimiter is not None:
        return _best_header_for_delimiter(lines, delimiter), delimiter

    best_candidate: tuple[int, int, int, str] | None = None
    for candidate in (",", "|", "\t", ";"):
        for idx, line in enumerate(lines):
            score = _score_line(line, candidate)
            try:
                cell_count = len(next(csv.reader(io.StringIO(line), delimiter=candidate), []))
            except csv.Error:
                cell_count = len(line.split(candidate))
            result = (score, cell_count, -idx, candidate)
            if best_candidate is None or result > best_candidate:
                best_candidate = result

    if best_candidate is None or best_candidate[0] == 0:
        detected_delimiter = detect_delimiter(lines)
        return _best_header_for_delimiter(lines, detected_delimiter), detected_delimiter
    return -best_candidate[2], best_candidate[3]


def detect_delimiter(sample_lines: list[str]) -> str:
    """
    Choose the delimiter that appears most consistently across the sample lines.

    Candidates: comma, pipe, tab, semicolon.
    Uses the candidate that produces the most columns in the median non-empty line.
    """
    candidates = [",", "|", "\t", ";"]
    best_delim = ","
    best_count = 0

    for delim in candidates:
        counts = [
            len(line.split(delim))
            for line in sample_lines
            if line.strip()
        ]
        if not counts:
            continue
        counts.sort()
        median_count = counts[len(counts) // 2]
        if median_count > best_count:
            best_count = median_count
            best_delim = delim

    return best_delim


def normalize_token(s: str) -> str:
    """
    Lowercase and strip whitespace, underscores and hyphens.

    Used both for scoring header candidates and in the fuzzy mapper's
    normalisation step.
    """
    return re.sub(r"[^a-z0-9]", "", s.lower())


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _score_line(line: str, delimiter: str) -> int:
    """
    Count how many cells in *line* match a known telecom token after
    normalisation.
    """
    if not line.strip():
        return 0

    try:
        reader = csv.reader(io.StringIO(line), delimiter=delimiter)
        cells = next(reader, [])
    except csv.Error:
        cells = line.split(delimiter)

    score = 0
    for cell in cells:
        if len(cell) > 256:
            continue
        token = normalize_token(cell.strip())
        if token in TELECOM_TOKENS:
            score += 1

    return score


def _best_header_for_delimiter(lines: list[str], delimiter: str) -> int:
    best_index = 0
    best_score = -1
    for idx, line in enumerate(lines):
        score = _score_line(line, delimiter)
        if score > best_score:
            best_score = score
            best_index = idx
    return best_index
