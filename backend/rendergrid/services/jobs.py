"""Job and task lifecycle.

A job is a container of tasks. Workers only ever execute tasks. Every state
transition is a conditional UPDATE so concurrent actors (API, several workers,
the dispatcher) cannot clobber each other:

  task:  pending ──deps done──► queued ──claim──► running ──► completed
                                  ▲                  │
                                  └── retry (backoff)┤ transient failure / lease expiry
                                                     └──► dead  (deterministic failure or retries exhausted)
  job:   queued ─► running ⇄ paused ─► completed | failed | cancelled

Checkpointing: completed tasks keep their outputs on the media volume, so a
retried or resumed job only re-runs work that had not finished.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import redis
from sqlalchemy import and_, case, exists, func, select, text, update
from sqlalchemy.orm import Session, aliased

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.media.probe import ProbeError, video_timing
from rendergrid.models import MODE_PARALLELISM, Job, JobEvent, MediaAsset, Task
from rendergrid.schemas import JobCreate, TaskCounts
from rendergrid.services.planner import ASSEMBLE_WEIGHT_SHARE, AUDIO_WEIGHT_SHARE, plan_segments

log = logging.getLogger(__name__)

ACTIVE_JOB = ("queued", "running")
OPEN_TASK = ("pending", "queued", "running")
DEPENDENCY_KINDS = ("video_segment", "audio")
FINAL_KINDS = ("transcode", "assemble", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles", "convert",
               "watermark", "hls", "quality", "scenes", "highlights", "short")  # completing one completes the job


PRIORITY_VALUE = {"low": 0, "normal": 1, "high": 2}


class JobRejected(Exception):
    pass


class InvalidTransition(Exception):
    pass


def now() -> datetime:
    return datetime.now(UTC)


def add_event(db: Session, job_id: uuid.UUID, kind: str, message: str, **data) -> None:
    db.add(JobEvent(job_id=job_id, kind=kind, message=message, data=data))


def backoff_seconds(attempts: int) -> int:
    return min(60, 2 ** max(1, attempts))


# ---- creation -----------------------------------------------------------------

def create_job(db: Session, r: redis.Redis, payload: JobCreate, asset: MediaAsset, source: Path,
               owner_id: uuid.UUID | None = None, held: bool = False) -> Job:
    """``held``: create the job paused, fully planned but unclaimable, so something else (the
    Benchmark Lab) can release it later with ``resume`` without needing access to the media."""
    settings = get_settings()
    job = Job(type=payload.type, status="paused" if held else "queued", strategy=payload.strategy, owner_id=owner_id,
              params=payload.params, input_asset_id=asset.id,
              mode=payload.mode, priority=PRIORITY_VALUE[payload.priority],
              max_parallel=MODE_PARALLELISM[payload.mode],
              deadline_at=(now() + timedelta(minutes=payload.deadline_minutes)) if payload.deadline_minutes else None)
    db.add(job)
    db.flush()

    check_input(payload.type, payload.params, asset)
    if payload.type != "compress":
        db.add(Task(job_id=job.id, kind=payload.type, seq=0, status="queued", weight=1.0,
                    max_attempts=settings.job_max_attempts))
        if payload.type == "quality":
            job.params = {**job.params, "reference_asset_id": str(quality_reference(db, asset))}
        summary = {"trim": "trim", "extract_audio": "audio extraction", "thumbnail": "thumbnail",
                   "transcribe": "transcription (local Whisper)", "subtitles": "burned-in subtitles",
                   "convert": f"conversion to {payload.params.get('format')}", "watermark": "text watermark",
                   "hls": "HLS streaming renditions", "quality": "quality analysis (SSIM/PSNR/loudness)",
                   "scenes": "scene detection", "highlights": "highlight extraction",
                   "short": "short video from highlights"}[payload.type]
    elif payload.strategy == "single":
        db.add(Task(job_id=job.id, kind="transcode", seq=0, status="queued", weight=1.0,
                    max_attempts=settings.job_max_attempts))
        summary = "single-pass transcode on one worker"
    else:
        try:
            timing = video_timing(source)
        except ProbeError as exc:
            raise JobRejected(f"Could not read frame timing for segmentation: {exc}") from exc
        if not timing.constant_frame_rate:
            raise JobRejected("Source has a variable frame rate; frame-exact segmentation is not "
                              "supported for it. Use the single-worker strategy.")
        asset.video_frames = timing.frames
        job.segment_seconds = payload.segment_seconds
        job.total_frames = timing.frames
        segments = plan_segments(timing.frames, timing.rate, payload.segment_seconds)
        rate = f"{timing.rate.numerator}/{timing.rate.denominator}"
        for seg in segments:
            db.add(Task(job_id=job.id, kind="video_segment", seq=seg.seq, status="queued",
                        weight=float(seg.frame_count), max_attempts=settings.job_max_attempts,
                        params={"start_frame": seg.start_frame, "frame_count": seg.frame_count, "rate": rate}))
        if asset.audio_codec:
            db.add(Task(job_id=job.id, kind="audio", seq=0, status="queued",
                        weight=max(1.0, timing.frames * AUDIO_WEIGHT_SHARE), max_attempts=settings.job_max_attempts))
        db.add(Task(job_id=job.id, kind="assemble", seq=0, status="pending",
                    weight=max(1.0, timing.frames * ASSEMBLE_WEIGHT_SHARE), max_attempts=settings.job_max_attempts,
                    params={"segments": len(segments), "total_frames": timing.frames,
                            "has_audio": bool(asset.audio_codec)}))
        summary = (f"{len(segments)} segments of ~{payload.segment_seconds}s ({timing.frames} frames)"
                   f"{' + audio' if asset.audio_codec else ''} + assembly")

    from rendergrid.services.prediction import predict
    pred = predict(db, payload.type, payload.strategy, job.params or {}, asset)
    job.predicted_s = pred.get("seconds")
    extra = f"; {job.mode} mode (≤{job.max_parallel} parallel)"
    if job.predicted_s:
        extra += f"; predicted ~{job.predicted_s:.0f}s from {pred['samples']} similar job(s)"
    if job.deadline_at:
        extra += f", deadline in {payload.deadline_minutes} min"
    if held:
        extra += "; held until the Benchmark Lab releases it"
    name = asset.original_filename or f"the output of an earlier job ({str(asset.id)[:8]})"
    add_event(db, job.id, "created", f"Job created for {name}: {summary}{extra}",
              params=job.params, strategy=job.strategy, mode=job.mode, priority=payload.priority)
    db.commit()
    # Dispatch only after commit so a worker never sees an uncommitted task.
    dispatch_ready(db, r, job.id)
    db.refresh(job)
    return job


def claimable_count(db: Session, job_id: uuid.UUID | None = None) -> int:
    """Tasks that could start right now (due, queued, job active) — ignoring per-job caps."""
    stmt = (select(func.count()).select_from(Task).join(Job, Job.id == Task.job_id)
            .where(Task.status == "queued", Task.available_at <= now(), Job.status.in_(ACTIVE_JOB),
                   Job.cancel_requested.is_(False)))
    if job_id is not None:
        stmt = stmt.where(Task.job_id == job_id)
    return int(db.scalar(stmt) or 0)


QUALITY_SOURCES = ("compress", "convert", "watermark", "subtitles")


def quality_reference(db: Session, asset: MediaAsset) -> uuid.UUID:
    """The source an output was made from — quality is measured against it, never against a
    file the user picks (a different video would give a meaningless score)."""
    job = db.scalar(select(Job).where(Job.output_asset_id == asset.id))
    if job is None or job.type not in QUALITY_SOURCES:
        raise JobRejected("Quality analysis compares an output with its source: choose an output of a compress, "
                          "convert, watermark or subtitles job")
    if job.type == "convert" and (job.params or {}).get("format") == "gif":
        raise JobRejected("GIF outputs drop frames and colours by design; SSIM/PSNR against the source is not meaningful")
    ref = db.get(MediaAsset, job.input_asset_id)
    if ref is None or not ref.local_present:
        raise JobRejected("The source of this output is no longer on the local volume")
    return ref.id


def check_input(job_type: str, params: dict, asset: MediaAsset) -> None:
    """Reject jobs that cannot work on this input, before anything is queued."""
    if not asset.video_codec or (asset.content_type or "").startswith(("audio/", "image/")):
        raise JobRejected(f"{job_type} needs a video input; this file has no video stream")
    dur = asset.duration_s or 0
    if job_type == "trim" and dur and params["start_s"] >= dur:
        raise JobRejected(f"Trim start {params['start_s']:g}s is beyond the input's {dur:.1f}s duration")
    if job_type == "thumbnail" and dur and params["at_s"] >= dur:
        raise JobRejected(f"Thumbnail time {params['at_s']:g}s is beyond the input's {dur:.1f}s duration")
    if job_type == "extract_audio" and not asset.audio_codec:
        raise JobRejected("This video has no audio track to extract")
    if job_type in ("highlights", "short") and dur and dur < params["clip_seconds"] * 2:
        raise JobRejected(f"This video ({dur:.1f}s) is too short to pick highlights of {params['clip_seconds']}s")
    if job_type == "convert" and params.get("format") == "gif" and dur and dur > 600:
        raise JobRejected("GIFs are limited to the first 15 seconds; use a source shorter than 10 minutes")
    if job_type in ("transcribe", "subtitles"):
        from rendergrid.config import get_settings as _s
        from rendergrid.speech.catalog import installed
        if not asset.audio_codec:
            raise JobRejected("This video has no audio track, so there is no speech to transcribe")
        if dur > _s().max_transcribe_seconds:
            raise JobRejected(f"Transcription is limited to {_s().max_transcribe_seconds // 60} minutes per file")
        if not installed(_s().models_dir, _s().whisper_model):
            raise JobRejected("The speech model is not installed yet: run ./scripts/fetch-model.sh once (needs internet)")


def dispatch_ready(db: Session, r: redis.Redis, job_id: uuid.UUID | None = None) -> int:
    """Wake idle workers if there is claimable work. Returns the number of claimable tasks.
    (In SQS mode the doorbell is unused; the dispatcher sends next-in-line tasks instead.)"""
    n = claimable_count(db, job_id)
    queue.ring(r, n)
    return n


def not_runnable_reason(db: Session, task_id: uuid.UUID) -> str:
    """Why a queued task could not be claimed right now (for logs and metrics)."""
    row = db.execute(text("""
        SELECT t.status, t.available_at > now() AS backoff, j.status AS job_status, j.cancel_requested,
               j.max_parallel, (SELECT count(*) FROM tasks r WHERE r.job_id = t.job_id AND r.status = 'running') AS running
        FROM tasks t JOIN jobs j ON j.id = t.job_id WHERE t.id = :id"""), {"id": task_id}).first()
    if row is None:
        return "task gone"
    if row.backoff:
        return "retry backoff"
    if row.job_status not in ACTIVE_JOB or row.cancel_requested:
        return f"job {row.job_status}"
    if row.running >= row.max_parallel:
        return f"job at its cap ({row.running}/{row.max_parallel})"
    return "unknown"


def forget_dispatch(db: Session, task_id: uuid.UUID) -> None:
    """A delivered message could not be used (task not runnable yet): let the dispatcher re-send later."""
    db.execute(update(Task).where(Task.id == task_id, Task.status == "queued")
               .values(dispatched_at=None, sqs_message_id=None))
    db.commit()


# ---- user actions ---------------------------------------------------------------

def _close_open_tasks(db: Session, job_id: uuid.UUID, status: str = "cancelled") -> int:
    res = db.execute(update(Task).where(Task.job_id == job_id, Task.status.in_(OPEN_TASK))
                     .values(status=status, finished_at=now(), lease_expires_at=None))
    return res.rowcount


def request_cancel(db: Session, job: Job) -> Job:
    res = db.execute(update(Job).where(Job.id == job.id, Job.status.in_(("queued", "running", "paused")))
                     .values(status="cancelled", cancel_requested=True, finished_at=now()))
    if res.rowcount:
        n = _close_open_tasks(db, job.id)
        add_event(db, job.id, "cancelled", f"Cancelled by user; {n} unfinished task(s) stopped")
    db.commit()
    db.refresh(job)
    return job


def pause(db: Session, job: Job) -> Job:
    res = db.execute(update(Job).where(Job.id == job.id, Job.status.in_(ACTIVE_JOB)).values(status="paused"))
    if not res.rowcount:
        raise InvalidTransition(f"Cannot pause a {job.status} job")
    add_event(db, job.id, "paused", "Paused: running tasks finish their current unit; no new tasks start")
    db.commit()
    db.refresh(job)
    return job


def resume(db: Session, r: redis.Redis, job: Job) -> Job:
    res = db.execute(update(Job).where(Job.id == job.id, Job.status == "paused").values(status="running"))
    if not res.rowcount:
        raise InvalidTransition(f"Cannot resume a {job.status} job")
    add_event(db, job.id, "resumed", "Resumed")
    db.commit()
    _promote_assemble(db, r, job.id)
    dispatch_ready(db, r, job.id)
    db.refresh(job)
    return job


def retry_job(db: Session, r: redis.Redis, job: Job) -> Job:
    """Resume a failed job from its checkpoint: completed tasks are kept, dead and
    cancelled tasks get a fresh attempt budget."""
    res = db.execute(update(Job).where(Job.id == job.id, Job.status == "failed")
                     .values(status="running", error=None, finished_at=None))
    if not res.rowcount:
        raise InvalidTransition(f"Only failed jobs can be retried (job is {job.status})")
    reset = db.execute(update(Task).where(Task.job_id == job.id, Task.status.in_(("dead", "cancelled")))
                       .values(status="queued", attempts=0, error=None, progress=0.0, worker_id=None,
                               available_at=now(), finished_at=None, dispatched_at=None))
    db.execute(update(Task).where(Task.job_id == job.id, Task.kind == "assemble", Task.status == "queued")
               .values(status="pending"))
    kept = db.scalar(select(func.count()).where(Task.job_id == job.id, Task.status == "completed"))
    add_event(db, job.id, "retried", f"Retried from checkpoint: {reset.rowcount} task(s) requeued, "
                                     f"{kept} completed task(s) kept")
    db.commit()
    _promote_assemble(db, r, job.id)
    dispatch_ready(db, r, job.id)
    db.refresh(job)
    return job


# ---- worker-side transitions -------------------------------------------------------

# The scheduler's ordering: higher priority first, then earliest deadline (EDF),
# then oldest job; within a job, assembly first (it finishes the job), then segments
# in order, then audio.
_CANDIDATE_SQL = text("""
    SELECT t.id, t.job_id, j.max_parallel
    FROM tasks t JOIN jobs j ON j.id = t.job_id
    WHERE t.status = 'queued' AND t.available_at <= now()
      AND j.status IN ('queued', 'running') AND NOT j.cancel_requested
      AND (CAST(:task_id AS uuid) IS NULL OR t.id = CAST(:task_id AS uuid))
      AND (SELECT count(*) FROM tasks r WHERE r.job_id = t.job_id AND r.status = 'running') < j.max_parallel
    ORDER BY j.priority DESC, j.deadline_at ASC NULLS LAST, j.created_at ASC,
             CASE t.kind WHEN 'assemble' THEN 0 WHEN 'audio' THEN 2 ELSE 1 END, t.seq
    LIMIT 1
    FOR UPDATE OF t, j SKIP LOCKED
