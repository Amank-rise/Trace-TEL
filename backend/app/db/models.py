"""
TRACE-TEL — SQLAlchemy ORM models for all 10 control-plane tables.

All models mirror the Alembic migration `001_initial_schema` exactly.
Use `Mapped` + `mapped_column` (SQLAlchemy 2.0 style) for full type safety.

Dialect compatibility
---------------------
PostgreSQL-specific column types (UUID, JSONB, INET) are wrapped with
SQLAlchemy's ``TypeDecorator`` shims so that tests running against SQLite
(aiosqlite) work without modification.  On PostgreSQL the native dialect
types are used automatically through SQLAlchemy's type affinity system.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import JSON as _JSON
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import JSONB as PG_JSONB
from sqlalchemy.dialects.postgresql import INET as PG_INET
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func
from sqlalchemy.types import TypeDecorator, CHAR

from app.db.base import Base

# ---------------------------------------------------------------------------
# Dialect-aware column type helpers
# ---------------------------------------------------------------------------


class UUIDType(TypeDecorator):
    """Store UUID as CHAR(36) on SQLite, native UUID on PostgreSQL."""

    impl = CHAR(36)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value  # asyncpg handles UUID natively
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


class JSONType(TypeDecorator):
    """Store JSON as native JSONB on PostgreSQL, TEXT-backed JSON on SQLite."""

    impl = _JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_JSONB())
        return dialect.type_descriptor(_JSON())


class INETType(TypeDecorator):
    """Store INET as VARCHAR(45) on SQLite, native INET on PostgreSQL."""

    impl = String(45)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_INET())
        return dialect.type_descriptor(String(45))

    def process_bind_param(self, value, dialect):
        return value

    def process_result_value(self, value, dialect):
        return None if value is None else str(value)


class TZDateTime(TypeDecorator):
    """
    Timezone-aware datetime stored as TIMESTAMPTZ on PostgreSQL and as a
    UTC ISO string on SQLite.
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        from sqlalchemy import TIMESTAMP as _TS
        if dialect.name == "postgresql":
            return dialect.type_descriptor(_TS(timezone=True))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, datetime) and value.tzinfo is None:
            from datetime import timezone
            return value.replace(tzinfo=timezone.utc)
        return value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, datetime) and value.tzinfo is None:
            from datetime import timezone
            return value.replace(tzinfo=timezone.utc)
        return value


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------
class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('ADMIN','SUPERVISOR','INVESTIGATOR','AUDITOR')",
            name="ck_users_role",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    username: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    failed_attempts: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    locked_until: Mapped[Optional[datetime]] = mapped_column(
        TZDateTime(), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    # relationships
    created_cases: Mapped[list["Case"]] = relationship(
        "Case", back_populates="creator", foreign_keys="Case.created_by"
    )
    case_memberships: Mapped[list["CaseMember"]] = relationship(
        "CaseMember", back_populates="user"
    )
    uploaded_files: Mapped[list["EvidenceFile"]] = relationship(
        "EvidenceFile", back_populates="uploader", foreign_keys="EvidenceFile.uploaded_by"
    )
    authored_notes: Mapped[list["AnalystNote"]] = relationship(
        "AnalystNote", back_populates="author"
    )


# ---------------------------------------------------------------------------
# cases
# ---------------------------------------------------------------------------
class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        CheckConstraint("status IN ('OPEN','REVIEW','ARCHIVED')", name="ck_cases_status"),
    )

    case_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    case_number: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUIDType(),
        ForeignKey("users.user_id", ondelete="SET NULL", name="fk_cases_created_by"),
        nullable=True,
    )
    retention_until: Mapped[Optional[datetime]] = mapped_column(
        TZDateTime(), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    # relationships
    creator: Mapped[Optional["User"]] = relationship(
        "User", back_populates="created_cases", foreign_keys=[created_by]
    )
    members: Mapped[list["CaseMember"]] = relationship(
        "CaseMember", back_populates="case", cascade="all, delete-orphan"
    )
    evidence_files: Mapped[list["EvidenceFile"]] = relationship(
        "EvidenceFile", back_populates="case"
    )
    findings: Mapped[list["CorrelationFinding"]] = relationship(
        "CorrelationFinding", back_populates="case", cascade="all, delete-orphan"
    )
    notes: Mapped[list["AnalystNote"]] = relationship(
        "AnalystNote", back_populates="case", cascade="all, delete-orphan"
    )
    reports: Mapped[list["Report"]] = relationship(
        "Report", back_populates="case"
    )


# ---------------------------------------------------------------------------
# case_members
# ---------------------------------------------------------------------------
class CaseMember(Base):
    __tablename__ = "case_members"
    __table_args__ = (
        CheckConstraint(
            "case_role IN ('LEAD','ANALYST','VIEWER')", name="ck_case_members_role"
        ),
    )

    case_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey("cases.case_id", ondelete="CASCADE", name="fk_case_members_case"),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey("users.user_id", ondelete="CASCADE", name="fk_case_members_user"),
        primary_key=True,
    )
    case_role: Mapped[str] = mapped_column(String(20), nullable=False, default="VIEWER")
    assigned_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    # relationships
    case: Mapped["Case"] = relationship("Case", back_populates="members")
    user: Mapped["User"] = relationship("User", back_populates="case_memberships")


