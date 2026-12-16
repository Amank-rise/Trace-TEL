"""Persist and protect generated report artifacts.

Revision ID: 004_report_artifact_storage
Revises: 003_evidence_processing_metadata
"""
from alembic import op
import sqlalchemy as sa


revision = "004_report_artifact_storage"
down_revision = "003_evidence_processing_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reports",
        sa.Column("storage_path", sa.String(length=1000), nullable=True),
    )
    op.execute(
        """
CREATE TRIGGER trg_reports_immutable
    BEFORE UPDATE OR DELETE ON reports
    FOR EACH ROW EXECUTE FUNCTION prevent_forensic_record_mutation();
"""
    )
    op.execute(
        """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tracetel_app') THEN
        REVOKE UPDATE, DELETE, TRUNCATE ON TABLE reports FROM tracetel_app;
    END IF;
END
$$;
"""
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_reports_immutable ON reports;")
    op.drop_column("reports", "storage_path")
