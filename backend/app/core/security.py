"""
TRACE-TEL — Security primitives.

Provides:
  - Argon2id password hashing / verification (via argon2-cffi)
  - JWT access + refresh token creation / decoding (via PyJWT, HS256)
  - SHA-256 audit entry hash computation (hash-chain building block)
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import HTTPException, status
import jwt
from jwt.exceptions import PyJWTError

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
# Token revocation & sliding-window IP rate limiter (thread-safe in-memory)
# ---------------------------------------------------------------------------

_STATE_LOCK = threading.Lock()
_REVOKED_TOKENS: dict[str, float] = {}
_RATE_LIMIT_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_MAX_RATE_LIMIT_BUCKETS = 10_000
_RATE_LIMIT_CALLS = 0


def revoke_token(jti: str | None, exp_ts: float | int | None = None) -> None:
    """Record a JWT ``jti`` as revoked until its expiration timestamp."""
    if not jti:
        return
    now = time.time()
    expiry = float(exp_ts) if exp_ts is not None else now + (
        settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600
    )
    with _STATE_LOCK:
        # Prune expired entries opportunistically to keep memory bounded
        expired = [k for k, v in _REVOKED_TOKENS.items() if v <= now]
        for k in expired:
            del _REVOKED_TOKENS[k]
        _REVOKED_TOKENS[jti] = expiry


def is_token_revoked(jti: str | None) -> bool:
    """Return True if *jti* has been explicitly revoked and has not yet expired."""
    if not jti:
        return False
    now = time.time()
    with _STATE_LOCK:
        exp = _REVOKED_TOKENS.get(jti)
        if exp is None:
            return False
        if exp <= now:
            del _REVOKED_TOKENS[jti]
            return False
        return True


def clear_revoked_tokens() -> None:
    """Clear all in-memory token revocations (used by automated tests)."""
    with _STATE_LOCK:
        _REVOKED_TOKENS.clear()


def check_rate_limit(key: str, max_attempts: int, window_seconds: int = 60) -> bool:
    """Record one attempt for *key* and return True if allowed within *max_attempts*."""
    global _RATE_LIMIT_CALLS
    if max_attempts <= 0:
        return True
    now = time.monotonic()
    cutoff = now - window_seconds
    with _STATE_LOCK:
        _RATE_LIMIT_CALLS += 1
        if _RATE_LIMIT_CALLS % 256 == 0 or len(_RATE_LIMIT_BUCKETS) >= _MAX_RATE_LIMIT_BUCKETS:
            expired_keys = [
                bucket_key
                for bucket_key, bucket in _RATE_LIMIT_BUCKETS.items()
                if not bucket or bucket[-1] <= cutoff
            ]
            for bucket_key in expired_keys:
                del _RATE_LIMIT_BUCKETS[bucket_key]
        if key not in _RATE_LIMIT_BUCKETS and len(_RATE_LIMIT_BUCKETS) >= _MAX_RATE_LIMIT_BUCKETS:
            return False
        bucket = _RATE_LIMIT_BUCKETS[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= max_attempts:
            return False
        bucket.append(now)
        return True


def clear_rate_limits() -> None:
    """Clear all in-memory rate-limit buckets (used by automated tests)."""
    global _RATE_LIMIT_CALLS
    with _STATE_LOCK:
        _RATE_LIMIT_BUCKETS.clear()
        _RATE_LIMIT_CALLS = 0


def _extract_token_jti_exp(token: str) -> tuple[str | None, float | int | None]:
    """Best-effort extraction of (jti, exp) from a valid token for revocation."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGORITHM])
    except PyJWTError:
        return None, None
    return payload.get("jti"), payload.get("exp")


# ---------------------------------------------------------------------------
# JWT utilities
# ---------------------------------------------------------------------------

def create_access_token(data: dict[str, Any]) -> str:
    """
    Create a signed JWT access token.

    *data* is merged with standard claims (``exp``, ``iat``, ``jti``, ``type``).
    Expires in ``settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES`` minutes.
    """
    now = datetime.now(tz=timezone.utc)
    expire = now + timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {
        **data,
        "jti": uuid.uuid4().hex,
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
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": expire,
        "type": "refresh",
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=ALGORITHM)


def decode_token(token: str) -> dict[str, Any]:
    """
    Decode and verify a JWT token.

    Raises ``HTTPException(401)`` if the token is invalid, expired, revoked,
    or has an unexpected signature.
    """
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGORITHM])
    except PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if is_token_revoked(payload.get("jti")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has been revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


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
