"""Initial schema — all 10 TRACE-TEL tables, indexes, and immutability triggers.

Revision ID: 001_initial_schema
Revises:
Create Date: 2024-01-01 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # users
    # ------------------------------------------------------------------
    op.create_table(
        "users",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("username", sa.VARCHAR(100), nullable=False, unique=True),
        sa.Column("password_hash", sa.VARCHAR(255), nullable=False),
        sa.Column("full_name", sa.VARCHAR(255), nullable=True),
        sa.Column(
            "role", sa.VARCHAR(20), nullable=False,
            comment="ADMIN | SUPERVISOR | INVESTIGATOR | AUDITOR",
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("locked_until", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("role IN ('ADMIN','SUPERVISOR','INVESTIGATOR','AUDITOR')",
                           name="ck_users_role"),
    )

    # ------------------------------------------------------------------
    # cases
    # ------------------------------------------------------------------
    op.create_table(
        "cases",
        sa.Column("case_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("case_number", sa.VARCHAR(100), nullable=False, unique=True),
        sa.Column("title", sa.VARCHAR(500), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.VARCHAR(20), nullable=True,
                  server_default=sa.text("'OPEN'")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("retention_until", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["created_by"], ["users.user_id"],
                                name="fk_cases_created_by", ondelete="SET NULL"),
        sa.CheckConstraint("status IN ('OPEN','REVIEW','ARCHIVED')", name="ck_cases_status"),
    )

    # ------------------------------------------------------------------
    # case_members
    # ------------------------------------------------------------------
    op.create_table(
        "case_members",
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("case_role", sa.VARCHAR(20), nullable=True),
        sa.Column("assigned_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("case_id", "user_id", name="pk_case_members"),
        sa.ForeignKeyConstraint(["case_id"], ["cases.case_id"],
                                name="fk_case_members_case", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"],
                                name="fk_case_members_user", ondelete="CASCADE"),
        sa.CheckConstraint("case_role IN ('LEAD','ANALYST','VIEWER')",
                           name="ck_case_members_role"),
    )

    # ------------------------------------------------------------------
    # parser_templates
    # ------------------------------------------------------------------
    op.create_table(
        "parser_templates",
        sa.Column("template_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("template_name", sa.VARCHAR(255), nullable=False),
        sa.Column("operator_name", sa.VARCHAR(255), nullable=True),
        sa.Column("dataset_type", sa.VARCHAR(20), nullable=True),
        sa.Column("header_row_index", sa.Integer(), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("delimiter", sa.VARCHAR(10), nullable=False,
                  server_default=sa.text("','")),
        sa.Column("column_mapping_json", postgresql.JSONB(), nullable=False),
        sa.Column("timestamp_format", sa.VARCHAR(100), nullable=True),
        sa.Column("timezone_default", sa.VARCHAR(50), nullable=False,
                  server_default=sa.text("'Asia/Kolkata'")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["created_by"], ["users.user_id"],
                                name="fk_parser_templates_created_by", ondelete="SET NULL"),
        sa.CheckConstraint("dataset_type IN ('CDR','IPDR','TOWER')",
                           name="ck_parser_templates_dataset_type"),
    )

    # ------------------------------------------------------------------
    # evidence_files
    # ------------------------------------------------------------------
    op.create_table(
        "evidence_files",
        sa.Column("file_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("original_filename", sa.VARCHAR(500), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256_hash", sa.CHAR(64), nullable=False),
        sa.Column("vault_storage_path", sa.VARCHAR(1000), nullable=False),
        sa.Column("dataset_type", sa.VARCHAR(20), nullable=True),
        sa.Column("template_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("parser_version", sa.VARCHAR(50), nullable=True),
        sa.Column("total_rows", sa.Integer(), nullable=True),
        sa.Column("valid_rows", sa.Integer(), nullable=True),
        sa.Column("duplicate_rows", sa.Integer(), nullable=True),
        sa.Column("error_rows", sa.Integer(), nullable=True),
        sa.Column("quality_report_json", postgresql.JSONB(), nullable=True),
        sa.Column("uploaded_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("uploaded_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["case_id"], ["cases.case_id"],
                                name="fk_evidence_files_case", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["template_id"], ["parser_templates.template_id"],
                                name="fk_evidence_files_template", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["users.user_id"],
                                name="fk_evidence_files_uploaded_by", ondelete="RESTRICT"),
        sa.UniqueConstraint("case_id", "sha256_hash", name="uq_evidence_files_case_hash"),
        sa.CheckConstraint("dataset_type IN ('CDR','IPDR','TOWER')",
                           name="ck_evidence_files_dataset_type"),
    )

    # ------------------------------------------------------------------
    # cell_site_reference
    # ------------------------------------------------------------------
    op.create_table(
        "cell_site_reference",
        sa.Column("cell_id_norm", sa.VARCHAR(100), primary_key=True),
        sa.Column("mcc", sa.Integer(), nullable=True),
        sa.Column("mnc", sa.Integer(), nullable=True),
        sa.Column("lac_tac", sa.Integer(), nullable=True),
        sa.Column("cell_number", sa.BigInteger(), nullable=True),
        sa.Column("latitude", sa.Float(precision=53), nullable=True),
        sa.Column("longitude", sa.Float(precision=53), nullable=True),
        sa.Column("azimuth_deg", sa.Integer(), nullable=True),
        sa.Column("beamwidth_deg", sa.Integer(), nullable=False,
                  server_default=sa.text("120")),
        sa.Column("estimated_range_m", sa.Integer(), nullable=False,
                  server_default=sa.text("1500")),
        sa.Column("operator", sa.VARCHAR(100), nullable=True),
        sa.Column("site_address", sa.Text(), nullable=True),
        sa.Column("source_provenance", sa.VARCHAR(255), nullable=True),
        sa.Column("verification_status", sa.VARCHAR(20), nullable=True,
                  server_default=sa.text("'UNVERIFIED'")),
        sa.Column("verified_date", sa.Date(), nullable=True),
        sa.CheckConstraint(
            "verification_status IN ('VERIFIED','UNVERIFIED','ESTIMATED')",
            name="ck_cell_site_verification_status",
        ),
    )

    # ------------------------------------------------------------------
    # correlation_findings
    # ------------------------------------------------------------------
    op.create_table(
        "correlation_findings",
        sa.Column("finding_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rule_code", sa.VARCHAR(50), nullable=False),
        sa.Column("rule_description", sa.Text(), nullable=True),
        sa.Column("rule_params_json", postgresql.JSONB(), nullable=True),
        sa.Column("primary_entity", sa.VARCHAR(255), nullable=True),
        sa.Column("secondary_entity", sa.VARCHAR(255), nullable=True),
        sa.Column("time_delta_sec", sa.Integer(), nullable=True),
        sa.Column("confidence_note", sa.Text(), nullable=True),
        sa.Column("source_refs_json", postgresql.JSONB(), nullable=True),
        sa.Column("analyst_status", sa.VARCHAR(30), nullable=False,
                  server_default=sa.text("'UNVERIFIED'")),
        sa.Column("analyst_note", sa.Text(), nullable=True),
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["case_id"], ["cases.case_id"],
                                name="fk_correlation_findings_case", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.user_id"],
                                name="fk_correlation_findings_reviewed_by", ondelete="SET NULL"),
        sa.UniqueConstraint(
            "case_id", "rule_code", "primary_entity", "secondary_entity",
            name="uq_correlation_findings_key",
        ),
        sa.CheckConstraint(
            "analyst_status IN ('UNVERIFIED','RELEVANT','REQUIRES_VERIFICATION','NOT_RELEVANT')",
            name="ck_correlation_findings_analyst_status",
        ),
    )

    # ------------------------------------------------------------------
    # analyst_notes
    # ------------------------------------------------------------------
    op.create_table(
        "analyst_notes",
        sa.Column("note_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.VARCHAR(50), nullable=True),
        sa.Column("entity_value", sa.VARCHAR(500), nullable=True),
        sa.Column("note_text", sa.Text(), nullable=False),
        sa.Column("is_bookmarked", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("author_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["case_id"], ["cases.case_id"],
                                name="fk_analyst_notes_case", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.user_id"],
                                name="fk_analyst_notes_author", ondelete="RESTRICT"),
    )

    # ------------------------------------------------------------------
    # reports
    # ------------------------------------------------------------------
    op.create_table(
        "reports",
        sa.Column("report_id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("report_type", sa.VARCHAR(10), nullable=True),
        sa.Column("filter_snapshot_json", postgresql.JSONB(), nullable=True),
        sa.Column("report_sha256", sa.CHAR(64), nullable=True),
        sa.Column("manifest_json", postgresql.JSONB(), nullable=True),
        sa.Column("generated_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("app_version", sa.VARCHAR(50), nullable=True),
        sa.Column("generated_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["case_id"], ["cases.case_id"],
                                name="fk_reports_case", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["generated_by"], ["users.user_id"],
                                name="fk_reports_generated_by", ondelete="RESTRICT"),
        sa.CheckConstraint("report_type IN ('PDF','XLSX')", name="ck_reports_report_type"),
    )

    # ------------------------------------------------------------------
    # audit_logs  (append-only — immutability enforced by trigger below)
    # ------------------------------------------------------------------
    op.create_table(
        "audit_logs",
        sa.Column("seq_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("event_time_utc", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_username", sa.VARCHAR(255), nullable=True),
        sa.Column("actor_role", sa.VARCHAR(20), nullable=True),
        sa.Column("client_ip", postgresql.INET(), nullable=True),
        sa.Column("action_type", sa.VARCHAR(100), nullable=False),
        sa.Column("target_resource", sa.VARCHAR(500), nullable=True),
        sa.Column("outcome", sa.VARCHAR(20), nullable=True),
        sa.Column("context_json", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("prev_entry_hash", sa.CHAR(64), nullable=False),
        sa.Column("entry_hash", sa.CHAR(64), nullable=False),
        sa.CheckConstraint("outcome IN ('SUCCESS','DENIED','ERROR')",
                           name="ck_audit_logs_outcome"),
    )
    op.execute("""
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tracetel_app') THEN
        REVOKE UPDATE, DELETE, TRUNCATE ON TABLE audit_logs, reports FROM tracetel_app;
    END IF;
