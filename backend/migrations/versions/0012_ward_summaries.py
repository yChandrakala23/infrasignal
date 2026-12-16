"""ward_summaries: published ward / constituency totals (spend by category, Fix My Street complaints per ward)

Revision ID: 0012
Revises: 0011
Additive: one new table.
"""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ward_summaries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dataset", sa.String(60), nullable=False),
        sa.Column("level", sa.String(14), nullable=False),
        sa.Column("regime", sa.String(10)),
        sa.Column("ward_number", sa.String(20)),
        sa.Column("ward_name", sa.String(200)),
        sa.Column("ward_id", sa.Integer(), sa.ForeignKey("wards.id")),
        sa.Column("constituency", sa.String(120)),
        sa.Column("category", sa.String(80)),
        sa.Column("metric", sa.String(30), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.String(12)),
        sa.Column("period_label", sa.String(120)),
        sa.Column("source_file", sa.String(200)),
        sa.Column("untagged", sa.Boolean()),
    )
    op.create_index("ix_ward_summaries_dataset", "ward_summaries", ["dataset"])
    op.create_index("ix_ward_summaries_ward_number", "ward_summaries", ["ward_number"])


def downgrade():
    op.drop_index("ix_ward_summaries_ward_number", table_name="ward_summaries")
    op.drop_index("ix_ward_summaries_dataset", table_name="ward_summaries")
    op.drop_table("ward_summaries")
