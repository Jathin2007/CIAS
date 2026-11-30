import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from rendergrid.db import Base

JOB_STATUSES = ("queued", "running", "paused", "completed", "failed", "cancelled")
JOB_TERMINAL = ("completed", "failed", "cancelled")
JOB_STRATEGIES = ("single", "segmented")
JOB_MODES = ("economy", "balanced", "turbo")
MODE_PARALLELISM = {"economy": 1, "balanced": 2, "turbo": 3}  # max concurrent tasks per job
HARD_MAX_WORKERS = 3  # never exceeded, whatever the policy says

# pending: waiting on dependencies · queued: claimable (once available_at passes)
# dead: exhausted retries or failed deterministically (dead-letter)
TASK_STATUSES = ("pending", "queued", "running", "completed", "dead", "cancelled")
TASK_KINDS = ("transcode", "video_segment", "audio", "assemble", "trim", "extract_audio", "thumbnail",
              "transcribe", "subtitles", "convert", "watermark", "hls", "quality", "scenes", "highlights", "short")
JOB_TYPES = ("compress", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles", "convert", "watermark",
             "hls", "quality", "scenes", "highlights", "short")
WORKFLOW_STATUSES = ("running", "completed", "failed", "cancelled")
STEP_STATUSES = ("waiting", "running", "completed", "failed", "cancelled")

ASSET_KINDS = ("upload", "output")
SYNC_STATUSES = ("local_only", "pending", "syncing", "synced", "failed")


def _initial_sync_status() -> str:
    from rendergrid.config import get_settings
    return "pending" if get_settings().storage_mode == "s3" else "local_only"


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        CheckConstraint(f"kind IN {ASSET_KINDS}", name="ck_media_kind"),
        CheckConstraint(f"sync_status IN {SYNC_STATUSES}", name="ck_media_sync_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    # Path relative to the media root. Never derived from user input.
    stored_path: Mapped[str] = mapped_column(String(512), unique=True)
    content_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)

    duration_s: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    fps: Mapped[float | None] = mapped_column(Float)
    video_codec: Mapped[str | None] = mapped_column(String(32))
    audio_codec: Mapped[str | None] = mapped_column(String(32))
    bit_rate: Mapped[int | None] = mapped_column(BigInteger)
    format_name: Mapped[str | None] = mapped_column(String(64))
    # Exact count of video packets (frames); computed lazily for segment planning.
    video_frames: Mapped[int | None] = mapped_column(Integer)
    probe: Mapped[dict] = mapped_column(JSONB, default=dict)

    # Hybrid cloud storage (Phase 5A). The volume copy is what FFmpeg reads; the S3 object is the
    # durable copy. local_present=False means the volume copy was evicted and can be restored.
    sync_status: Mapped[str] = mapped_column(String(16), default=_initial_sync_status,
                                             server_default="local_only", index=True)
    object_key: Mapped[str | None] = mapped_column(String(512))
    object_version: Mapped[str | None] = mapped_column(String(128))
    object_etag: Mapped[str | None] = mapped_column(String(128))
    object_checksum: Mapped[str | None] = mapped_column(String(128))   # base64 SHA-256 verified by S3
    sync_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sync_error: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    local_present: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Phase 5: who created it. NULL for rows created before authentication existed (admin-managed).
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(f"status IN {JOB_STATUSES}", name="ck_job_status"),
        CheckConstraint(f"strategy IN {JOB_STRATEGIES}", name="ck_job_strategy"),
        CheckConstraint(f"mode IN {JOB_MODES}", name="ck_job_mode"),
        CheckConstraint(f"type IN {JOB_TYPES}", name="ck_job_type"),
        CheckConstraint("priority BETWEEN 0 AND 2", name="ck_job_priority"),
        CheckConstraint("max_parallel BETWEEN 1 AND 3", name="ck_job_max_parallel"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    strategy: Mapped[str] = mapped_column(String(16), default="single", server_default="single")
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    segment_seconds: Mapped[int | None] = mapped_column(Integer)
    total_frames: Mapped[int | None] = mapped_column(Integer)
    # Phase 3 scheduling: mode → max concurrent tasks; priority 0 low / 1 normal / 2 high;
    # deadline jobs are ordered earliest-deadline-first and may be escalated to turbo.
    mode: Mapped[str] = mapped_column(String(16), default="balanced", server_default="balanced")
    priority: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_parallel: Mapped[int] = mapped_column(Integer, default=2, server_default="2")

    input_asset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("media_assets.id", ondelete="CASCADE"), index=True
    )
    output_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("media_assets.id", ondelete="SET NULL")
    )

    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("batches.id", ondelete="SET NULL"), index=True)
    predicted_s: Mapped[float | None] = mapped_column(Float)   # processing-time prediction made at creation
    # Phase 5: who created it. NULL for rows created before authentication existed (admin-managed).
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    input_asset: Mapped[MediaAsset] = relationship(foreign_keys=[input_asset_id])
    output_asset: Mapped[MediaAsset | None] = relationship(foreign_keys=[output_asset_id])
    events: Mapped[list["JobEvent"]] = relationship(
        back_populates="job", order_by="JobEvent.id", cascade="all, delete-orphan", passive_deletes=True
    )
    tasks: Mapped[list["Task"]] = relationship(
        back_populates="job", order_by="[Task.kind, Task.seq]", cascade="all, delete-orphan", passive_deletes=True
    )


