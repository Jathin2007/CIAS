import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from rendergrid import queue, storage
from rendergrid.db import get_db
from rendergrid.media.ffmpeg import tail
from rendergrid.models import Job, MediaAsset
from rendergrid.schemas import JobCreate, JobDetail, JobOut
from rendergrid.services import jobs as job_svc

router = APIRouter(prefix="/jobs", tags=["jobs"])

Status = Literal["queued", "running", "completed", "failed", "cancelled"]


def get_job(db: Session, job_id: uuid.UUID) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@router.post("", response_model=JobOut, status_code=201)
def create_job(payload: JobCreate, db: Session = Depends(get_db)):
    asset = db.get(MediaAsset, payload.input_asset_id)
    if asset is None or asset.kind != "upload":
        raise HTTPException(422, "input_asset_id must reference an uploaded file")
    return job_svc.create_job(db, queue.get_redis(), payload, asset)


@router.get("", response_model=list[JobOut])
def list_jobs(status: Status | None = None, input_asset_id: uuid.UUID | None = None,
              limit: int = 100, db: Session = Depends(get_db)):
    stmt = (select(Job).options(selectinload(Job.input_asset), selectinload(Job.output_asset))
            .order_by(Job.created_at.desc()).limit(min(max(limit, 1), 500)))
    if status:
        stmt = stmt.where(Job.status == status)
    if input_asset_id:
        stmt = stmt.where(Job.input_asset_id == input_asset_id)
    return list(db.scalars(stmt))


@router.get("/{job_id}", response_model=JobDetail)
def job_detail(job_id: uuid.UUID, db: Session = Depends(get_db)):
    return get_job(db, job_id)


@router.post("/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    return job_svc.request_cancel(db, get_job(db, job_id))


@router.get("/{job_id}/log", response_class=PlainTextResponse)
def job_log(job_id: uuid.UUID, lines: int = 200, db: Session = Depends(get_db)):
    get_job(db, job_id)
    path = storage.resolve(f"{storage.job_dir_rel(str(job_id))}/ffmpeg.log")
    if not path.is_file():
        return ""
    return tail(path, min(max(lines, 1), 1000))
