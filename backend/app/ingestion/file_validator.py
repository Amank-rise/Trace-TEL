"""
File upload validator: magic bytes detection and size limits.

Validates uploaded files by inspecting raw magic bytes before any parsing.
Supports CSV-like text, XLSX, XLS, and safe ZIP archives containing
CSV/XLS/XLSX evidence.
"""
import hashlib
import io
import shutil
import zipfile
from pathlib import Path
from uuid import uuid4
from fastapi import UploadFile, HTTPException

# XLSX is a ZIP-based format (OOXML) — magic bytes PK\x03\x04
XLSX_MAGIC = b'PK\x03\x04'
MAX_XLSX_ENTRIES = 10_000
MAX_XLSX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_ZIP_ENTRIES = 100
MAX_ZIP_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
UPLOAD_READ_CHUNK_BYTES = 64 * 1024

# Default maximum upload size: 500 MB
MAX_UPLOAD_BYTES = 500 * 1024 * 1024


async def validate_and_hash_upload(
    file: UploadFile,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> tuple[bytes, str, str]:
    """
    Read the entire upload, check magic bytes and size, compute SHA-256.

    Returns:
        (content_bytes, sha256_hex, file_type)

    Raises:
        HTTPException 413  if the file exceeds *max_bytes*.
        HTTPException 400  if the content is neither valid CSV nor XLSX.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be greater than zero.")
    content_chunks: list[bytes] = []
    total_bytes = 0
    while total_bytes <= max_bytes:
        chunk = await file.read(
            min(UPLOAD_READ_CHUNK_BYTES, max_bytes - total_bytes + 1)
        )
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds {max_bytes // (1024 * 1024)} MB limit.",
            )
        content_chunks.append(chunk)

    content = b"".join(content_chunks)
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    if total_bytes > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {max_bytes // (1024 * 1024)} MB limit.",
        )

    raw_filename = file.filename
    filename = raw_filename.lower() if isinstance(raw_filename, str) else ""
    if filename.endswith(".zip"):
        _validate_safe_zip(content)
        file_type = "zip"
    elif content[:4] == b"\xD0\xCF\x11\xE0":
        file_type = "xls"
    elif content[:4] == XLSX_MAGIC:
        _validate_xlsx_container(content)
        file_type = "xlsx"
    elif _is_valid_csv(content):
        file_type = "csv"
    else:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload CSV, TSV, TXT, XLS, XLSX, or ZIP evidence.",
        )

    _validate_declared_mime(file.content_type, file_type)
    sha256 = hashlib.sha256(content).hexdigest()
    return content, sha256, file_type


async def validate_upload_to_path(
    file: UploadFile,
    directory: str | Path,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> tuple[Path, str, str]:
    """Validate an upload while hashing it to a temporary disk file."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be greater than zero.")

    upload_path = Path(directory) / f"{uuid4().hex}.upload"
    total_bytes = 0
    sample = bytearray()
    digest = hashlib.sha256()
    try:
        with upload_path.open("xb") as destination:
            while total_bytes <= max_bytes:
                chunk = await file.read(
                    min(UPLOAD_READ_CHUNK_BYTES, max_bytes - total_bytes + 1)
                )
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds {max_bytes // (1024 * 1024)} MB limit.",
                    )
                destination.write(chunk)
                digest.update(chunk)
                if len(sample) < 4096:
                    sample.extend(chunk[: 4096 - len(sample)])

        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        raw_filename = file.filename
        filename = raw_filename.lower() if isinstance(raw_filename, str) else ""
        if filename.endswith(".zip"):
            _validate_safe_zip_path(upload_path)
            file_type = "zip"
        elif sample[:4] == b"\xD0\xCF\x11\xE0":
            file_type = "xls"
        elif sample[:4] == XLSX_MAGIC:
            _validate_xlsx_container_path(upload_path)
            file_type = "xlsx"
        elif _is_valid_csv(bytes(sample)):
            file_type = "csv"
        else:
            raise HTTPException(
                status_code=400,
                detail="Unsupported file type. Upload CSV, TSV, TXT, XLS, XLSX, or ZIP evidence.",
            )

        _validate_declared_mime(file.content_type, file_type)
        validated_path = upload_path.with_suffix(
            {"csv": ".csv", "xls": ".xls", "xlsx": ".xlsx", "zip": ".zip"}[file_type]
        )
        upload_path.replace(validated_path)
        upload_path = validated_path
        return upload_path, digest.hexdigest(), file_type
    except Exception:
        upload_path.unlink(missing_ok=True)
        raise


def _validate_declared_mime(content_type: str | None, file_type: str) -> None:
    """Reject specific MIME claims that conflict with the detected file format."""
    declared = (
        content_type.split(";", 1)[0].strip().lower()
        if isinstance(content_type, str)
        else ""
    )
    if not declared or declared in {"application/octet-stream", "binary/octet-stream"}:
        return

    allowed = {
        "csv": {
            "text/csv",
            "text/plain",
            "text/tab-separated-values",
            "application/csv",
            "application/vnd.ms-excel",
        },
        "xls": {"application/vnd.ms-excel"},
        "xlsx": {
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/zip",
        },
        "zip": {"application/zip", "application/x-zip-compressed"},
    }
    if declared not in allowed[file_type]:
        raise HTTPException(
            status_code=415,
            detail="Declared MIME type does not match the detected evidence format.",
        )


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


