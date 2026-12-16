"""
TRACE-TEL Application Configuration
Reads all settings from environment variables / .env file using pydantic-settings.
"""
from pathlib import Path
from typing import List
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # Database
    # ------------------------------------------------------------------ #
    DATABASE_URL: str
    MIGRATION_DATABASE_URL: str | None = None

    # ------------------------------------------------------------------ #
    # Security
    # ------------------------------------------------------------------ #
    JWT_SECRET: str
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    ACCOUNT_LOCKOUT_ATTEMPTS: int = 5
    LOGIN_RATE_LIMIT_PER_MINUTE: int = 20
    AUTH_COOKIE_SECURE: bool = True
    INITIAL_ADMIN_PASSWORD: str | None = None
    ENCRYPT_AT_REST: bool = False
    STORAGE_ENCRYPTION_KEY: str | None = None
    EXPOSE_API_DOCS: bool = False
    TRUSTED_PROXY_IPS: List[str] = ["127.0.0.1", "::1"]
    MASK_PII_FOR_VIEWERS: bool = True
    STRICT_ADMIN_CASE_ISOLATION: bool = False
    REQUIRE_SUPERVISOR_EXPORT: bool = False
    REQUIRE_MFA_FOR_PRIVILEGED_ROLES: bool = False

    @field_validator("DATABASE_URL")
    @classmethod
    def database_url_must_not_use_placeholder(cls, v: str) -> str:
        if (
            not v.strip()
            or "change_me" in v.lower()
            or "tracetel_secure_pw" in v.lower()
        ):
            raise ValueError(
                "DATABASE_URL must contain configured credentials, not a template value"
            )
        return v

    @field_validator("JWT_SECRET")
    @classmethod
    def jwt_secret_min_length(cls, v: str) -> str:
        if (
            len(v) != 64
            or any(char not in "0123456789abcdefABCDEF" for char in v)
            or len(set(v.lower())) < 12
            or v.strip().lower().startswith("change_this")
        ):
            raise ValueError(
                "JWT_SECRET must be a non-placeholder 64-character hexadecimal secret"
            )
        return v

    @field_validator("STORAGE_ENCRYPTION_KEY")
    @classmethod
    def storage_key_min_length(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        stripped = v.strip()
        if len(stripped) < 32 or stripped.lower().startswith("change_this"):
            raise ValueError(
                "STORAGE_ENCRYPTION_KEY must be a non-placeholder secret of at least 32 characters"
            )
        return stripped

    # ------------------------------------------------------------------ #
    # Storage paths
    # ------------------------------------------------------------------ #
    VAULT_PATH: str = "./data/vault"
    DUCKDB_PATH: str = "./data/analytical"
    REPORT_PATH: str = "./data/reports"
    REPORT_SIGNING_KEY_PATH: str = "./data/keys/report-signing-ed25519.pem"
    REPORT_SIGNING_TRUSTED_FINGERPRINT: str | None = None

    # ------------------------------------------------------------------ #
    # Application metadata
    # ------------------------------------------------------------------ #
    APP_VERSION: str = "1.0.0"

    # ------------------------------------------------------------------ #
    # CORS — localhost origins only (forensic requirement: never wildcard)
    # ------------------------------------------------------------------ #
    ALLOWED_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    # ------------------------------------------------------------------ #
    # Upload limits
    # ------------------------------------------------------------------ #
    MAX_UPLOAD_SIZE_MB: int = Field(default=500, ge=1, le=500)

    @field_validator("ALLOWED_ORIGINS")
    @classmethod
    def cors_origins_must_be_exact_local_origins(cls, origins: List[str]) -> List[str]:
        if not origins:
            raise ValueError("ALLOWED_ORIGINS must contain at least one local origin.")
        allowed_hosts = {"localhost", "127.0.0.1", "::1"}
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                origin == "*"
                or parsed.scheme not in {"http", "https"}
                or parsed.hostname not in allowed_hosts
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "ALLOWED_ORIGINS may contain only exact localhost, 127.0.0.1, "
                    "or ::1 origins without paths."
                )
        return origins


# Single global instance — imported by all modules
settings = Settings()
