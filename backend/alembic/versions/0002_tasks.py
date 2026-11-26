"""Phase 2: task-based execution (segments, audio, assembly)

Jobs become containers of tasks. Lease/attempt bookkeeping moves from jobs to tasks.

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.Column("progress", sa.Float(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("output_path", sa.String(length=512), nullable=True),
        sa.Column("output_bytes", sa.BigInteger(), nullable=True),
        sa.Column("output_frames", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'queued', 'running', 'completed', 'dead', 'cancelled')", name="ck_task_status"),
        sa.CheckConstraint("kind IN ('transcode', 'video_segment', 'audio', 'assemble')", name="ck_task_kind"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "kind", "seq", name="uq_task_job_kind_seq"),
    )
    op.create_index(op.f("ix_tasks_job_id"), "tasks", ["job_id"], unique=False)
    op.create_index(op.f("ix_tasks_status"), "tasks", ["status"], unique=False)

    op.add_column("media_assets", sa.Column("video_frames", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("strategy", sa.String(length=16), server_default="single", nullable=False))
    op.add_column("jobs", sa.Column("segment_seconds", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("total_frames", sa.Integer(), nullable=True))

    # Phase 1 jobs still waiting would have no tasks and could never run under the new model.
    op.execute(
        "UPDATE jobs SET status = 'failed', finished_at = now(), "
        "error = 'Not processed: superseded by the Phase 2 task model. Create a new job.' "
        "WHERE status IN ('queued', 'running')"
    )

    op.drop_constraint("ck_job_status", "jobs", type_="check")
    op.create_check_constraint(
        "ck_job_status", "jobs",
        "status IN ('queued', 'running', 'paused', 'completed', 'failed', 'cancelled')",
    )
    op.create_check_constraint("ck_job_strategy", "jobs", "strategy IN ('single', 'segmented')")

    for col in ("progress", "attempts", "max_attempts", "worker_id", "lease_expires_at"):
        op.drop_column("jobs", col)


def downgrade() -> None:
    op.add_column("jobs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("worker_id", sa.String(length=128), nullable=True))
    op.add_column("jobs", sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False))
    op.add_column("jobs", sa.Column("attempts", sa.Integer(), server_default="0", nullable=False))
    op.add_column("jobs", sa.Column("progress", sa.Float(), server_default="0", nullable=False))
    op.drop_constraint("ck_job_strategy", "jobs", type_="check")
    op.drop_constraint("ck_job_status", "jobs", type_="check")
    op.execute("UPDATE jobs SET status = 'failed' WHERE status = 'paused'")
    op.create_check_constraint(
        "ck_job_status", "jobs", "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')"
    )
    op.drop_column("jobs", "total_frames")
    op.drop_column("jobs", "segment_seconds")
    op.drop_column("jobs", "strategy")
    op.drop_column("media_assets", "video_frames")
    op.drop_index(op.f("ix_tasks_status"), table_name="tasks")
    op.drop_index(op.f("ix_tasks_job_id"), table_name="tasks")
    op.drop_table("tasks")
