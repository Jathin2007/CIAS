"""phase 8: processing-time predictions and anomalies

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-30 12:00:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('jobs', sa.Column('predicted_s', sa.Float(), nullable=True))
    op.create_table(
        'anomalies',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('opened_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('severity', sa.String(8), nullable=False),
        sa.Column('subject', sa.String(64), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('data', postgresql.JSONB(), nullable=False),
    )
    op.create_index('ix_anomalies_opened_at', 'anomalies', ['opened_at'])
    op.create_index('ix_anomalies_kind', 'anomalies', ['kind'])


def downgrade() -> None:
    op.drop_table('anomalies')
    op.drop_column('jobs', 'predicted_s')
