"""phase 5 laboratory: benchmark runs and trials, chaos experiments

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28 15:00:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        'benchmark_runs',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('input_asset_id', sa.Uuid(), sa.ForeignKey('media_assets.id', ondelete='SET NULL'), nullable=True),
        sa.Column('input_name', sa.String(255), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('config', postgresql.JSONB(), nullable=False),
        sa.Column('environment', postgresql.JSONB(), nullable=False),
        sa.Column('saved_policy', postgresql.JSONB(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', TS, server_default=sa.text('now()'), nullable=False),
        sa.Column('started_at', TS, nullable=True),
        sa.Column('finished_at', TS, nullable=True),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name='ck_bench_status'),
    )
    op.create_index('ix_benchmark_runs_owner_id', 'benchmark_runs', ['owner_id'])
    op.create_index('ix_benchmark_runs_status', 'benchmark_runs', ['status'])
    op.create_table(
        'benchmark_trials',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('run_id', sa.Uuid(), sa.ForeignKey('benchmark_runs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('strategy', sa.String(16), nullable=False),
        sa.Column('workers', sa.Integer(), nullable=False),
        sa.Column('repeat', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('job_id', sa.Uuid(), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('warm_started_at', TS, nullable=True),
        sa.Column('started_at', TS, nullable=True),
        sa.Column('finished_at', TS, nullable=True),
        sa.Column('wall_s', sa.Float(), nullable=True),
        sa.Column('queue_wait_s', sa.Float(), nullable=True),
        sa.Column('frames', sa.Integer(), nullable=True),
        sa.Column('output_bytes', sa.BigInteger(), nullable=True),
        sa.Column('workers_used', sa.Integer(), nullable=True),
        sa.Column('vm_cpu_avg', sa.Float(), nullable=True),
        sa.Column('vm_mem_peak', sa.BigInteger(), nullable=True),
        sa.CheckConstraint("status IN ('waiting', 'warming', 'running', 'completed', 'failed', 'cancelled')", name='ck_trial_status'),
        sa.UniqueConstraint('run_id', 'seq', name='uq_trial_seq'),
    )
    op.create_index('ix_benchmark_trials_run_id', 'benchmark_trials', ['run_id'])
    op.create_table(
        'chaos_experiments',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('job_id', sa.Uuid(), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('target_container', sa.String(64), nullable=True),
        sa.Column('target_worker', sa.String(64), nullable=True),
        sa.Column('target_task', sa.Uuid(), nullable=True),
        sa.Column('requested_at', TS, server_default=sa.text('now()'), nullable=False),
        sa.Column('injected_at', TS, nullable=True),
        sa.Column('finished_at', TS, nullable=True),
        sa.Column('result', postgresql.JSONB(), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.CheckConstraint("kind IN ('worker_kill', 'worker_pause')", name='ck_chaos_kind'),
        sa.CheckConstraint("status IN ('requested', 'injected', 'completed', 'failed', 'cancelled')", name='ck_chaos_status'),
    )
    op.create_index('ix_chaos_experiments_owner_id', 'chaos_experiments', ['owner_id'])
    op.create_index('ix_chaos_experiments_status', 'chaos_experiments', ['status'])


def downgrade() -> None:
    op.drop_table('chaos_experiments')
    op.drop_table('benchmark_trials')
    op.drop_table('benchmark_runs')
