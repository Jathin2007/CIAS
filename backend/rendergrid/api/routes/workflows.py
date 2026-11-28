"""Workflows: validate, run (after explicit approval in the UI), inspect, cancel.
Works without the language model — a workflow can be written by hand."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.db import get_db
from rendergrid.security.deps import Caller, ensure_owner, require
from rendergrid.models import Job, MediaAsset, WorkflowRun
from rendergrid.schemas import MediaOut
from rendergrid.services import workflows as wf_svc
from rendergrid.services.jobs import job_stats

router = APIRouter(prefix="/workflows", tags=["workflows"])


class PlanIn(BaseModel):
    workflow: wf_svc.WorkflowIn
    input_asset_id: uuid.UUID
    prompt: str | None = Field(None, max_length=500)


class RunIn(PlanIn):
    origin: Literal["ai", "manual"] = "manual"


def _asset(db: Session, asset_id: uuid.UUID) -> MediaAsset:
    asset = db.get(MediaAsset, asset_id)
    if asset is None:
        raise HTTPException(404, "Input file not found")
    return asset


def _run_view(db: Session, run: WorkflowRun) -> dict:
    db.refresh(run)
    job_ids = [s.job_id for s in run.steps if s.job_id]
    stats = job_stats(db, job_ids)
    steps = []
    for s in run.steps:
        job = db.get(Job, s.job_id) if s.job_id else None
        st = stats.get(s.job_id, {}) if s.job_id else {}
        steps.append({
            "step_id": s.step_id, "op": s.op, "input": s.input_ref, "params": s.params, "status": s.status,
            "job_id": str(s.job_id) if s.job_id else None, "job_status": job.status if job else None,
            "progress": 1.0 if job and job.status == "completed" else round(st.get("progress", 0.0), 4),
            "error": job.error if job else None,
            "output": MediaOut.model_validate(job.output_asset).model_dump() if job and job.output_asset else None,
        })
    done = sum(1 for s in steps if s["status"] == "completed")
    return {"id": str(run.id), "name": run.name, "origin": run.origin, "prompt": run.prompt, "status": run.status,
            "error": run.error, "dag": run.dag, "estimate": run.estimate, "input_asset_id": str(run.input_asset_id),
            "created_at": run.created_at, "finished_at": run.finished_at, "steps": steps,
            "progress": sum(s["progress"] for s in steps) / len(steps) if steps else 0.0, "steps_done": done}


@router.post("/validate")
def validate(body: PlanIn, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    return wf_svc.plan(db, body.workflow, _asset(db, body.input_asset_id), prompt=body.prompt)


@router.post("", status_code=201)
def run(body: RunIn, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    try:
        r = wf_svc.start(db, queue.get_redis(), body.workflow, _asset(db, body.input_asset_id), body.origin, body.prompt,
                         owner_id=caller.user_id)
    except wf_svc.WorkflowRejected as exc:
        raise HTTPException(422, {"message": "Workflow is not valid", "validation": exc.validation}) from exc
    return _run_view(db, r)


@router.get("")
def list_runs(limit: int = 30, db: Session = Depends(get_db)):
    runs = db.scalars(select(WorkflowRun).order_by(WorkflowRun.created_at.desc()).limit(min(max(limit, 1), 100))).all()
    return [{"id": str(r.id), "name": r.name, "origin": r.origin, "status": r.status, "created_at": r.created_at,
             "finished_at": r.finished_at, "steps": len(r.steps),
             "steps_done": sum(1 for s in r.steps if s.status == "completed")} for r in runs]


@router.get("/{run_id}")
def get_run(run_id: uuid.UUID, db: Session = Depends(get_db)):
    r = db.get(WorkflowRun, run_id)
    if r is None:
        raise HTTPException(404, "Workflow run not found")
    return _run_view(db, r)


@router.post("/{run_id}/cancel")
def cancel(run_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    r = db.get(WorkflowRun, run_id)
    if r is None:
        raise HTTPException(404, "Workflow run not found")
    ensure_owner(caller, r.owner_id, "workflow run")
    return _run_view(db, wf_svc.cancel(db, r))
