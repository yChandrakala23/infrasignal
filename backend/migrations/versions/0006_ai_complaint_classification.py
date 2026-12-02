"""AI complaint classification columns on reports

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01 23:30:00
"""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('reports') as b:
        b.add_column(sa.Column('ai_category', sa.String(length=40), nullable=True))
        b.add_column(sa.Column('ai_confidence', sa.Float(), nullable=True))
        b.add_column(sa.Column('ai_status', sa.String(length=30), nullable=True))
        b.add_column(sa.Column('ai_model', sa.String(length=40), nullable=True))
        b.add_column(sa.Column('category_source', sa.String(length=20), nullable=True))
    # existing reports were all categorised by the citizen
    op.execute("UPDATE reports SET category_source = 'citizen' WHERE category_source IS NULL")


def downgrade():
    with op.batch_alter_table('reports') as b:
        for c in ('category_source', 'ai_model', 'ai_status', 'ai_confidence', 'ai_category'):
            b.drop_column(c)