END
$$;
""")

    # ------------------------------------------------------------------
    # Indexes
    # ------------------------------------------------------------------
    op.create_index("idx_audit_logs_seq_id", "audit_logs", ["seq_id"])
    op.create_index("idx_audit_logs_actor", "audit_logs", ["actor_id"])
    op.create_index("idx_evidence_files_case", "evidence_files", ["case_id"])
    op.create_index("idx_correlation_findings_case", "correlation_findings", ["case_id"])
    op.create_index("idx_cell_site_latlon", "cell_site_reference", ["latitude", "longitude"])

    # ------------------------------------------------------------------
    # Immutability trigger function + triggers
    # ------------------------------------------------------------------
    op.execute("""
CREATE OR REPLACE FUNCTION prevent_forensic_record_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'ERR_IMMUTABLE_FORENSIC_RECORD: Direct modification of % is prohibited. All forensic records are append-only.', TG_TABLE_NAME;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
""")

    op.execute("""
CREATE TRIGGER trg_audit_logs_immutable
    BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION prevent_forensic_record_mutation();
""")

    op.execute("""
CREATE TRIGGER trg_evidence_files_immutable
    BEFORE UPDATE OR DELETE ON evidence_files
    FOR EACH ROW EXECUTE FUNCTION prevent_forensic_record_mutation();
