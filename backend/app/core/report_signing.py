"""Local Ed25519 signing for report manifests and final report artifacts."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from app.config import settings


def canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _key_path() -> Path:
    return Path(settings.REPORT_SIGNING_KEY_PATH).expanduser().resolve()


def _load_or_create_private_key() -> Ed25519PrivateKey:
    path = _key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError("The configured report signing key could not be loaded.") from exc
        if not isinstance(key, Ed25519PrivateKey):
            raise RuntimeError("The configured report signing key is not Ed25519.")
        return key

    key = Ed25519PrivateKey.generate()
    encoded = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as target:
            target.write(encoded)
            target.flush()
            os.fsync(target.fileno())
    except FileExistsError:
        return _load_or_create_private_key()
    except OSError as exc:
        raise RuntimeError("The report signing key could not be persisted securely.") from exc
    try:
        os.chmod(path, 0o600)
    except OSError:
        if os.name != "nt":
            raise
    return key


def initialize_report_signing_key() -> str:
    """Create or validate the persistent signing key during application startup."""
    private_key = _load_or_create_private_key()
    public_key_pem = _public_key_bytes(private_key.public_key())
    return hashlib.sha256(public_key_pem).hexdigest()


def trusted_signing_key_fingerprint() -> str:
    """Return the fingerprint this installation is configured to trust."""
    configured = settings.REPORT_SIGNING_TRUSTED_FINGERPRINT
    if configured:
        return configured.strip().lower()
    return initialize_report_signing_key()


def _public_key_bytes(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def sign_bytes(payload: bytes) -> dict[str, str]:
    private_key = _load_or_create_private_key()
    public_key_pem = _public_key_bytes(private_key.public_key())
    return {
        "algorithm": "Ed25519",
        "key_fingerprint_sha256": hashlib.sha256(public_key_pem).hexdigest(),
        "public_key_pem_base64": base64.b64encode(public_key_pem).decode("ascii"),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "signature_base64": base64.b64encode(private_key.sign(payload)).decode("ascii"),
    }


def sign_manifest(manifest: dict[str, Any]) -> dict[str, str]:
    signed_payload = {
        key: value
        for key, value in manifest.items()
        if key not in {"digital_signature", "artifact_signature"}
    }
    return sign_bytes(canonical_json(signed_payload))


def verify_signature(
    payload: bytes,
    signature_record: dict[str, Any],
    expected_fingerprint: str | None = None,
) -> bool:
    try:
        if signature_record.get("algorithm") != "Ed25519":
            return False
        public_key_pem = base64.b64decode(
            signature_record["public_key_pem_base64"],
            validate=True,
        )
        signature = base64.b64decode(
            signature_record["signature_base64"],
            validate=True,
        )
        public_key = serialization.load_pem_public_key(public_key_pem)
        if not isinstance(public_key, Ed25519PublicKey):
            return False
        fingerprint = hashlib.sha256(public_key_pem).hexdigest()
        if fingerprint != signature_record["key_fingerprint_sha256"]:
            return False
        if expected_fingerprint and fingerprint != expected_fingerprint.lower():
            return False
        if hashlib.sha256(payload).hexdigest() != signature_record["payload_sha256"]:
            return False
        public_key.verify(signature, payload)
        return True
    except (KeyError, ValueError, TypeError, InvalidSignature):
        return False
