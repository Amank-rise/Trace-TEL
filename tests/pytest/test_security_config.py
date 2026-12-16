"""Tests for fail-closed security configuration."""
from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault(
    "JWT_SECRET",
    "9f3c2a8b7d1e4f605a6c8b2d3e7f1904a5b6c7d8e9f01234ab56cd78ef9012ab",
)

from app.config import Settings


def _settings(**overrides: str | bool) -> Settings:
    values: dict[str, str | bool] = {
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "JWT_SECRET": "9f3c2a8b7d1e4f605a6c8b2d3e7f1904a5b6c7d8e9f01234ab56cd78ef9012ab",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_settings_reject_database_template_credentials() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        _settings(DATABASE_URL="postgresql://user:CHANGE_ME@localhost/db")


def test_settings_reject_placeholder_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        _settings(JWT_SECRET="CHANGE_THIS_TO_A_RANDOM_SECRET_THAT_IS_LONG_ENOUGH")


def test_settings_rejects_short_or_non_hex_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        _settings(JWT_SECRET="this-is-a-valid-test-secret-with-at-least-32-characters")


def test_cors_rejects_wildcard_and_nonlocal_origins() -> None:
    with pytest.raises(ValidationError, match="ALLOWED_ORIGINS"):
        _settings(ALLOWED_ORIGINS=["*"])
    with pytest.raises(ValidationError, match="ALLOWED_ORIGINS"):
        _settings(ALLOWED_ORIGINS=["https://example.invalid"])


def test_cookie_security_defaults_to_secure() -> None:
    assert _settings().AUTH_COOKIE_SECURE is True


def test_initial_admin_password_has_no_default() -> None:
    assert _settings().INITIAL_ADMIN_PASSWORD is None


def test_loopback_development_must_explicitly_disable_secure_cookie() -> None:
    assert _settings(AUTH_COOKIE_SECURE=False).AUTH_COOKIE_SECURE is False


def test_settings_reject_placeholder_storage_encryption_key() -> None:
    with pytest.raises(ValidationError, match="STORAGE_ENCRYPTION_KEY"):
        _settings(STORAGE_ENCRYPTION_KEY="CHANGE_THIS_TO_A_RANDOM_SECRET_THAT_IS_LONG_ENOUGH")


def test_api_docs_disabled_by_default() -> None:
    assert _settings().EXPOSE_API_DOCS is False