class Task(Base):
    """A unit of work executed by exactly one worker at a time.

    (job_id, kind, seq) is the idempotency key: re-planning or duplicate
    dispatch can never create or run the same piece of work twice.
    """

    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_status_available", "status", "available_at"),
        CheckConstraint(f"status IN {TASK_STATUSES}", name="ck_task_status"),
        CheckConstraint(f"kind IN {TASK_KINDS}", name="ck_task_kind"),
        UniqueConstraint("job_id", "kind", "seq", name="uq_task_job_kind_seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    seq: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    weight: Mapped[float] = mapped_column(Float, default=1.0)  # share of job progress

    progress: Mapped[float] = mapped_column(Float, default=0.0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    error: Mapped[str | None] = mapped_column(Text)

    output_path: Mapped[str | None] = mapped_column(String(512))
    output_bytes: Mapped[int | None] = mapped_column(BigInteger)
    output_frames: Mapped[int | None] = mapped_column(Integer)
    # SQS mode: when the dispatcher sent this queued task to SQS (NULL = not dispatched yet).
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sqs_message_id: Mapped[str | None] = mapped_column(String(128))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    job: Mapped[Job] = relationship(back_populates="tasks")


class JobEvent(Base):
    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)

    job: Mapped[Job] = relationship(back_populates="events")


class ClusterPolicy(Base):
    """Single-row operator policy read by the controller every tick."""

    __tablename__ = "cluster_policy"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_policy_singleton"),
        CheckConstraint(f"min_workers BETWEEN 0 AND {HARD_MAX_WORKERS}", name="ck_policy_min"),
        CheckConstraint(f"max_workers BETWEEN 1 AND {HARD_MAX_WORKERS}", name="ck_policy_max"),
        CheckConstraint("min_workers <= max_workers", name="ck_policy_min_le_max"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    autoscale: Mapped[bool] = mapped_column(Boolean, default=True)
    min_workers: Mapped[int] = mapped_column(Integer, default=1)
    max_workers: Mapped[int] = mapped_column(Integer, default=HARD_MAX_WORKERS)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class ClusterEvent(Base):
    """Container lifecycle, scaling decisions, health actions and blocked scale-ups."""

    __tablename__ = "cluster_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    container: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)


class MetricSample(Base):
    """Time series written by the controller (bounded retention)."""

    __tablename__ = "metric_samples"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    scope: Mapped[str] = mapped_column(String(16), index=True)  # vm | container | cluster
    name: Mapped[str] = mapped_column(String(128))
    cpu_pct: Mapped[float | None] = mapped_column(Float)
    mem_bytes: Mapped[int | None] = mapped_column(BigInteger)
    mem_limit: Mapped[int | None] = mapped_column(BigInteger)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)


class WorkflowRun(Base):
    """An approved, validated DAG of media operations, executed as chained jobs."""

    __tablename__ = "workflow_runs"
    __table_args__ = (CheckConstraint(f"status IN {WORKFLOW_STATUSES}", name="ck_workflow_status"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    origin: Mapped[str] = mapped_column(String(16))          # ai | manual
    prompt: Mapped[str | None] = mapped_column(Text)
    dag: Mapped[dict] = mapped_column(JSONB)
    estimate: Mapped[dict] = mapped_column(JSONB, default=dict)
    input_asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("media_assets.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Phase 5: who created it. NULL for rows created before authentication existed (admin-managed).
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)

    steps: Mapped[list["WorkflowStep"]] = relationship(
        back_populates="run", order_by="WorkflowStep.id", cascade="all, delete-orphan", passive_deletes=True)


class WorkflowStep(Base):
    __tablename__ = "workflow_steps"
    __table_args__ = (
        CheckConstraint(f"status IN {STEP_STATUSES}", name="ck_step_status"),
        UniqueConstraint("run_id", "step_id", name="uq_step_run_step"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True)
    step_id: Mapped[str] = mapped_column(String(32))
    op: Mapped[str] = mapped_column(String(32))
    input_ref: Mapped[str] = mapped_column(String(32))      # "source" or another step_id
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="waiting")

    run: Mapped[WorkflowRun] = relationship(back_populates="steps")
    job: Mapped["Job | None"] = relationship(foreign_keys=[job_id])


class AIInteraction(Base):
    """Audit + latency record of every language-model call (including failures)."""

    __tablename__ = "ai_interactions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)   # chat | actions | diagnose | workflow
    model: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))             # ok | invalid | error | unavailable | busy
    latency_ms: Mapped[float | None] = mapped_column(Float)
    load_ms: Mapped[float | None] = mapped_column(Float)
    prompt_chars: Mapped[int] = mapped_column(Integer, default=0)
    response_chars: Mapped[int] = mapped_column(Integer, default=0)
    eval_count: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)


