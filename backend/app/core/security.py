"""
TRACE-TEL — Security primitives.

Provides:
  - Argon2id password hashing / verification (via argon2-cffi)
  - JWT access + refresh token creation / decoding (via python-jose, HS256)
  - SHA-256 audit entry hash computation (hash-chain building block)
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import HTTPException, status
from jose import JWTError, jwt

from app.config import settings

# ---------------------------------------------------------------------------
# Argon2id password hasher — time_cost=2, memory_cost=65536 (64 MiB), parallelism=2
# These are the OWASP-recommended Argon2id parameters for interactive logins.
# ---------------------------------------------------------------------------
_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)

ALGORITHM = "HS256"


# ---------------------------------------------------------------------------
# Password utilities
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """Return an Argon2id hash of *password*."""
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    """
    Verify *password* against *stored_hash*.
    Returns ``True`` on match, ``False`` on mismatch.
    Raises nothing — all argon2 exceptions are caught internally.
    """
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    """Return True if the stored hash uses outdated parameters and should be rehashed."""
    return _ph.check_needs_rehash(stored_hash)


# ---------------------------------------------------------------------------
# JWT utilities
# ---------------------------------------------------------------------------

def create_access_token(data: dict[str, Any]) -> str:
    """
    Create a signed JWT access token.

    *data* is merged with standard claims (``exp``, ``iat``, ``type``).
    Expires in ``settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES`` minutes.
    """
    now = datetime.now(tz=timezone.utc)
    expire = now + timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {
        **data,
        "iat": now,
        "exp": expire,
        "type": "access",
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=ALGORITHM)


def create_refresh_token(data: dict[str, Any]) -> str:
    """
    Create a signed JWT refresh token.

    Expires in ``settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS`` days.
    """
    now = datetime.now(tz=timezone.utc)
    expire = now + timedelta(
        minutes=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60
    )
    payload = {
        **data,
        "iat": now,
        "exp": expire,
        "type": "refresh",
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=ALGORITHM)


def decode_token(token: str) -> dict[str, Any]:
    """
    Decode and verify a JWT token.

    Raises ``HTTPException(401)`` if the token is invalid, expired, or
    has an unexpected signature.
    """
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGORITHM])
        return payload
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


# ---------------------------------------------------------------------------
# Audit chain hash
# ---------------------------------------------------------------------------

def compute_audit_entry_hash(
    seq_id: int,
    event_time_utc: datetime,
    actor_id: str | None,
    action_type: str,
    target_resource: str | None,
    outcome: str,
    context_json: dict[str, Any],
    prev_entry_hash: str,
) -> str:
    """
    Compute the SHA-256 hash for one audit log entry.

    Formula::

        SHA256(
            str(seq_id)
            + event_time_utc.isoformat()
            + (actor_id or '')
            + action_type
            + (target_resource or '')
            + outcome
            + canonical_json(context_json)
            + prev_entry_hash
        )

    *canonical_json* is ``json.dumps(context_json, sort_keys=True,
    separators=(',', ':'))`` — deterministic regardless of insertion order.

    The function is intentionally pure (no DB access) so that the verify
    endpoint can call the exact same function and produce identical hashes.
    """
    canonical = json.dumps(context_json, sort_keys=True, separators=(",", ":"))
    payload = (
        str(seq_id)
        + event_time_utc.isoformat()
        + (actor_id or "")
        + action_type
        + (target_resource or "")
        + outcome
        + canonical
        + prev_entry_hash
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
