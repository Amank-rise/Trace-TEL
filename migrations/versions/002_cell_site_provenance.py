"""Add source identifiers and retain cell-site reference evidence.

Revision ID: 002_cell_site_provenance
Revises: 001_initial_schema
"""
from alembic import op
import sqlalchemy as sa


revision = "002_cell_site_provenance"
down_revision = "001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_evidence_files_dataset_type",
        "evidence_files",
        type_="check",
    )
    op.create_check_constraint(
        "ck_evidence_files_dataset_type",
        "evidence_files",
        "dataset_type IN ('CDR','IPDR','TOWER','CELL_SITE')",
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("global_cell_id", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("radio_technology", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("source_evidence_file_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("physical_cell_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("source_sample_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("source_created_epoch", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "cell_site_reference",
        sa.Column("source_updated_epoch", sa.BigInteger(), nullable=True),
    )
    op.create_foreign_key(
        "fk_cell_site_source_evidence",
        "cell_site_reference",
        "evidence_files",
        ["source_evidence_file_id"],
        ["file_id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_cell_site_source_evidence",
        "cell_site_reference",
        type_="foreignkey",
    )
    op.drop_column("cell_site_reference", "source_updated_epoch")
    op.drop_column("cell_site_reference", "source_created_epoch")
    op.drop_column("cell_site_reference", "source_sample_count")
    op.drop_column("cell_site_reference", "physical_cell_id")
    op.drop_column("cell_site_reference", "source_evidence_file_id")
    op.drop_column("cell_site_reference", "radio_technology")
    op.drop_column("cell_site_reference", "global_cell_id")
    op.drop_constraint(
        "ck_evidence_files_dataset_type",
        "evidence_files",
        type_="check",
    )
    op.create_check_constraint(
        "ck_evidence_files_dataset_type",
        "evidence_files",
        "dataset_type IN ('CDR','IPDR','TOWER')",
    )
