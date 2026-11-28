import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from rendergrid import queue, storage
from rendergrid.security.deps import Caller, ensure_owner, limited, require
from rendergrid.db import get_db
from rendergrid.media.ffmpeg import tail
from rendergrid.models import Job, MediaAsset, Task
from rendergrid.schemas import DeadTaskOut, JobCreate, JobDetail, JobOut
from rendergrid.services import jobs as svc

router = APIRouter(tags=["jobs"])

Status = Literal["queued", "running", "paused", "completed", "failed", "cancelled"]


def get_job(db: Session, job_id: uuid.UUID) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


def owned_job(db: Session, job_id: uuid.UUID, caller: Caller) -> Job:
    job = get_job(db, job_id)
    ensure_owner(caller, job.owner_id, "job")
    return job


def detail(db: Session, job: Job) -> JobDetail:
    db.refresh(job)
    data = svc.with_stats(job, svc.job_stats(db, [job.id]))
    return JobDetail.model_validate({**data, "events": job.events, "tasks": job.tasks})


@router.post("/jobs", response_model=JobOut, status_code=201)
def create_job(payload: JobCreate, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    asset = db.get(MediaAsset, payload.input_asset_id)
    if asset is None:
        raise HTTPException(422, "input_asset_id must reference an existing file")
    if not asset.local_present:  # evicted in hybrid mode: bring it back from S3 first (SHA-256 verified)
        from rendergrid.cloud.object_store import StoreError
        from rendergrid.cloud.sync import StorageActionError, restore_local
        try:
            restore_local(db, asset)
        except (StorageActionError, StoreError) as exc:
            raise HTTPException(409, f"Input is not on the local volume and could not be restored: {exc}") from exc
    try:
        job = svc.create_job(db, queue.get_redis(), payload, asset, storage.resolve(asset.stored_path),
                             owner_id=caller.user_id)
    except svc.JobRejected as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    return JobOut.model_validate(svc.with_stats(job, svc.job_stats(db, [job.id])))


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(status: Status | None = None, input_asset_id: uuid.UUID | None = None,
              limit: int = 100, db: Session = Depends(get_db)):
    stmt = (select(Job).options(selectinload(Job.input_asset), selectinload(Job.output_asset))
            .order_by(Job.created_at.desc()).limit(min(max(limit, 1), 500)))
    if status:
        stmt = stmt.where(Job.status == status)
    if input_asset_id:
        stmt = stmt.where(Job.input_asset_id == input_asset_id)
    jobs = list(db.scalars(stmt))
    stats = svc.job_stats(db, [j.id for j in jobs])
    return [JobOut.model_validate(svc.with_stats(j, stats)) for j in jobs]


@router.get("/jobs/{job_id}", response_model=JobDetail)
def job_detail(job_id: uuid.UUID, db: Session = Depends(get_db)):
    return detail(db, get_job(db, job_id))


@router.post("/jobs/{job_id}/cancel", response_model=JobDetail)
def cancel_job(job_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    return detail(db, svc.request_cancel(db, owned_job(db, job_id, caller)))


def _transition(fn, db: Session, job: Job, *args):
    try:
        return detail(db, fn(db, *args, job) if args else fn(db, job))
    except svc.InvalidTransition as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/jobs/{job_id}/pause", response_model=JobDetail)
def pause_job(job_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    return _transition(svc.pause, db, owned_job(db, job_id, caller))


@router.post("/jobs/{job_id}/resume", response_model=JobDetail)
def resume_job(job_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    return _transition(svc.resume, db, owned_job(db, job_id, caller), queue.get_redis())


@router.post("/jobs/{job_id}/retry", response_model=JobDetail)
def retry_job(job_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    """Retry a failed job from its checkpoint (completed tasks are reused)."""
    return _transition(svc.retry_job, db, owned_job(db, job_id, caller), queue.get_redis())


@router.get("/jobs/{job_id}/log", response_class=PlainTextResponse)
def job_log(job_id: uuid.UUID, lines: int = 200, db: Session = Depends(get_db)):
    get_job(db, job_id)
    path = storage.resolve(f"{storage.job_dir_rel(str(job_id))}/ffmpeg.log")
    if not path.is_file():
        return ""
    return tail(path, min(max(lines, 1), 1000))


@router.get("/tasks/dead", response_model=list[DeadTaskOut], tags=["tasks"])
def dead_letter(limit: int = 100, db: Session = Depends(get_db)):
    """Dead-letter queue: tasks that failed deterministically or exhausted their retries."""
    stmt = select(Task).where(Task.status == "dead").order_by(Task.finished_at.desc()).limit(min(max(limit, 1), 500))
    return list(db.scalars(stmt))