def _validate_xlsx_container_path(path: Path) -> None:
    """Validate an OOXML container without loading the complete archive into RAM."""
    try:
        with zipfile.ZipFile(path) as archive:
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


def _validate_safe_zip(content: bytes) -> None:
    """Validate ZIP archive bounds and reject encrypted or unsafe entries."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = [
                entry for entry in archive.infolist()
                if not entry.is_dir()
            ]
            if (
                len(entries) > MAX_ZIP_ENTRIES
                or sum(entry.file_size for entry in entries) > MAX_ZIP_UNCOMPRESSED_BYTES
                or any(entry.flag_bits & 0x1 for entry in entries)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="The ZIP archive is encrypted or exceeds safe parsing limits.",
                )
            if not entries:
                raise HTTPException(status_code=400, detail="The ZIP archive is empty.")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="The uploaded ZIP is malformed.") from exc


def _validate_safe_zip_path(path: Path) -> None:
    """Validate ZIP bounds and encryption flags without reading archive contents."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = [
                entry for entry in archive.infolist()
                if not entry.is_dir()
            ]
            if (
                len(entries) > MAX_ZIP_ENTRIES
                or sum(entry.file_size for entry in entries) > MAX_ZIP_UNCOMPRESSED_BYTES
                or any(entry.flag_bits & 0x1 for entry in entries)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="The ZIP archive is encrypted or exceeds safe parsing limits.",
                )
            if not entries:
                raise HTTPException(status_code=400, detail="The ZIP archive is empty.")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="The ZIP archive is malformed.") from exc


def extract_first_supported_zip_entry(content: bytes) -> tuple[bytes, str, str]:
    """Extract the first in-bounds CSV/TSV/TXT/XLSX/XLS evidence file from ZIP."""
    supported_suffixes = (".csv", ".tsv", ".txt", ".xlsx", ".xls")
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            filename = entry.filename.replace("\\", "/").lower()
            if not filename.endswith(supported_suffixes):
                continue
            extracted = archive.read(entry)
            if filename.endswith(".xlsx") or extracted[:4] == XLSX_MAGIC:
                _validate_xlsx_container(extracted)
                return extracted, "xlsx", entry.filename
            if extracted[:4] == b"\xD0\xCF\x11\xE0":
                return extracted, "xls", entry.filename
            return extracted, "csv", entry.filename
    raise HTTPException(
        status_code=400,
        detail="The ZIP archive contains no supported CSV, TSV, TXT, XLS, or XLSX evidence.",
    )


def extract_first_supported_zip_entry_to_path(
    archive_path: str | Path,
    directory: str | Path,
) -> tuple[Path, str, str]:
    """Extract one supported evidence member to a random, non-user-named path."""
    archive_path = Path(archive_path)
    directory = Path(directory)
    _validate_safe_zip_path(archive_path)
    supported_suffixes = (".csv", ".tsv", ".txt", ".xlsx", ".xls")
    with zipfile.ZipFile(archive_path) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            filename = entry.filename.replace("\\", "/").lower()
            if not filename.endswith(supported_suffixes):
                continue
            extracted_path = directory / f"{uuid4().hex}.extracted"
            try:
                with archive.open(entry) as source, extracted_path.open("xb") as target:
                    shutil.copyfileobj(source, target, length=UPLOAD_READ_CHUNK_BYTES)

                with extracted_path.open("rb") as extracted_file:
                    magic = extracted_file.read(4)
                    sample = magic + extracted_file.read(4092)
                if filename.endswith(".xlsx") or magic == XLSX_MAGIC:
                    if magic != XLSX_MAGIC:
                        raise HTTPException(
                            status_code=400,
                            detail="The ZIP member declared as XLSX is not an OOXML workbook.",
                        )
                    _validate_xlsx_container_path(extracted_path)
                    file_type = "xlsx"
                elif magic == b"\xD0\xCF\x11\xE0":
                    file_type = "xls"
                else:
                    if not _is_valid_csv(sample):
                        raise HTTPException(
                            status_code=400,
                            detail="The ZIP member is not a supported evidence file.",
                        )
                    file_type = "csv"
                validated_path = extracted_path.with_suffix(
                    {"csv": ".csv", "xls": ".xls", "xlsx": ".xlsx"}[file_type]
                )
                extracted_path.replace(validated_path)
                return validated_path, file_type, entry.filename
            except Exception:
                extracted_path.unlink(missing_ok=True)
                raise
    raise HTTPException(
        status_code=400,
        detail="The ZIP archive contains no supported CSV, TSV, TXT, XLS, or XLSX evidence.",
    )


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
