"""phase 5 accounts, sessions, ownership, audit

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28 09:10:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None

OWNED = ("media_assets", "jobs", "workflow_runs")


def upgrade() -> None:
    op.create_table(
        'users',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('username', sa.String(32), nullable=False, unique=True),
        sa.Column('password_hash', sa.String(255), nullable=False),
        sa.Column('role', sa.String(16), nullable=False),
        sa.Column('disabled', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('password_changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('viewer', 'operator', 'admin')", name='ck_user_role'),
    )
    op.create_table(
        'auth_sessions',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('token_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('client', sa.String(160), nullable=False),
        sa.Column('ip', sa.String(64), nullable=False),
    )
    op.create_index('ix_auth_sessions_user_id', 'auth_sessions', ['user_id'])
    op.create_table(
        'audit_events',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('username', sa.String(32), nullable=False),
        sa.Column('action', sa.String(96), nullable=False),
        sa.Column('target', sa.String(128), nullable=False),
        sa.Column('outcome', sa.String(16), nullable=False),
        sa.Column('status_code', sa.Integer(), nullable=True),
        sa.Column('ip', sa.String(64), nullable=False),
        sa.Column('detail', postgresql.JSONB(), nullable=False),
    )
    for col in ('ts', 'user_id', 'action'):
        op.create_index(f'ix_audit_events_{col}', 'audit_events', [col])
    for t in OWNED:
        op.add_column(t, sa.Column('owner_id', sa.Uuid(), nullable=True))
        op.create_foreign_key(f'fk_{t}_owner', t, 'users', ['owner_id'], ['id'], ondelete='SET NULL')
        op.create_index(f'ix_{t}_owner_id', t, ['owner_id'])
    op.add_column('ai_actions', sa.Column('decided_by', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_ai_actions_decided_by', 'ai_actions', 'users', ['decided_by'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_constraint('fk_ai_actions_decided_by', 'ai_actions', type_='foreignkey')
    op.drop_column('ai_actions', 'decided_by')
    for t in OWNED:
        op.drop_index(f'ix_{t}_owner_id', t)
        op.drop_constraint(f'fk_{t}_owner', t, type_='foreignkey')
        op.drop_column(t, 'owner_id')
    op.drop_table('audit_events')
    op.drop_table('auth_sessions')
    op.drop_table('users')
