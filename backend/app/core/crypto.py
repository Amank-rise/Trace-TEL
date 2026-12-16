"""
TRACE-TEL — AES-256-GCM at-rest encryption for vault, Parquet, and report files.

Envelope formats:
    TTENC1: magic || 12-byte nonce || AES-GCM ciphertext + 16-byte tag.
    TTENC2: magic || random salt || chunk size || authenticated chunk records.

When ``settings.ENCRYPT_AT_REST`` is enabled, new artifacts are written inside an
authenticated envelope bound to the owning case ID as Associated Authenticated Data (AAD).
New large evidence files use independently authenticated TTENC2 chunks; TTENC1 and legacy
unencrypted artifacts remain readable.
"""
from __future__ import annotations

import os
import shutil
import struct
from io import BytesIO
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import settings

ENVELOPE_MAGIC = b"TTENC1\x00"
STREAM_ENVELOPE_MAGIC = b"TTENC2\x00"
_NONCE_BYTES = 12
_TAG_BYTES = 16
_STREAM_SALT_BYTES = 16
_STREAM_CHUNK_BYTES = 64 * 1024
_STREAM_HEADER_BYTES = len(STREAM_ENVELOPE_MAGIC) + _STREAM_SALT_BYTES + 4


def _derive_storage_key() -> bytes:
    """Derive a 256-bit AES key using HKDF-SHA256 from STORAGE_ENCRYPTION_KEY or JWT_SECRET."""
    material = (settings.STORAGE_ENCRYPTION_KEY or settings.JWT_SECRET).encode("utf-8")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"tracetel-storage-envelope-v1",
        info=b"aes-256-gcm",
    )
    return hkdf.derive(material)


def _derive_stream_key(salt: bytes) -> bytes:
    material = (settings.STORAGE_ENCRYPTION_KEY or settings.JWT_SECRET).encode("utf-8")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"tracetel-storage-stream-v2" + salt,
        info=b"aes-256-gcm",
    )
    return hkdf.derive(material)


def encrypt_at_rest(plaintext: bytes, aad: bytes = b"") -> bytes:
    """Encrypt *plaintext* with AES-256-GCM when ``ENCRYPT_AT_REST`` is enabled."""
    if not settings.ENCRYPT_AT_REST:
        return plaintext
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(_derive_storage_key()).encrypt(nonce, plaintext, aad)
    return ENVELOPE_MAGIC + nonce + ciphertext


def encrypt_stream_at_rest(
    source: BinaryIO,
    destination: BinaryIO,
    aad: bytes = b"",
    chunk_bytes: int = _STREAM_CHUNK_BYTES,
) -> None:
    """Encrypt a file-like stream in independently authenticated chunks."""
    if chunk_bytes <= 0 or chunk_bytes > 16 * 1024 * 1024:
        raise ValueError("chunk_bytes must be between 1 byte and 16 MiB.")
    if not settings.ENCRYPT_AT_REST:
        shutil.copyfileobj(source, destination, length=chunk_bytes)
        return

    salt = os.urandom(_STREAM_SALT_BYTES)
    header = (
        STREAM_ENVELOPE_MAGIC
        + salt
        + struct.pack(">I", chunk_bytes)
    )
    destination.write(header)
    cipher = AESGCM(_derive_stream_key(salt))
    counter = 0

    while True:
        plaintext = source.read(chunk_bytes)
        if not plaintext:
            break
        counter_bytes = counter.to_bytes(12, "big")
        nonce = counter_bytes
        encrypted = cipher.encrypt(
            nonce,
            plaintext,
            aad + header + counter_bytes + b"\x00",
        )
        destination.write(struct.pack(">I", len(encrypted)))
        destination.write(encrypted)
        counter += 1
        if counter >= 2**32:
            raise ValueError("Encrypted stream exceeds the supported chunk count.")

    counter_bytes = counter.to_bytes(12, "big")
    final_nonce = counter_bytes
    final_tag = cipher.encrypt(
        final_nonce,
        b"",
        aad + header + counter_bytes + b"\x01",
    )
    destination.write(struct.pack(">I", 0))
    destination.write(final_tag)