# ---------------------------------------------------------------------------
# parser_templates
# ---------------------------------------------------------------------------
class ParserTemplate(Base):
    __tablename__ = "parser_templates"
    __table_args__ = (
        CheckConstraint(
            "dataset_type IN ('CDR','IPDR','TOWER')",
            name="ck_parser_templates_dataset_type",
        ),
    )

    template_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    template_name: Mapped[str] = mapped_column(String(255), nullable=False)
    operator_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    dataset_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    header_row_index: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    delimiter: Mapped[str] = mapped_column(String(10), nullable=False, default=",")
    column_mapping_json: Mapped[dict[str, Any]] = mapped_column(JSONType(), nullable=False)
    timestamp_format: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    timezone_default: Mapped[str] = mapped_column(
        String(50), nullable=False, default="Asia/Kolkata"
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUIDType(),
        ForeignKey(
            "users.user_id", ondelete="SET NULL", name="fk_parser_templates_created_by"
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    evidence_files: Mapped[list["EvidenceFile"]] = relationship(
        "EvidenceFile", back_populates="template"
    )


# ---------------------------------------------------------------------------
# evidence_files
# ---------------------------------------------------------------------------
class EvidenceFile(Base):
    __tablename__ = "evidence_files"
    __table_args__ = (
        UniqueConstraint("case_id", "sha256_hash", name="uq_evidence_files_case_hash"),
        CheckConstraint(
            "dataset_type IN ('CDR','IPDR','TOWER','CELL_SITE')",
            name="ck_evidence_files_dataset_type",
        ),
    )

    file_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey("cases.case_id", ondelete="RESTRICT", name="fk_evidence_files_case"),
        nullable=False,
    )
    original_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    vault_storage_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    dataset_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    template_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUIDType(),
        ForeignKey(
            "parser_templates.template_id",
            ondelete="SET NULL",
            name="fk_evidence_files_template",
        ),
        nullable=True,
    )
    parser_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    total_rows: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    valid_rows: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    duplicate_rows: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    error_rows: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    quality_report_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType(), nullable=True
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey(
            "users.user_id", ondelete="RESTRICT", name="fk_evidence_files_uploaded_by"
        ),
        nullable=False,
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    case: Mapped["Case"] = relationship("Case", back_populates="evidence_files")
    template: Mapped[Optional["ParserTemplate"]] = relationship(
        "ParserTemplate", back_populates="evidence_files"
    )
    uploader: Mapped["User"] = relationship(
        "User", back_populates="uploaded_files", foreign_keys=[uploaded_by]
    )


# ---------------------------------------------------------------------------
# cell_site_reference
# ---------------------------------------------------------------------------
class CellSiteReference(Base):
    __tablename__ = "cell_site_reference"
    __table_args__ = (
        CheckConstraint(
            "verification_status IN ('VERIFIED','UNVERIFIED','ESTIMATED')",
            name="ck_cell_site_verification_status",
        ),
    )

    cell_id_norm: Mapped[str] = mapped_column(String(100), primary_key=True)
    global_cell_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    radio_technology: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    source_evidence_file_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUIDType(),
        ForeignKey(
            "evidence_files.file_id",
            ondelete="RESTRICT",
            name="fk_cell_site_source_evidence",
        ),
        nullable=True,
    )
    physical_cell_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    source_sample_count: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    source_created_epoch: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    source_updated_epoch: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    mcc: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    mnc: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    lac_tac: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    cell_number: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(Float(precision=53), nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float(precision=53), nullable=True)
    azimuth_deg: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    beamwidth_deg: Mapped[int] = mapped_column(Integer(), nullable=False, default=120)
    estimated_range_m: Mapped[int] = mapped_column(Integer(), nullable=False, default=1500)
    operator: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    site_address: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    source_provenance: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    verification_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="UNVERIFIED"
    )
    verified_date: Mapped[Optional[date]] = mapped_column(Date(), nullable=True)


