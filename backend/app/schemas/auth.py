"""
TRACE-TEL — Pydantic v2 request/response schemas for auth, users, and cases.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


# ---------------------------------------------------------------------------
# Auth schemas
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=1)
    totp_code: Optional[str] = Field(default=None, max_length=12)


class MfaStatusResponse(BaseModel):
    enabled: bool


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaCodeRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=12)


class TokenResponse(BaseModel):
    """
    Returned by POST /auth/login.
    Authentication tokens are only returned through HttpOnly cookies.
    """
    token_type: str = "bearer"
    user_id: uuid.UUID
    username: str
    role: str


class RefreshResponse(BaseModel):
    token_type: str = "bearer"


# ---------------------------------------------------------------------------
# User schemas
# ---------------------------------------------------------------------------

class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=100)
    password: str = Field(..., min_length=10, max_length=128)
    full_name: Optional[str] = Field(None, max_length=255)
    role: str = Field(..., pattern="^(ADMIN|SUPERVISOR|INVESTIGATOR|AUDITOR)$")

    @field_validator("password")
    @classmethod
    def password_complexity(cls, v: str) -> str:
        """
        Enforce a minimal password policy.
        At least 10 characters (already enforced by min_length),
        must contain at least one digit and one letter.
        """
        if not any(c.isdigit() for c in v):
            raise ValueError("Password must contain at least one digit.")
        if not any(c.isalpha() for c in v):
            raise ValueError("Password must contain at least one letter.")
        return v


class UserResponse(BaseModel):
    model_config = {"from_attributes": True}

    user_id: uuid.UUID
    username: str
    full_name: Optional[str]
    role: str
    is_active: bool
    created_at: datetime


# ---------------------------------------------------------------------------
# Case schemas
# ---------------------------------------------------------------------------

class CaseCreate(BaseModel):
    case_number: str = Field(..., min_length=1, max_length=100)
    title: str = Field(..., min_length=1, max_length=500)
    description: Optional[str] = Field(None)
    retention_until: Optional[datetime] = Field(None)


class CaseBackupRequest(BaseModel):
    password: str = Field(..., min_length=16, max_length=1024)


class CaseResponse(BaseModel):
    model_config = {"from_attributes": True}

    case_id: uuid.UUID
    case_number: str
    title: str
    status: str
    created_by: Optional[uuid.UUID]
    created_at: datetime


class AddCaseMemberRequest(BaseModel):
    user_id: uuid.UUID
    case_role: str = Field(..., pattern="^(LEAD|ANALYST|VIEWER)$")


# ---------------------------------------------------------------------------
# Audit log schemas
# ---------------------------------------------------------------------------

class AuditLogResponse(BaseModel):
    model_config = {"from_attributes": True}

    seq_id: int
    event_time_utc: datetime
    actor_id: Optional[uuid.UUID]
    actor_username: Optional[str]
    actor_role: Optional[str]
    client_ip: Optional[str]
    action_type: str
    target_resource: Optional[str]
    outcome: Optional[str]
    context_json: dict
    prev_entry_hash: str
    entry_hash: str

    @field_validator("client_ip", mode="before")
    @classmethod
    def coerce_client_ip(cls, value: Any) -> Optional[str]:
        return None if value is None else str(value)


class AuditVerifyResponse(BaseModel):
    chain_intact: bool
    total_entries: int
    broken_at_seq_id: Optional[int] = None


class AnalystNoteCreate(BaseModel):
    entity_type: Optional[str] = Field(default=None, max_length=50)
    entity_value: Optional[str] = Field(default=None, max_length=500)
    note_text: str = Field(..., min_length=1, max_length=5000)
    is_bookmarked: bool = False


class AnalystNotePatch(BaseModel):
    is_bookmarked: Optional[bool] = None
    note_text: Optional[str] = Field(default=None, min_length=1, max_length=5000)


class AnalystNoteResponse(BaseModel):
    note_id: uuid.UUID
    case_id: uuid.UUID
    entity_type: Optional[str]
    entity_value: Optional[str]
    note_text: str
    is_bookmarked: bool
    author_id: uuid.UUID
    author_username: Optional[str] = None
    created_at: datetime
