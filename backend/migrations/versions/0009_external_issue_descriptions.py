"""Complaint text for historical external issues (real Sahaaya descriptions, PII masked).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13

Additive: one nullable column. Existing rows are untouched.
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("external_issues") as b:
        b.add_column(sa.Column("description", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("external_issues") as b:
        b.drop_column("description")
