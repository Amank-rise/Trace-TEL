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
import re
from typing import Optional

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
_MAX_SCAN_LINES = 25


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

    lines: list[str] = text.splitlines()[:_MAX_SCAN_LINES]

    if not lines:
        return 0, ","

    detected_delimiter = delimiter or detect_delimiter(lines)

    best_index = 0
    best_score = -1

    for idx, line in enumerate(lines):
        score = _score_line(line, detected_delimiter)
        if score > best_score:
            best_score = score
            best_index = idx

    return best_index, detected_delimiter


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
        token = normalize_token(cell.strip())
        if token in TELECOM_TOKENS:
            score += 1

    return score
