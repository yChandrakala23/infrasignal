"""dashcam road damage detection tables

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-14 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'dashcam_sessions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('uploaded_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=True),
        sa.Column('is_demo', sa.Boolean(), nullable=True),
        sa.Column('track_format', sa.String(length=10), nullable=True),
        sa.Column('video_filename', sa.String(length=300), nullable=True),
        sa.Column('frame_count', sa.Integer(), nullable=True),
        sa.Column('detection_count', sa.Integer(), nullable=True),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('stored_path', sa.String(length=500), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_dashcam_sessions_status', 'dashcam_sessions', ['status'])

    op.create_table(
        'dashcam_detections',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('source_id', sa.Integer(), sa.ForeignKey('dashcam_sessions.id'), nullable=False),
        sa.Column('frame_timestamp', sa.DateTime(), nullable=False),
        sa.Column('lat', sa.Float(), nullable=False),
        sa.Column('lon', sa.Float(), nullable=False),
        sa.Column('damage_class', sa.String(length=4), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('bbox', sa.JSON(), nullable=False),
        sa.Column('frame_crop_path', sa.String(length=500), nullable=True),
        sa.Column('model_version', sa.String(length=80), nullable=False),
        sa.Column('is_demo', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('reviewed_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('matched_report_id', sa.Integer(), sa.ForeignKey('reports.id'), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_dashcam_det_source', 'dashcam_detections', ['source_id'])
    op.create_index('ix_dashcam_det_ts', 'dashcam_detections', ['frame_timestamp'])
    op.create_index('ix_dashcam_det_class', 'dashcam_detections', ['damage_class'])
    op.create_index('ix_dashcam_det_status', 'dashcam_detections', ['status'])
    op.create_index('ix_dashcam_det_matched', 'dashcam_detections', ['matched_report_id'])
    op.create_index('ix_dashcam_det_latlon', 'dashcam_detections', ['lat', 'lon'])
    op.create_index('ix_dashcam_det_status_ts', 'dashcam_detections', ['status', 'frame_timestamp'])

    # PostGIS geometry column — no-op on SQLite
    try:
        op.execute("""
            ALTER TABLE dashcam_detections
            ADD COLUMN geom geometry(Point, 4326)
        """)
        op.execute("""
            UPDATE dashcam_detections
            SET geom = ST_SetSRID(ST_MakePoint(lon, lat), 4326)
        """)
        op.execute("""
            CREATE INDEX ix_dashcam_det_geom
            ON dashcam_detections USING GIST (geom)
        """)
    except Exception:
        pass


def downgrade():
    op.drop_table('dashcam_detections')
    op.drop_table('dashcam_sessions')