""")
# Claiming one *named* task (SQS mode): wait for row locks instead of skipping them. Skipping is right
# for "any task" (claim_next takes another one), but for a named task a transient lock held by a
# concurrent claim on the same job would otherwise look like "not runnable".
_NAMED_SQL = text(str(_CANDIDATE_SQL).replace("FOR UPDATE OF t, j SKIP LOCKED", "FOR UPDATE OF t, j"))


def _claim(db: Session, worker_id: str, task_id: uuid.UUID | None) -> Task | None:
    """Pick and claim one task in a single transaction.

    The job row is locked together with the task, so two workers cannot both take
    the last free slot of the same job; the running count is re-read after the
    lock is held (READ COMMITTED gives each statement a fresh snapshot)."""
    lease = get_settings().job_lease_seconds
    row = db.execute(_NAMED_SQL if task_id is not None else _CANDIDATE_SQL, {"task_id": task_id}).first()
    if row is None:
        db.rollback()
        return None
    running = db.scalar(select(func.count()).where(Task.job_id == row.job_id, Task.status == "running"))
    if running >= row.max_parallel:
        db.rollback()
        return None
    db.execute(update(Task).where(Task.id == row.id).values(
        status="running", worker_id=worker_id, attempts=Task.attempts + 1, started_at=now(),
        lease_expires_at=now() + timedelta(seconds=lease), progress=0.0, error=None))
    db.execute(update(Job).where(Job.id == row.job_id, Job.status == "queued")
               .values(status="running", started_at=now()))
    db.commit()
    return db.get(Task, row.id)


def claim(db: Session, task_id: uuid.UUID, worker_id: str) -> Task | None:
    """Claim a specific task (still subject to job state and its parallelism cap)."""
    return _claim(db, worker_id, task_id)


def claim_next(db: Session, worker_id: str) -> Task | None:
    """Claim the highest-ranked runnable task, or None if nothing is runnable."""
    return _claim(db, worker_id, None)


def _owned(task_id: uuid.UUID, worker_id: str):
    return and_(Task.id == task_id, Task.worker_id == worker_id, Task.status == "running")


def extend_lease(db: Session, task_id: uuid.UUID, worker_id: str) -> bool:
    lease = get_settings().job_lease_seconds
    res = db.execute(update(Task).where(_owned(task_id, worker_id))
                     .values(lease_expires_at=now() + timedelta(seconds=lease)))
    db.commit()
    return bool(res.rowcount)


def set_progress(db: Session, task_id: uuid.UUID, worker_id: str, progress: float) -> None:
    db.execute(update(Task).where(_owned(task_id, worker_id)).values(progress=progress))
    db.commit()


def job_should_stop(db: Session, job_id: uuid.UUID) -> bool:
    row = db.execute(select(Job.status, Job.cancel_requested).where(Job.id == job_id)).first()
    return row is None or row.cancel_requested or row.status in ("failed", "cancelled")


def complete_task(db: Session, r: redis.Redis, task: Task, worker_id: str, *, output_path: str | None,
                  output_bytes: int | None, output_frames: int | None = None,
                  output_asset: MediaAsset | None = None, message: str = "") -> bool:
    """Record a finished task (fenced on ownership). Finishing the final task completes the job."""
    if output_asset is not None:
        # Outputs belong to whoever owns the job (NULL for jobs created before authentication).
        output_asset.owner_id = db.scalar(select(Job.owner_id).where(Job.id == task.job_id))
        db.add(output_asset)
        db.flush()
    res = db.execute(update(Task).where(_owned(task.id, worker_id)).values(
        status="completed", progress=1.0, finished_at=now(), lease_expires_at=None,
        output_path=output_path, output_bytes=output_bytes, output_frames=output_frames))
    if not res.rowcount:
        db.rollback()
        return False
    if task.kind in FINAL_KINDS:
        done = db.execute(update(Job).where(Job.id == task.job_id, Job.status.in_(("running", "paused")))
                          .values(status="completed", finished_at=now(),
                                  output_asset_id=output_asset.id if output_asset else None))
        if not done.rowcount:
            # Job was cancelled/failed meanwhile: keep the task record, drop the output asset.
            db.rollback()
            return False
        add_event(db, task.job_id, "completed", message or "Job completed; output verified")
    db.commit()
    if task.kind in DEPENDENCY_KINDS:
        _promote_assemble(db, r, task.job_id)
    elif task.kind in FINAL_KINDS:
        _advance_workflow(db, r, task.job_id)
    return True


def _advance_workflow(db: Session, r: redis.Redis, job_id: uuid.UUID) -> None:
    """If this job belongs to a workflow, start the steps that were waiting for it."""
    run_id = db.scalar(select(Job.workflow_run_id).where(Job.id == job_id))
    if run_id:
        from rendergrid.services import workflows  # local import: workflows depends on this module
        workflows.advance(db, r, run_id)


def fail_task(db: Session, task: Task, worker_id: str, error: str, *, retryable: bool) -> str | None:
    """Retry with backoff if allowed, else dead-letter the task and fail the job.
    Returns the new task status, or None if this worker no longer owns the task."""
    error = error[:2000]
    if retryable and task.attempts < task.max_attempts:
        delay = backoff_seconds(task.attempts)
        res = db.execute(update(Task).where(_owned(task.id, worker_id)).values(
            status="queued", worker_id=None, lease_expires_at=None, progress=0.0, error=error,
            dispatched_at=None, available_at=now() + timedelta(seconds=delay)))
        if not res.rowcount:
            db.rollback()
            return None
        add_event(db, task.job_id, "task_retry",
                  f"{_label(task)} failed (attempt {task.attempts}/{task.max_attempts}); retrying in {delay}s",
                  task_id=str(task.id), error=error[:300])
        db.commit()
        return "queued"
    res = db.execute(update(Task).where(_owned(task.id, worker_id)).values(
        status="dead", finished_at=now(), lease_expires_at=None, error=error))
    if not res.rowcount:
        db.rollback()
        return None
    _fail_job(db, task, error, "deterministic error" if not retryable else "retries exhausted")
    db.commit()
    return "dead"


def _fail_job(db: Session, task: Task, error: str, why: str) -> None:
    add_event(db, task.job_id, "task_dead", f"{_label(task)} moved to dead-letter ({why})",
              task_id=str(task.id), error=error[:500])
    res = db.execute(update(Job).where(Job.id == task.job_id, Job.status.in_(("queued", "running", "paused")))
                     .values(status="failed", finished_at=now(), error=f"{_label(task)}: {error}"[:2000]))
    if res.rowcount:
        n = _close_open_tasks(db, task.job_id)
        add_event(db, task.job_id, "failed",
                  f"Job failed; {n} unfinished task(s) stopped. Completed tasks are kept for retry.")


def _label(task: Task) -> str:
    return {"video_segment": f"Segment {task.seq}", "audio": "Audio track",
            "assemble": "Assembly", "transcode": "Transcode"}.get(task.kind, task.kind)


def _promote_assemble(db: Session, r: redis.Redis, job_id: uuid.UUID) -> bool:
    """Queue the assembly task once every segment and the audio task have completed.
    Concurrent callers are safe: only one UPDATE can move it out of 'pending'."""
    dep = aliased(Task)
    unfinished = exists().where(dep.job_id == job_id, dep.kind.in_(DEPENDENCY_KINDS), dep.status != "completed")
    row = db.execute(update(Task).where(Task.job_id == job_id, Task.kind == "assemble",
                                        Task.status == "pending", ~unfinished)
                     .values(status="queued", available_at=now(), dispatched_at=None).returning(Task.id)).first()
    db.commit()
    if row is None:
        return False
    queue.ring(r)
    return True


# ---- recovery / dispatch loop ---------------------------------------------------------

def _recover(db: Session, task: Task, cond, why: str, requeued: list, dead: list) -> None:
    """Requeue a task whose worker is gone (with backoff), or dead-letter it on its last attempt."""
    stale = task.worker_id
    if task.attempts < task.max_attempts:
        delay = backoff_seconds(task.attempts)
        res = db.execute(update(Task).where(cond).values(
            status="queued", worker_id=None, lease_expires_at=None, progress=0.0, dispatched_at=None,
            available_at=now() + timedelta(seconds=delay), error=f"Worker {stale} {why}"))
        if res.rowcount:
            add_event(db, task.job_id, "task_requeued",
                      f"{_label(task)}: worker {stale} {why}; requeued "
                      f"(attempt {task.attempts}/{task.max_attempts}, retry in {delay}s)",
                      task_id=str(task.id), worker_id=stale)
            requeued.append(str(task.id))
    else:
        msg = f"Worker {stale} {why} on final attempt {task.attempts}/{task.max_attempts}"
        res = db.execute(update(Task).where(cond).values(
            status="dead", finished_at=now(), lease_expires_at=None, error=msg))
        if res.rowcount:
            _fail_job(db, task, msg, "retries exhausted")
            dead.append(str(task.id))
    db.commit()


def release_dead_worker(db: Session, r: redis.Redis, container_prefix: str, reason: str) -> dict:
    """Recover the running tasks of a worker whose container Docker reports as gone.

    Called by the controller as soon as it observes the container exit, instead of
    waiting for the 30 s lease to expire. Safe because a dead process cannot write
    again — and every worker write is fenced on ownership anyway. Worker IDs are
    "<container short id>-<suffix>", so the container prefix identifies them."""
    if len(container_prefix) < 12 or not container_prefix.isalnum():
        raise ValueError("container prefix must be a 12+ character container id")
    requeued, dead = [], []
    tasks = db.scalars(select(Task).where(Task.status == "running",
                                          Task.worker_id.like(f"{container_prefix[:12]}-%")))
    for task in list(tasks):
        cond = and_(Task.id == task.id, Task.status == "running", Task.worker_id == task.worker_id)
        _recover(db, task, cond, reason, requeued, dead)
    if requeued:
        dispatch_ready(db, r)
    return {"requeued": requeued, "dead": dead}


def reap(db: Session, r: redis.Redis) -> dict:
    """Run by one worker at a time (Redis lock): recover tasks whose worker stopped
    renewing its lease, queue ready assemblies, and wake workers for due tasks."""
    requeued, dead = [], []
    for task in list(db.scalars(select(Task).where(Task.status == "running", Task.lease_expires_at < now()))):
        cond = and_(Task.id == task.id, Task.status == "running", Task.lease_expires_at < now())
        _recover(db, task, cond, "stopped renewing its lease", requeued, dead)

    promoted = []
    for (job_id,) in db.execute(select(Task.job_id).where(Task.kind == "assemble", Task.status == "pending")).all():
        if _promote_assemble(db, r, job_id):
            promoted.append(str(job_id))
    claimable = dispatch_ready(db, r)
    from rendergrid.services import workflows  # safety net: failures, cancellations, missed hooks
    workflows.advance_all(db, r)
    return {"requeued": requeued, "dead": dead, "assembly_queued": promoted, "claimable": claimable}


# ---- read models -------------------------------------------------------------------

def job_stats(db: Session, job_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """Progress (weighted by task cost), task counts, and workers involved — per job."""
    if not job_ids:
        return {}
    eff = case((Task.status == "completed", 1.0), else_=Task.progress)
    out: dict[uuid.UUID, dict] = {}
    for job_id, num, den in db.execute(
        select(Task.job_id, func.sum(Task.weight * eff), func.sum(Task.weight))
        .where(Task.job_id.in_(job_ids)).group_by(Task.job_id)
    ):
        out[job_id] = {"progress": float(num / den) if den else 0.0, "counts": TaskCounts(), "workers": []}
    for job_id, status, n in db.execute(
        select(Task.job_id, Task.status, func.count()).where(Task.job_id.in_(job_ids))
        .group_by(Task.job_id, Task.status)
    ):
        c = out[job_id]["counts"]
        setattr(c, status, n)
        c.total += n
    for job_id, worker in db.execute(
        select(Task.job_id, Task.worker_id).where(Task.job_id.in_(job_ids), Task.worker_id.is_not(None))
        .distinct()
    ):
        out[job_id]["workers"].append(worker)
    return out


def with_stats(job, stats: dict) -> dict:
    """Merge computed stats into a serialisable job representation."""
    s = stats.get(job.id)
    data = {c: getattr(job, c) for c in (
        "id", "type", "status", "strategy", "segment_seconds", "total_frames", "params", "cancel_requested",
        "mode", "priority", "deadline_at", "max_parallel",
        "error", "input_asset_id", "output_asset_id", "created_at", "started_at", "finished_at",
        "input_asset", "output_asset", "predicted_s", "batch_id")}
    if s:
        data.update(progress=1.0 if job.status == "completed" else round(s["progress"], 4),
                    task_counts=s["counts"], workers=sorted(s["workers"]))
    else:  # Phase 1 jobs created before tasks existed
        data.update(progress=1.0 if job.status == "completed" else 0.0)
    return data
