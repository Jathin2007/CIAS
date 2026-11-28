"""Benchmark Lab and Chaos Lab. Starting either changes the cluster (pinned worker counts, a
deliberately broken worker), so both need the admin role; reading and exporting needs a session.
The API only records requests: the controller performs every Docker action."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.db import get_db
from rendergrid.models import BenchmarkRun, ChaosExperiment, MediaAsset
from rendergrid.security.deps import Caller, require
from rendergrid.services import benchmarks as bench
from rendergrid.services import chaos

router = APIRouter(tags=["laboratory"])


def _run(db: Session, run_id: uuid.UUID) -> BenchmarkRun:
    run = db.get(BenchmarkRun, run_id)
    if run is None:
        raise HTTPException(404, "Benchmark not found")
    return run


def _run_view(run: BenchmarkRun, trials: bool = True) -> dict:
    done = sum(1 for t in run.trials if t.status in ("completed", "failed", "cancelled"))
    current = next((t for t in run.trials if t.status in ("warming", "running")), None)
    out = {"id": str(run.id), "name": run.name, "status": run.status, "input_asset_id": str(run.input_asset_id) if run.input_asset_id else None,
           "input_name": run.input_name, "config": run.config, "environment": run.environment, "error": run.error,
           "created_at": run.created_at, "started_at": run.started_at, "finished_at": run.finished_at,
           "trials_total": len(run.trials), "trials_done": done,
           "current": None if current is None else {"seq": current.seq, "strategy": current.strategy,
                                                    "workers": current.workers, "status": current.status,
                                                    "note": current.note, "job_id": str(current.job_id) if current.job_id else None},
           "summary": bench.summary(run)}
    if trials:
        out["trials"] = [bench.trial_row(t) for t in run.trials]
    return out


@router.get("/benchmarks")
def list_benchmarks(limit: int = 30, db: Session = Depends(get_db)):
    runs = db.scalars(select(BenchmarkRun).order_by(BenchmarkRun.created_at.desc()).limit(min(max(limit, 1), 100))).all()
    return [_run_view(r, trials=False) for r in runs]


@router.post("/benchmarks", status_code=201)
def create_benchmark(body: bench.BenchmarkIn, caller: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    asset = db.get(MediaAsset, body.input_asset_id)
    if asset is None:
        raise HTTPException(404, "Input file not found")
    try:
        return _run_view(bench.create(db, queue.get_redis(), body, asset, caller.user_id))
    except bench.BenchmarkRejected as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/benchmarks/{run_id}")
def get_benchmark(run_id: uuid.UUID, db: Session = Depends(get_db)):
    return _run_view(_run(db, run_id))


@router.post("/benchmarks/{run_id}/cancel")
def cancel_benchmark(run_id: uuid.UUID, _: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    return _run_view(bench.cancel(db, _run(db, run_id)))


def _download(body: str, media_type: str, name: str) -> Response:
    return Response(body, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        # The report is static: no scripts, no external loads, even if opened from the API origin.
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:"})


@router.get("/benchmarks/{run_id}/export.csv")
def export_csv(run_id: uuid.UUID, db: Session = Depends(get_db)):
    run = _run(db, run_id)
    return _download(bench.to_csv(run), "text/csv; charset=utf-8", f"rendergrid-benchmark-{str(run.id)[:8]}.csv")


@router.get("/benchmarks/{run_id}/export.html")
def export_html(run_id: uuid.UUID, db: Session = Depends(get_db)):
    run = _run(db, run_id)
    return _download(bench.to_html(run), "text/html; charset=utf-8", f"rendergrid-benchmark-{str(run.id)[:8]}.html")


# ---- chaos --------------------------------------------------------------------------------------

def _exp_view(e: ChaosExperiment) -> dict:
    return {"id": str(e.id), "kind": e.kind, "status": e.status, "job_id": str(e.job_id) if e.job_id else None,
            "target_container": e.target_container, "target_worker": e.target_worker,
            "target_task": str(e.target_task) if e.target_task else None, "requested_at": e.requested_at,
            "injected_at": e.injected_at, "finished_at": e.finished_at, "result": e.result, "error": e.error}


@router.get("/chaos")
def list_chaos(limit: int = 30, db: Session = Depends(get_db)):
    rows = db.scalars(select(ChaosExperiment).order_by(ChaosExperiment.requested_at.desc()).limit(min(max(limit, 1), 100))).all()
    return [_exp_view(e) for e in rows]


@router.post("/chaos", status_code=201)
def create_chaos(body: chaos.ChaosIn, caller: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    try:
        return _exp_view(chaos.create(db, queue.get_redis(), body, caller.user_id))
    except chaos.ChaosRejected as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/chaos/{exp_id}/cancel")
def cancel_chaos(exp_id: uuid.UUID, _: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    e = db.get(ChaosExperiment, exp_id)
    if e is None:
        raise HTTPException(404, "Experiment not found")
    return _exp_view(chaos.cancel(db, e))
