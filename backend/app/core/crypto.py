"""
TRACE-TEL — Transparent AES-256-GCM at-rest encryption for vault, Parquet, and report files.

Envelope format:
    b"TTENC1\\x00" (7 bytes) || 12-byte nonce || AES-256-GCM ciphertext + 16-byte tag

When ``settings.ENCRYPT_AT_REST`` is enabled, new artifacts are written inside an
authenticated AEAD envelope bound to the owning case ID as Associated Authenticated Data (AAD).
Reads seamlessly handle legacy unencrypted blobs (without the ``TTENC1\\x00`` header) so
previously ingested case files remain readable.
"""
from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import settings

ENVELOPE_MAGIC = b"TTENC1\x00"
_NONCE_BYTES = 12
_TAG_BYTES = 16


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


def encrypt_at_rest(plaintext: bytes, aad: bytes = b"") -> bytes:
    """Encrypt *plaintext* with AES-256-GCM when ``ENCRYPT_AT_REST`` is enabled."""
    if not settings.ENCRYPT_AT_REST:
        return plaintext
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(_derive_storage_key()).encrypt(nonce, plaintext, aad)
    return ENVELOPE_MAGIC + nonce + ciphertext


def decrypt_at_rest(blob: bytes, aad: bytes = b"") -> bytes:
    """Decrypt an ``ENVELOPE_MAGIC`` blob, or return legacy unencrypted *blob* as-is."""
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
