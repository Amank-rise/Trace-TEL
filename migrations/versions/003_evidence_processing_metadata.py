"""Allow audited updates to derived evidence processing metadata.

Revision ID: 003_evidence_processing_metadata
Revises: 002_cell_site_provenance
"""
from alembic import op


revision = "003_evidence_processing_metadata"
down_revision = "002_cell_site_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TRIGGER trg_evidence_files_immutable ON evidence_files;")
    op.execute(
        """
CREATE OR REPLACE FUNCTION prevent_evidence_provenance_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'ERR_IMMUTABLE_FORENSIC_RECORD: Evidence files cannot be deleted.';
    END IF;

    IF ROW(
        OLD.file_id,
        OLD.case_id,
        OLD.original_filename,
        OLD.file_size_bytes,
        OLD.sha256_hash,
        OLD.vault_storage_path,
        OLD.dataset_type,
        OLD.uploaded_by,
        OLD.uploaded_at,
        OLD.parser_version
    ) IS DISTINCT FROM ROW(
        NEW.file_id,
        NEW.case_id,
        NEW.original_filename,
        NEW.file_size_bytes,
        NEW.sha256_hash,
        NEW.vault_storage_path,
        NEW.dataset_type,
        NEW.uploaded_by,
        NEW.uploaded_at,
        NEW.parser_version
    ) THEN
        RAISE EXCEPTION
            'ERR_IMMUTABLE_FORENSIC_RECORD: Evidence provenance fields cannot be modified.';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""
    )
    op.execute(
        """
CREATE TRIGGER trg_evidence_files_immutable
    BEFORE UPDATE OR DELETE ON evidence_files
    FOR EACH ROW EXECUTE FUNCTION prevent_evidence_provenance_mutation();
"""
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_evidence_files_immutable ON evidence_files;")
    op.execute("DROP FUNCTION prevent_evidence_provenance_mutation();")
    op.execute(
        """
CREATE TRIGGER trg_evidence_files_immutable
    BEFORE UPDATE OR DELETE ON evidence_files
    FOR EACH ROW EXECUTE FUNCTION prevent_forensic_record_mutation();
"""
    )