""")

    # ------------------------------------------------------------------
    # BIGSERIAL for audit_logs.seq_id via sequence
    # ------------------------------------------------------------------
    op.execute("CREATE SEQUENCE IF NOT EXISTS audit_logs_seq_id_seq START 1;")
    op.execute(
        "ALTER TABLE audit_logs ALTER COLUMN seq_id "
        "SET DEFAULT nextval('audit_logs_seq_id_seq');"
    )
    op.execute(
        "ALTER SEQUENCE audit_logs_seq_id_seq OWNED BY audit_logs.seq_id;"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_evidence_files_immutable ON evidence_files;")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;")
    op.execute("DROP FUNCTION IF EXISTS prevent_forensic_record_mutation();")

    op.drop_index("idx_cell_site_latlon", table_name="cell_site_reference")
    op.drop_index("idx_correlation_findings_case", table_name="correlation_findings")
    op.drop_index("idx_evidence_files_case", table_name="evidence_files")
    op.drop_index("idx_audit_logs_actor", table_name="audit_logs")
    op.drop_index("idx_audit_logs_seq_id", table_name="audit_logs")

    op.drop_table("audit_logs")
    op.drop_table("reports")
    op.drop_table("analyst_notes")
    op.drop_table("correlation_findings")
    op.drop_table("cell_site_reference")
    op.drop_table("evidence_files")
    op.drop_table("parser_templates")
    op.drop_table("case_members")
    op.drop_table("cases")
    op.drop_table("users")