# ---------------------------------------------------------------------------
# correlation_findings
# ---------------------------------------------------------------------------
class CorrelationFinding(Base):
    __tablename__ = "correlation_findings"
    __table_args__ = (
        UniqueConstraint(
            "case_id", "rule_code", "primary_entity", "secondary_entity",
            name="uq_correlation_findings_key",
        ),
        CheckConstraint(
            "analyst_status IN ('UNVERIFIED','RELEVANT','REQUIRES_VERIFICATION','NOT_RELEVANT')",
            name="ck_correlation_findings_analyst_status",
        ),
    )

    finding_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey(
            "cases.case_id", ondelete="CASCADE", name="fk_correlation_findings_case"
        ),
        nullable=False,
    )
    rule_code: Mapped[str] = mapped_column(String(50), nullable=False)
    rule_description: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    rule_params_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType(), nullable=True
    )
    primary_entity: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    secondary_entity: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    time_delta_sec: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    confidence_note: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    source_refs_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType(), nullable=True
    )
    analyst_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="UNVERIFIED"
    )
    analyst_note: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    reviewed_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUIDType(),
        ForeignKey(
            "users.user_id",
            ondelete="SET NULL",
            name="fk_correlation_findings_reviewed_by",
        ),
        nullable=True,
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        TZDateTime(), nullable=True
    )

    case: Mapped["Case"] = relationship("Case", back_populates="findings")
    reviewer: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[reviewed_by]
    )


# ---------------------------------------------------------------------------
# analyst_notes
# ---------------------------------------------------------------------------
class AnalystNote(Base):
    __tablename__ = "analyst_notes"

    note_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey("cases.case_id", ondelete="CASCADE", name="fk_analyst_notes_case"),
        nullable=False,
    )
    entity_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    entity_value: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    note_text: Mapped[str] = mapped_column(Text(), nullable=False)
    is_bookmarked: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey(
            "users.user_id", ondelete="RESTRICT", name="fk_analyst_notes_author"
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    case: Mapped["Case"] = relationship("Case", back_populates="notes")
    author: Mapped["User"] = relationship("User", back_populates="authored_notes")


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------
class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint("report_type IN ('PDF','XLSX')", name="ck_reports_report_type"),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(), primary_key=True, default=uuid.uuid4
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey("cases.case_id", ondelete="RESTRICT", name="fk_reports_case"),
        nullable=False,
    )
    report_type: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    filter_snapshot_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType(), nullable=True
    )
    report_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    storage_path: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    manifest_json: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType(), nullable=True
    )
    generated_by: Mapped[uuid.UUID] = mapped_column(
        UUIDType(),
        ForeignKey(
            "users.user_id", ondelete="RESTRICT", name="fk_reports_generated_by"
        ),
        nullable=False,
    )
    app_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    generated_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )

    case: Mapped["Case"] = relationship("Case", back_populates="reports")
    generator: Mapped["User"] = relationship("User", foreign_keys=[generated_by])


# ---------------------------------------------------------------------------
# audit_logs  (append-only — immutability enforced by DB trigger on PostgreSQL)
# ---------------------------------------------------------------------------
class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('SUCCESS','DENIED','ERROR')", name="ck_audit_logs_outcome"
        ),
    )

    seq_id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    event_time_utc: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, server_default=func.now()
    )
    actor_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUIDType(), nullable=True
    )
    actor_username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    actor_role: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    client_ip: Mapped[Optional[str]] = mapped_column(INETType(), nullable=True)
    action_type: Mapped[str] = mapped_column(String(100), nullable=False)
    target_resource: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    outcome: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    context_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType(), nullable=False, default=dict
    )
    prev_entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
