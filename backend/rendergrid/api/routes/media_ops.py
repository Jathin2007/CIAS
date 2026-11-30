"""Phase 8: batch processing, measured analyses, and HLS stream serving."""

import re
import uuid
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import queue, storage
from rendergrid.db import get_db
from rendergrid.models import Analysis, Batch, Job, MediaAsset
from rendergrid.schemas import JobCreate, JobType
from rendergrid.security.deps import Caller, ensure_owner, require
from rendergrid.services import jobs as svc

router = APIRouter(tags=["media operations"])

MAX_BATCH = 20
_HLS_FILE = re.compile(r"^(master\.m3u8|v[0-2]/(index\.m3u8|seg_\d{3}\.ts))$")


class BatchIn(BaseModel):
    name: str = Field("Batch", min_length=1, max_length=120)
    type: JobType
    params: dict = Field(default_factory=dict)
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BATCH)
    mode: str = Field("balanced", pattern="^(economy|balanced|turbo)$")


def _batch_view(db: Session, b: Batch, jobs: bool) -> dict:
    rows = db.scalars(select(Job).where(Job.batch_id == b.id).order_by(Job.created_at)).all()
    counts = Counter(j.status for j in rows)
    done = sum(counts[s] for s in ("completed", "failed", "cancelled"))
    out = {"id": str(b.id), "name": b.name, "type": b.type, "params": b.params, "created_at": b.created_at,
           "jobs_total": len(rows), "jobs_done": done, "status_counts": dict(counts), "rejected": b.rejected,
           "status": "running" if done < len(rows) else ("completed" if counts["completed"] == len(rows) else "finished with failures")}
    if jobs:
        names = {a.id: a.original_filename for a in db.scalars(select(MediaAsset).where(
            MediaAsset.id.in_({j.input_asset_id for j in rows})))} if rows else {}
        out["jobs"] = [{"id": str(j.id), "status": j.status, "input": names.get(j.input_asset_id, ""),
                        "output_asset_id": str(j.output_asset_id) if j.output_asset_id else None, "error": j.error}
                       for j in rows]
    return out