def decrypt_stream_at_rest(
    source: BinaryIO,
    destination: BinaryIO,
    aad: bytes = b"",
) -> None:
    """Decrypt a versioned encrypted stream or copy a legacy plaintext file."""
    prefix = source.read(len(STREAM_ENVELOPE_MAGIC))
    if prefix != STREAM_ENVELOPE_MAGIC:
        if prefix == ENVELOPE_MAGIC:
            if not source.seekable():
                legacy_blob = prefix + source.read()
                destination.write(decrypt_at_rest(legacy_blob, aad=aad))
                return
            nonce = source.read(_NONCE_BYTES)
            if len(nonce) != _NONCE_BYTES:
                raise ValueError("Encrypted artifact is truncated or malformed.")
            source.seek(0, os.SEEK_END)
            file_size = source.tell()
            ciphertext_length = (
                file_size
                - len(ENVELOPE_MAGIC)
                - _NONCE_BYTES
                - _TAG_BYTES
            )
            if ciphertext_length < 0:
                raise ValueError("Encrypted artifact is truncated or malformed.")
            source.seek(file_size - _TAG_BYTES)
            tag = source.read(_TAG_BYTES)
            source.seek(len(ENVELOPE_MAGIC) + _NONCE_BYTES)
            decryptor = Cipher(
                algorithms.AES(_derive_storage_key()),
                modes.GCM(nonce, tag),
            ).decryptor()
            decryptor.authenticate_additional_data(aad)
            remaining = ciphertext_length
            try:
                while remaining:
                    chunk = source.read(min(_STREAM_CHUNK_BYTES, remaining))
                    if not chunk:
                        raise ValueError("Encrypted artifact is truncated.")
                    remaining -= len(chunk)
                    destination.write(decryptor.update(chunk))
                destination.write(decryptor.finalize())
            except InvalidTag as exc:
                raise ValueError("At-rest artifact authentication failed.") from exc
            return
        destination.write(prefix)
        shutil.copyfileobj(source, destination, length=_STREAM_CHUNK_BYTES)
        return

    remainder = source.read(_STREAM_HEADER_BYTES - len(prefix))
    header = prefix + remainder
    if len(header) != _STREAM_HEADER_BYTES:
        raise ValueError("Encrypted stream header is truncated.")
    salt = header[len(STREAM_ENVELOPE_MAGIC) : -4]
    chunk_bytes = struct.unpack(">I", header[-4:])[0]
    if not 0 < chunk_bytes <= 16 * 1024 * 1024:
        raise ValueError("Encrypted stream chunk size is invalid.")

    cipher = AESGCM(_derive_stream_key(salt))
    counter = 0

    def decrypt_record(nonce: bytes, encrypted: bytes, record_aad: bytes) -> bytes:
        try:
            return cipher.decrypt(nonce, encrypted, record_aad)
        except InvalidTag as exc:
            raise ValueError("At-rest artifact authentication failed.") from exc

    while True:
        length_bytes = source.read(4)
        if len(length_bytes) != 4:
            raise ValueError("Encrypted stream is truncated.")
        encrypted_length = struct.unpack(">I", length_bytes)[0]
        counter_bytes = counter.to_bytes(12, "big")
        nonce = counter_bytes
        if encrypted_length == 0:
            final_tag = source.read(_TAG_BYTES)
            if len(final_tag) != _TAG_BYTES:
                raise ValueError("Encrypted stream final tag is truncated.")
            decrypt_record(
                nonce,
                final_tag,
                aad + header + counter_bytes + b"\x01",
            )
            if source.read(1):
                raise ValueError("Encrypted stream contains trailing data.")
            return

        if encrypted_length > chunk_bytes + _TAG_BYTES:
            raise ValueError("Encrypted stream record exceeds its chunk limit.")
        encrypted = source.read(encrypted_length)
        if len(encrypted) != encrypted_length:
            raise ValueError("Encrypted stream record is truncated.")
        plaintext = decrypt_record(
            nonce,
            encrypted,
            aad + header + counter_bytes + b"\x00",
        )
        if len(plaintext) > chunk_bytes:
            raise ValueError("Decrypted stream record exceeds its chunk limit.")
        destination.write(plaintext)
        counter += 1
        if counter >= 2**32:
            raise ValueError("Encrypted stream exceeds the supported chunk count.")


def decrypt_at_rest(blob: bytes, aad: bytes = b"") -> bytes:
    """Decrypt an ``ENVELOPE_MAGIC`` blob, or return legacy unencrypted *blob* as-is."""
    if blob.startswith(STREAM_ENVELOPE_MAGIC):
        destination = BytesIO()
        decrypt_stream_at_rest(BytesIO(blob), destination, aad=aad)
        return destination.getvalue()
    if not blob.startswith(ENVELOPE_MAGIC):
        return blob
    min_len = len(ENVELOPE_MAGIC) + _NONCE_BYTES + _TAG_BYTES
    if len(blob) < min_len:
        raise ValueError("Encrypted artifact is truncated or malformed.")
    offset = len(ENVELOPE_MAGIC)
    nonce = blob[offset : offset + _NONCE_BYTES]
    ciphertext = blob[offset + _NONCE_BYTES :]
    try:
        return AESGCM(_derive_storage_key()).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise ValueError("At-rest artifact authentication failed.") from exc
