"""Job lifecycle: creation, cancellation, claiming, completion and lease recovery.

State transitions are guarded by conditional UPDATEs so that concurrent actors
(API, multiple workers, the reaper) cannot clobber each other.
"""

import uuid
from datetime import UTC, datetime, timedelta

import redis
from sqlalchemy import and_, select, update
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.models import Job, JobEvent, MediaAsset
from rendergrid.schemas import JobCreate


def now() -> datetime:
    return datetime.now(UTC)


def add_event(db: Session, job_id: uuid.UUID, kind: str, message: str, **data) -> None:
    db.add(JobEvent(job_id=job_id, kind=kind, message=message, data=data))


def create_job(db: Session, r: redis.Redis, payload: JobCreate, asset: MediaAsset) -> Job:
    job = Job(
        type=payload.type,
        status="queued",
        params=payload.params.model_dump(),
        input_asset_id=asset.id,
        max_attempts=get_settings().job_max_attempts,
    )
    db.add(job)
    db.flush()
    add_event(db, job.id, "created", f"Compression job created for {asset.original_filename}",
              params=job.params)
    db.commit()
    # Enqueue only after commit so a worker can never see a job that isn't persisted.
    queue.enqueue(r, str(job.id))
    db.refresh(job)
    return job


def request_cancel(db: Session, job: Job) -> Job:
    if job.status in ("completed", "failed", "cancelled"):
        return job
    # A queued job is cancelled immediately; a running job is flagged and the
    # worker terminates FFmpeg on its next poll.
    res = db.execute(
        update(Job).where(Job.id == job.id, Job.status == "queued")
        .values(status="cancelled", cancel_requested=True, finished_at=now())
    )
    if res.rowcount:
        add_event(db, job.id, "cancelled", "Cancelled before processing started")
    else:
        db.execute(update(Job).where(Job.id == job.id, Job.status == "running")
                   .values(cancel_requested=True))
        add_event(db, job.id, "cancel_requested", "Cancellation requested; stopping FFmpeg")
    db.commit()
    db.refresh(job)
    return job


# ---- worker-side transitions ---------------------------------------------

def claim(db: Session, job_id: uuid.UUID, worker_id: str) -> Job | None:
    lease = get_settings().job_lease_seconds
    row = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "queued", Job.cancel_requested.is_(False))
        .values(status="running", worker_id=worker_id, attempts=Job.attempts + 1,
                started_at=now(), lease_expires_at=now() + timedelta(seconds=lease),
                progress=0.0, error=None)
        .returning(Job.id)
    ).first()
    if row is None:
        db.rollback()
        return None
    job = db.get(Job, job_id)
    add_event(db, job_id, "claimed", f"Claimed by worker {worker_id} (attempt {job.attempts})",
              worker_id=worker_id, attempt=job.attempts)
    db.commit()
    return job


def _owned(job_id: uuid.UUID, worker_id: str):
    return and_(Job.id == job_id, Job.worker_id == worker_id, Job.status == "running")


def extend_lease(db: Session, job_id: uuid.UUID, worker_id: str) -> bool:
    lease = get_settings().job_lease_seconds
    res = db.execute(update(Job).where(_owned(job_id, worker_id))
                     .values(lease_expires_at=now() + timedelta(seconds=lease)))
    db.commit()
    return bool(res.rowcount)


def set_progress(db: Session, job_id: uuid.UUID, worker_id: str, progress: float) -> None:
    db.execute(update(Job).where(_owned(job_id, worker_id)).values(progress=progress))
    db.commit()


def cancel_requested(db: Session, job_id: uuid.UUID) -> bool:
    return bool(db.scalar(select(Job.cancel_requested).where(Job.id == job_id)))


def finish(db: Session, job_id: uuid.UUID, worker_id: str, status: str, *, error: str | None = None,
           output_asset: MediaAsset | None = None, event: tuple[str, str, dict] | None = None) -> bool:
    """Write a terminal state — only if this worker still owns the job (fencing)."""
    values = dict(status=status, finished_at=now(), lease_expires_at=None, error=error)
    if status == "completed":
        values["progress"] = 1.0
    if output_asset is not None:
        db.add(output_asset)
        db.flush()
        values["output_asset_id"] = output_asset.id
    res = db.execute(update(Job).where(_owned(job_id, worker_id)).values(**values))
    if not res.rowcount:
        db.rollback()
        return False
    if event:
        kind, msg, data = event
        add_event(db, job_id, kind, msg, **data)
    db.commit()
    return True


# ---- recovery --------------------------------------------------------------

def reap(db: Session, r: redis.Redis, stale_queued_after_s: int = 60) -> dict:
    """Recover jobs whose worker lease expired, and re-dispatch queued jobs
    missing from Redis. Safe to run concurrently (guarded updates)."""
    requeued, failed, redispatched = [], [], []
    expired = db.scalars(select(Job).where(Job.status == "running", Job.lease_expires_at < now()))
    for job in list(expired):
        dead_worker = job.worker_id
        if job.attempts >= job.max_attempts:
            res = db.execute(update(Job).where(Job.id == job.id, Job.status == "running",
                                               Job.lease_expires_at < now())
                             .values(status="failed", finished_at=now(), lease_expires_at=None,
                                     error=f"Lease expired on attempt {job.attempts}/{job.max_attempts}; "
                                           f"giving up (last worker {dead_worker})"))
            if res.rowcount:
                add_event(db, job.id, "failed", "Exceeded max attempts after worker lease expiry",
                          worker_id=dead_worker)
                failed.append(str(job.id))
        else:
            res = db.execute(update(Job).where(Job.id == job.id, Job.status == "running",
                                               Job.lease_expires_at < now())
                             .values(status="queued", worker_id=None, lease_expires_at=None,
                                     queued_at=now(), progress=0.0))
            if res.rowcount:
                add_event(db, job.id, "requeued",
                          f"Worker {dead_worker} stopped renewing its lease; job requeued",
                          worker_id=dead_worker)
                requeued.append(str(job.id))
    db.commit()
    for jid in requeued:
        queue.enqueue(r, jid)

    cutoff = now() - timedelta(seconds=stale_queued_after_s)
    for job in db.scalars(select(Job).where(Job.status == "queued", Job.queued_at < cutoff)):
        if not queue.is_queued(r, str(job.id)):
            queue.enqueue(r, str(job.id))
            redispatched.append(str(job.id))
    return {"requeued": requeued, "failed": failed, "redispatched": redispatched}
