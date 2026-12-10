"""
File upload validator: magic bytes detection and size limits.

Validates uploaded files by inspecting raw magic bytes before any parsing.
Only CSV (UTF-8/Latin-1 text) and XLSX (ZIP/OOXML) files are accepted.
"""
import hashlib
import io
import zipfile
from fastapi import UploadFile, HTTPException

# XLSX is a ZIP-based format (OOXML) — magic bytes PK\x03\x04
XLSX_MAGIC = b'PK\x03\x04'
MAX_XLSX_ENTRIES = 10_000
MAX_XLSX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024

# Default maximum upload size: 500 MB
MAX_UPLOAD_BYTES = 500 * 1024 * 1024


async def validate_and_hash_upload(
    file: UploadFile,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> tuple[bytes, str, str]:
    """
    Read the entire upload, check magic bytes and size, compute SHA-256.

    Returns:
        (content_bytes, sha256_hex, file_type)  — file_type is 'csv' or 'xlsx'

    Raises:
        HTTPException 413  if the file exceeds *max_bytes*.
        HTTPException 400  if the content is neither valid CSV nor XLSX.
    """
    content = await file.read()

    if len(content) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {max_bytes // (1024 * 1024)} MB limit.",
        )

    if content[:4] == XLSX_MAGIC:
        _validate_xlsx_container(content)
        file_type = "xlsx"
    elif _is_valid_csv(content):
        file_type = "csv"
    else:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Only CSV and XLSX files are accepted.",
        )

    sha256 = hashlib.sha256(content).hexdigest()
    return content, sha256, file_type


def _validate_xlsx_container(content: bytes) -> None:
    """Reject malformed or excessively expanded OOXML uploads before parsing."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if (
                len(entries) > MAX_XLSX_ENTRIES
                or "[Content_Types].xml" not in names
                or "xl/workbook.xml" not in names
                or sum(entry.file_size for entry in entries) > MAX_XLSX_UNCOMPRESSED_BYTES
                or any(entry.flag_bits & 0x1 for entry in entries)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="The XLSX container is invalid or exceeds safe parsing limits.",
                )
    except zipfile.BadZipFile as exc:
        raise HTTPException(
            status_code=400,
            detail="The uploaded XLSX file is not a valid OOXML workbook.",
        ) from exc


def _is_valid_csv(content: bytes) -> bool:
    """
    Return True when the first 4 KB of *content* looks like printable text.

    Tries UTF-8 first, then Latin-1 for Western European operator exports.
    After decoding, rejects content where more than 10% of characters are
    non-printable control bytes (0x00–0x08, 0x0E–0x1F) — a strong signal
    that the content is binary, not a CSV.
    """
    sample = content[:4096]
    decoded: str | None = None
    try:
        decoded = sample.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        try:
            decoded = sample.decode("latin-1", errors="strict")
        except UnicodeDecodeError:
            return False

    if decoded is None:
        return False

    # Count non-printable control characters (excluding common whitespace)
    control_chars = sum(
        1 for c in decoded
        if ord(c) <= 0x08 or (0x0E <= ord(c) <= 0x1F)
    )
    if len(decoded) > 0 and control_chars / len(decoded) > 0.10:
        return False

    return True