class AIAction(Base):
    """An infrastructure change proposed by the model. Never executed without approval."""

    __tablename__ = "ai_actions"
    __table_args__ = (CheckConstraint("status IN ('proposed', 'executed', 'rejected', 'failed')",
                                      name="ck_ai_action_status"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    interaction_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_interactions.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="proposed", index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


# ---- Phase 5: authentication, roles, audit ------------------------------------------------

ROLES = ("viewer", "operator", "admin")   # each role includes the permissions of the ones before it


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint(f"role IN {ROLES}", name="ck_user_role"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(32), unique=True)      # lower-case, validated
    password_hash: Mapped[str] = mapped_column(String(255))             # scrypt, see security/passwords.py
    role: Mapped[str] = mapped_column(String(16), default="viewer")
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    """A browser or script session. Only the SHA-256 of the token is stored."""

    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    client: Mapped[str] = mapped_column(String(160), default="")       # user agent, display only
    ip: Mapped[str] = mapped_column(String(64), default="")


class AuditEvent(Base):
    """Append-only record of every state-changing request and every sign-in attempt.
    Request bodies are never stored (they can hold passwords)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    username: Mapped[str] = mapped_column(String(32), default="")      # kept if the user is deleted
    action: Mapped[str] = mapped_column(String(96), index=True)        # e.g. "POST /jobs/{job_id}/cancel", "auth.login"
    target: Mapped[str] = mapped_column(String(128), default="")
    outcome: Mapped[str] = mapped_column(String(16))                   # ok | denied | failed | error | limited
    status_code: Mapped[int | None] = mapped_column(Integer)
    ip: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)


# ---- Phase 5: laboratory --------------------------------------------------------------------

BENCH_STATUSES = ("queued", "running", "completed", "failed", "cancelled")
TRIAL_STATUSES = ("waiting", "warming", "running", "completed", "failed", "cancelled")
CHAOS_KINDS = ("worker_kill", "worker_pause")
CHAOS_STATUSES = ("requested", "injected", "completed", "failed", "cancelled")


class BenchmarkRun(Base):
    """A measured experiment: the same input through a matrix of strategy × pinned worker count.
    Driven by the controller one trial at a time on an otherwise idle cluster."""

    __tablename__ = "benchmark_runs"
    __table_args__ = (CheckConstraint(f"status IN {BENCH_STATUSES}", name="ck_bench_status"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    input_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("media_assets.id", ondelete="SET NULL"))
    input_name: Mapped[str] = mapped_column(String(255), default="")   # kept if the file is deleted
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)           # params, segment_seconds, matrix
    environment: Mapped[dict] = mapped_column(JSONB, default=dict)      # facts captured when it started
    saved_policy: Mapped[dict | None] = mapped_column(JSONB)            # restored when the run ends
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    trials: Mapped[list["BenchmarkTrial"]] = relationship(
        back_populates="run", order_by="BenchmarkTrial.seq", cascade="all, delete-orphan", passive_deletes=True)


class BenchmarkTrial(Base):
    __tablename__ = "benchmark_trials"
    __table_args__ = (CheckConstraint(f"status IN {TRIAL_STATUSES}", name="ck_trial_status"),
                      UniqueConstraint("run_id", "seq", name="uq_trial_seq"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("benchmark_runs.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    strategy: Mapped[str] = mapped_column(String(16))
    workers: Mapped[int] = mapped_column(Integer)
    repeat: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="waiting")
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    note: Mapped[str] = mapped_column(Text, default="")
    warm_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Measured, never estimated:
    wall_s: Mapped[float | None] = mapped_column(Float)          # job created → job finished
    queue_wait_s: Mapped[float | None] = mapped_column(Float)    # job created → first task started
    frames: Mapped[int | None] = mapped_column(Integer)
    output_bytes: Mapped[int | None] = mapped_column(BigInteger)
    workers_used: Mapped[int | None] = mapped_column(Integer)    # distinct workers that ran its tasks
    vm_cpu_avg: Mapped[float | None] = mapped_column(Float)      # Docker VM CPU % over the trial
    vm_mem_peak: Mapped[int | None] = mapped_column(BigInteger)

    run: Mapped[BenchmarkRun] = relationship(back_populates="trials")


class ChaosExperiment(Base):
    """A deliberate failure injected by the controller into one managed worker, and the measured
    recovery. The API only records the request; the controller (the only Docker client) acts."""

    __tablename__ = "chaos_experiments"
    __table_args__ = (CheckConstraint(f"kind IN {CHAOS_KINDS}", name="ck_chaos_kind"),
                      CheckConstraint(f"status IN {CHAOS_STATUSES}", name="ck_chaos_status"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    target_container: Mapped[str | None] = mapped_column(String(64))
    target_worker: Mapped[str | None] = mapped_column(String(64))
    target_task: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    injected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict] = mapped_column(JSONB, default=dict)   # measured timeline and verdict
    error: Mapped[str | None] = mapped_column(Text)


class AppSetting(Base):
    """Small, validated, admin-editable settings (Phase 5). Each key has a Pydantic schema in
    services/settings.py; nothing secret is ever stored here."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


# ---- Phase 6: speech --------------------------------------------------------------------------

class Transcript(Base):
    """What Whisper heard in a media file: timed segments, language, and the files written for it.
    Produced by a `transcribe` or `subtitles` task; read by the AI Workspace and transcript Q&A."""

    __tablename__ = "transcripts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("media_assets.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    language: Mapped[str] = mapped_column(String(8))
    language_probability: Mapped[float] = mapped_column(Float)
    requested_language: Mapped[str] = mapped_column(String(8), default="auto")
    duration_s: Mapped[float] = mapped_column(Float)
    model: Mapped[str] = mapped_column(String(32))
    segments: Mapped[list] = mapped_column(JSONB, default=list)
    text: Mapped[str] = mapped_column(Text, default="")
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    processing_s: Mapped[float] = mapped_column(Float)        # measured; real-time factor = this / duration
    quality: Mapped[dict] = mapped_column(JSONB, default=dict)  # mean log-prob, dropped segments, low-confidence flag
    files_rel: Mapped[str] = mapped_column(String(512))       # job dir holding transcript.{json,srt,vtt}
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---- Phase 8: batches and measured analyses -----------------------------------------------------

class Batch(Base):
    """One operation applied to many files; each file is an ordinary job with batch_id set."""

    __tablename__ = "batches"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    type: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    rejected: Mapped[list] = mapped_column(JSONB, default=list)   # [{asset_id, reason}] refused at creation
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Analysis(Base):
    """A measured report about a media file: quality (SSIM/PSNR/loudness), scenes or highlights."""

    __tablename__ = "analyses"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("media_assets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Anomaly(Base):
    """Something measured that deviates from what RenderGrid expects (slow job, straggler task,
    failure burst, memory pressure, stuck queue). Opened once per subject, closed when it clears."""

    __tablename__ = "anomalies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(8))            # info | warning | critical
    subject: Mapped[str] = mapped_column(String(64))            # job/task/worker id or "cluster"
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
