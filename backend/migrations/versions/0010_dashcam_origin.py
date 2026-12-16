"""dashcam sessions: record who uploaded (officer / citizen), allow anonymous citizen uploads

Revision ID: 0010
Revises: 0009
Replaces the edit that was made in place to 0008: 0008 stays exactly as it was shipped (uploaded_by NOT NULL) so databases
already at 0008 or 0009 and fresh installs reach the same schema through this migration.
"""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("dashcam_sessions") as b:
        b.add_column(sa.Column("origin", sa.String(10), nullable=False, server_default="officer"))
        b.alter_column("uploaded_by", existing_type=sa.Integer(), nullable=True)


def downgrade():
    with op.batch_alter_table("dashcam_sessions") as b:
        b.drop_column("origin")
        b.alter_column("uploaded_by", existing_type=sa.Integer(), nullable=False)
