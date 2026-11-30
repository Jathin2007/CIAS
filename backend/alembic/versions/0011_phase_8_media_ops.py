"""phase 8: new media operations, batches, analyses

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-30 10:00:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None

NEW = ("convert", "watermark", "hls", "quality", "scenes", "highlights", "short")
OLD_JOB = ("compress", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles")
OLD_TASK = ("transcode", "video_segment", "audio", "assemble", "trim", "extract_audio", "thumbnail", "transcribe",
            "subtitles")


def _in(values) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint('ck_job_type', 'jobs', type_='check')
    op.create_check_constraint('ck_job_type', 'jobs', f"type IN {_in(OLD_JOB + NEW)}")
    op.drop_constraint('ck_task_kind', 'tasks', type_='check')
    op.create_check_constraint('ck_task_kind', 'tasks', f"kind IN {_in(OLD_TASK + NEW)}")
    op.create_table(
        'batches',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('type', sa.String(32), nullable=False),
        sa.Column('params', postgresql.JSONB(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('rejected', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index('ix_batches_owner_id', 'batches', ['owner_id'])
    op.add_column('jobs', sa.Column('batch_id', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_jobs_batch', 'jobs', 'batches', ['batch_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_jobs_batch_id', 'jobs', ['batch_id'])
    op.create_table(
        'analyses',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('job_id', sa.Uuid(), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('asset_id', sa.Uuid(), sa.ForeignKey('media_assets.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('result', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    for col in ('job_id', 'asset_id', 'kind'):
        op.create_index(f'ix_analyses_{col}', 'analyses', [col])


def downgrade() -> None:
    op.drop_table('analyses')
    op.drop_index('ix_jobs_batch_id', 'jobs')
    op.drop_constraint('fk_jobs_batch', 'jobs', type_='foreignkey')
    op.drop_column('jobs', 'batch_id')
    op.drop_table('batches')
    op.execute(f"DELETE FROM tasks WHERE kind IN {_in(NEW)}")
    op.execute(f"DELETE FROM jobs WHERE type IN {_in(NEW)}")
    op.drop_constraint('ck_task_kind', 'tasks', type_='check')
    op.create_check_constraint('ck_task_kind', 'tasks', f"kind IN {_in(OLD_TASK)}")
    op.drop_constraint('ck_job_type', 'jobs', type_='check')
    op.create_check_constraint('ck_job_type', 'jobs', f"type IN {_in(OLD_JOB)}")
