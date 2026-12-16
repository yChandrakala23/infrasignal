"""segment_wards: each road segment's ward under every loaded ward map (198 / 225 / 243)

Revision ID: 0011
Revises: 0010
Additive: one new table. Existing tables and rows are untouched; fill it with `python -m scripts.assign_ward_regimes`
(it is also filled automatically for roads imported afterwards).
"""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "segment_wards",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("segment_id", sa.Integer(), sa.ForeignKey("road_segments.id"), nullable=False),
        sa.Column("regime", sa.String(10), nullable=False),
        sa.Column("ward_id", sa.Integer(), sa.ForeignKey("wards.id")),
        sa.Column("number", sa.String(20)),
        sa.Column("name", sa.String(200)),
        sa.Column("method", sa.String(12)),
        sa.UniqueConstraint("segment_id", "regime", name="uq_segment_ward_regime"),
    )
    op.create_index("ix_segment_wards_segment_id", "segment_wards", ["segment_id"])


def downgrade():
    op.drop_index("ix_segment_wards_segment_id", table_name="segment_wards")
    op.drop_table("segment_wards")
