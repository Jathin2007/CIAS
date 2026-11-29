"""phase 6 speech: transcribe and subtitles jobs, transcripts

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-29 10:00:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None

OLD_JOB = "('compress', 'trim', 'extract_audio', 'thumbnail')"
NEW_JOB = "('compress', 'trim', 'extract_audio', 'thumbnail', 'transcribe', 'subtitles')"
OLD_TASK = "('transcode', 'video_segment', 'audio', 'assemble', 'trim', 'extract_audio', 'thumbnail')"
NEW_TASK = ("('transcode', 'video_segment', 'audio', 'assemble', 'trim', 'extract_audio', 'thumbnail', "
            "'transcribe', 'subtitles')")


def upgrade() -> None:
    op.drop_constraint('ck_job_type', 'jobs', type_='check')
    op.create_check_constraint('ck_job_type', 'jobs', f"type IN {NEW_JOB}")
    op.drop_constraint('ck_task_kind', 'tasks', type_='check')
    op.create_check_constraint('ck_task_kind', 'tasks', f"kind IN {NEW_TASK}")
    op.create_table(
        'transcripts',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('job_id', sa.Uuid(), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('asset_id', sa.Uuid(), sa.ForeignKey('media_assets.id', ondelete='CASCADE'), nullable=False),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('language', sa.String(8), nullable=False),
        sa.Column('language_probability', sa.Float(), nullable=False),
        sa.Column('requested_language', sa.String(8), nullable=False),
        sa.Column('duration_s', sa.Float(), nullable=False),
        sa.Column('model', sa.String(32), nullable=False),
        sa.Column('segments', postgresql.JSONB(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('word_count', sa.Integer(), nullable=False),
        sa.Column('processing_s', sa.Float(), nullable=False),
        sa.Column('quality', postgresql.JSONB(), nullable=False, server_default='{}'),
        sa.Column('files_rel', sa.String(512), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    for col in ('job_id', 'asset_id', 'owner_id'):
        op.create_index(f'ix_transcripts_{col}', 'transcripts', [col])


def downgrade() -> None:
    op.drop_table('transcripts')
    op.execute("DELETE FROM tasks WHERE kind IN ('transcribe', 'subtitles')")
    op.execute("DELETE FROM jobs WHERE type IN ('transcribe', 'subtitles')")
    op.drop_constraint('ck_task_kind', 'tasks', type_='check')
    op.create_check_constraint('ck_task_kind', 'tasks', f"kind IN {OLD_TASK}")
    op.drop_constraint('ck_job_type', 'jobs', type_='check')
    op.create_check_constraint('ck_job_type', 'jobs', f"type IN {OLD_JOB}")
