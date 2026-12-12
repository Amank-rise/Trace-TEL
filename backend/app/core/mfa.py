"""
TRACE-TEL — Offline RFC 6238 TOTP Two-Factor Authentication (2FA).

Pure Python standard-library implementation (HMAC-SHA1, 30s time step, 6 digits).
Per-user MFA enrollment state is stored encrypted at rest via AES-256-GCM under
``{VAULT_PATH}/.mfa/{user_id}.enc`` so it requires zero external services and
survives restarts cleanly.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.config import settings
from app.core.crypto import decrypt_at_rest, encrypt_at_rest


def generate_totp_secret() -> str:
    """Return a random 160-bit Base32 secret (no padding) for authenticator apps."""
    raw = secrets.token_bytes(20)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _totp_at(secret: str, counter: int, digits: int = 6) -> str:
    padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)


def verify_totp_code(
    secret: str,
    code: str,
    window: int = 1,
    timestamp: float | None = None,
) -> bool:
    """Verify a 6-digit RFC 6238 TOTP *code* allowing +/- *window* 30s steps."""
    cleaned = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(cleaned) != 6:
        return False
    now = int(timestamp if timestamp is not None else time.time())
    current_step = now // 30
    for delta in range(-window, window + 1):
        expected = _totp_at(secret, current_step + delta)
        if hmac.compare_digest(expected, cleaned):
            return True
    return False


def build_otpauth_uri(username: str, secret: str, issuer: str = "TRACE-TEL") -> str:
    """Return an ``otpauth://`` provisioning URI for offline QR/manual setup."""
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&digits=6&period=30"


def _mfa_path(user_id: uuid.UUID) -> Path:
    return Path(settings.VAULT_PATH) / ".mfa" / f"{user_id}.enc"


def get_mfa_record(user_id: uuid.UUID) -> dict[str, Any] | None:
    """Load and decrypt a user's MFA enrollment record, or return None."""
    path = _mfa_path(user_id)
    if not path.is_file():
        return None
    aad = f"mfa:{user_id}".encode("utf-8")
    try:
        raw = decrypt_at_rest(path.read_bytes(), aad=aad)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (ValueError, json.JSONDecodeError, OSError):
        return None


def save_mfa_record(user_id: uuid.UUID, secret: str, enabled: bool) -> None:
    """Persist a user's TOTP secret inside an authenticated AES-256-GCM envelope."""
    path = _mfa_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    aad = f"mfa:{user_id}".encode("utf-8")
    payload = json.dumps({"secret": secret, "enabled": enabled}).encode("utf-8")
    sealed = encrypt_at_rest(payload, aad=aad)
    tmp_path = path.with_name(f".{user_id}.{secrets.token_hex(6)}.tmp")
    try:
        tmp_path.write_bytes(sealed)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def delete_mfa_record(user_id: uuid.UUID) -> None:
    """Remove a user's MFA enrollment record."""
    _mfa_path(user_id).unlink(missing_ok=True)