@router.post("/batches", status_code=201)
def create_batch(body: BatchIn, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    if len(set(body.asset_ids)) != len(body.asset_ids):
        raise HTTPException(422, "Each file can appear only once in a batch")
    try:  # validate the parameters once, before anything is created
        JobCreate(type=body.type, input_asset_id=body.asset_ids[0], params=body.params, mode=body.mode)
    except ValidationError as exc:
        raise HTTPException(422, f"Invalid parameters: {exc.errors()[0]['msg']}") from exc
    b = Batch(name=body.name.strip(), type=body.type, params=body.params, owner_id=caller.user_id, rejected=[])
    db.add(b)
    db.commit()
    rejected = []
    for aid in body.asset_ids:
        asset = db.get(MediaAsset, aid)
        if asset is None:
            rejected.append({"asset_id": str(aid), "reason": "file not found"})
            continue
        try:
            job = svc.create_job(db, queue.get_redis(), JobCreate(type=body.type, input_asset_id=aid, params=body.params,
                                                                  mode=body.mode),
                                 asset, storage.resolve(asset.stored_path), owner_id=caller.user_id)
            job.batch_id = b.id
            db.commit()
        except svc.JobRejected as exc:
            db.rollback()
            rejected.append({"asset_id": str(aid), "file": asset.original_filename, "reason": str(exc)})
    b = db.get(Batch, b.id)
    b.rejected = rejected
    db.commit()
    if len(rejected) == len(body.asset_ids):
        raise HTTPException(422, {"message": "No file in the batch could be processed", "rejected": rejected})
    return _batch_view(db, b, jobs=True)


@router.get("/batches")
def list_batches(limit: int = 30, db: Session = Depends(get_db)):
    rows = db.scalars(select(Batch).order_by(Batch.created_at.desc()).limit(min(max(limit, 1), 100))).all()
    return [_batch_view(db, b, jobs=False) for b in rows]


@router.get("/batches/{batch_id}")
def get_batch(batch_id: uuid.UUID, db: Session = Depends(get_db)):
    b = db.get(Batch, batch_id)
    if b is None:
        raise HTTPException(404, "Batch not found")
    return _batch_view(db, b, jobs=True)


@router.post("/batches/{batch_id}/cancel")
def cancel_batch(batch_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    b = db.get(Batch, batch_id)
    if b is None:
        raise HTTPException(404, "Batch not found")
    ensure_owner(caller, b.owner_id, "batch")
    for j in db.scalars(select(Job).where(Job.batch_id == b.id, Job.status.in_(("queued", "running", "paused")))):
        svc.request_cancel(db, j)
    return _batch_view(db, b, jobs=True)


@router.get("/analyses")
def list_analyses(asset_id: uuid.UUID | None = None, kind: str | None = None, job_id: uuid.UUID | None = None,
                  limit: int = 50, db: Session = Depends(get_db)):
    q = select(Analysis).order_by(Analysis.created_at.desc()).limit(min(max(limit, 1), 200))
    if job_id:
        q = q.where(Analysis.job_id == job_id)
    if asset_id:
        q = q.where(Analysis.asset_id == asset_id)
    if kind:
        q = q.where(Analysis.kind == kind)
    return [{"id": str(a.id), "job_id": str(a.job_id) if a.job_id else None, "asset_id": str(a.asset_id),
             "kind": a.kind, "result": a.result, "created_at": a.created_at} for a in db.scalars(q)]


@router.get("/media/{asset_id}/hls/{name:path}")
def hls_file(asset_id: uuid.UUID, name: str, db: Session = Depends(get_db)):
    """Serve one file of an HLS output. Only the exact names the worker writes are allowed."""
    asset = db.get(MediaAsset, asset_id)
    if asset is None or asset.content_type != "application/vnd.apple.mpegurl":
        raise HTTPException(404, "Not an HLS stream")
    if not _HLS_FILE.match(name):
        raise HTTPException(404, "No such file in this stream")
    base = storage.resolve(asset.stored_path).parent
    path = storage.resolve(f"{asset.stored_path.rsplit('/', 1)[0]}/{name}")
    if base not in path.parents and path.parent != base or not path.is_file():
        raise HTTPException(404, "No such file in this stream")
    ctype = "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else "video/mp2t"
    return FileResponse(path, media_type=ctype, headers={"Cache-Control": "no-cache" if name.endswith(".m3u8") else "max-age=3600"})


# ---- prediction and anomalies ---------------------------------------------------------------------

@router.post("/jobs/predict")
def predict_job(payload: JobCreate, db: Session = Depends(get_db)):
    """How long would this job take? Fitted on this machine's completed jobs; null without history."""
    from rendergrid.services import prediction
    asset = db.get(MediaAsset, payload.input_asset_id)
    if asset is None:
        raise HTTPException(404, "Input file not found")
    return prediction.predict(db, payload.type, payload.strategy, payload.params, asset)


@router.get("/predictions/accuracy")
def prediction_accuracy(db: Session = Depends(get_db)):
    from rendergrid.services import prediction
    return {**prediction.accuracy(db), "forecast": prediction.forecast(db)}


@router.get("/anomalies")
def list_anomalies(open_only: bool = False, limit: int = 50, db: Session = Depends(get_db)):
    from rendergrid.models import Anomaly
    q = select(Anomaly).order_by(Anomaly.opened_at.desc()).limit(min(max(limit, 1), 200))
    if open_only:
        q = q.where(Anomaly.closed_at.is_(None))
    return [{"id": a.id, "kind": a.kind, "severity": a.severity, "subject": a.subject, "message": a.message,
             "data": a.data, "opened_at": a.opened_at, "closed_at": a.closed_at} for a in db.scalars(q)]
