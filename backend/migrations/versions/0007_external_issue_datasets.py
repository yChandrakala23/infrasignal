"""Historical external citizen issue datasets.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "external_issues",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(length=40), nullable=False),
        sa.Column("external_id", sa.String(length=100), nullable=False),
        sa.Column("category", sa.String(length=160)),
        sa.Column("subcategory", sa.String(length=200)),
        sa.Column("occurred_at", sa.DateTime()),
        sa.Column("source_date_raw", sa.String(length=80)),
        sa.Column("ward_name", sa.String(length=200)),
        sa.Column("status", sa.String(length=100)),
        sa.Column("mode", sa.String(length=120)),
        sa.Column("location_text", sa.String(length=500)),
        sa.Column("lat", sa.Float()),
        sa.Column("lon", sa.Float()),
        sa.Column("source_url", sa.String(length=1000)),
        sa.Column("created_at", sa.DateTime()),
        sa.UniqueConstraint("source", "external_id", name="uq_external_issues_source_id"),
    )
    op.create_index("ix_external_issues_source", "external_issues", ["source"])
    op.create_index("ix_external_issues_category", "external_issues", ["category"])
    op.create_index("ix_external_issues_occurred_at", "external_issues", ["occurred_at"])
    op.create_index("ix_external_issues_ward_name", "external_issues", ["ward_name"])
    op.create_index("ix_external_issues_status", "external_issues", ["status"])
    op.create_index("ix_external_issues_lat", "external_issues", ["lat"])
    op.create_index("ix_external_issues_lon", "external_issues", ["lon"])
    op.create_index("ix_external_issues_latlon", "external_issues", ["lat", "lon"])


def downgrade():
    op.drop_index("ix_external_issues_latlon", table_name="external_issues")
    for name in (
        "ix_external_issues_lon", "ix_external_issues_lat",
        "ix_external_issues_status", "ix_external_issues_ward_name",
        "ix_external_issues_occurred_at", "ix_external_issues_category",
        "ix_external_issues_source",
    ):
        op.drop_index(name, table_name="external_issues")
    op.drop_table("external_issues")
