import time

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from rendergrid import __version__, queue, storage
from rendergrid.config import get_settings
from rendergrid.db import get_db
from rendergrid.models import JOB_STATUSES, TASK_STATUSES, Job, JobEvent, MediaAsset, Task

router = APIRouter(tags=["system"])
public_router = APIRouter(tags=["system"])  # no sign-in: used by healthchecks


@public_router.get("/health")
def health(db: Session = Depends(get_db)):
    checks = {}
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["database"] = f"error: {exc.__class__.__name__}"
    try:
        queue.get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {exc.__class__.__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "degraded", "version": __version__, "checks": checks},
                        status_code=200 if ok else 503)


def probe_ollama() -> dict:
    """Availability check only — lists installed models; does not run inference."""
    settings = get_settings()
    started = time.perf_counter()
    try:
        resp = httpx.get(f"{settings.ollama_url}/api/tags", timeout=2.0)
        resp.raise_for_status()
        models = [m.get("name") for m in resp.json().get("models", [])]
        return {
            "reachable": True,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "model": settings.ollama_model,
            "model_installed": settings.ollama_model in models,
        }
    except Exception as exc:  # noqa: BLE001
        return {"reachable": False, "model": settings.ollama_model, "error": exc.__class__.__name__}


def _ai_latency(db: Session) -> dict:
    from rendergrid.api.routes.ai import latency_stats  # local: keeps system routes importable without AI deps
    return latency_stats(db)


def _cluster_summary(r) -> dict:
    state = queue.cluster_state(r)
    if state is None:
        return {"controller_online": False}
    return {"controller_online": True, "desired": state["desired"], "active": state["active"],
            "demand": state["demand"], "vm": state["vm"], "host": state["host"],
            "containers": state["containers"], "summary": state["summary"]}


@router.get("/system/overview")
def overview(db: Session = Depends(get_db)):
    r = queue.get_redis()
    counts = dict.fromkeys(JOB_STATUSES, 0)
    for status, n in db.execute(select(Job.status, func.count()).group_by(Job.status)):
        counts[status] = n

    task_counts = dict.fromkeys(TASK_STATUSES, 0)
    for status, n in db.execute(select(Task.status, func.count()).group_by(Task.status)):
        task_counts[status] = n

    media_bytes = {k: 0 for k in ("upload", "output")}
    media_count = {k: 0 for k in ("upload", "output")}
    for kind, n, total in db.execute(
        select(MediaAsset.kind, func.count(), func.coalesce(func.sum(MediaAsset.size_bytes), 0))
        .group_by(MediaAsset.kind)
    ):
        media_count[kind] = n
        media_bytes[kind] = int(total)

    workers = queue.list_workers(r)
    events = db.execute(
        select(JobEvent.ts, JobEvent.kind, JobEvent.message, JobEvent.job_id)
        .order_by(JobEvent.id.desc()).limit(15)
    ).all()

    completed = db.execute(
        select(Job.id, Job.finished_at, Job.started_at, MediaAsset.size_bytes)
        .join(MediaAsset, MediaAsset.id == Job.input_asset_id)
        .where(Job.status == "completed").order_by(Job.finished_at.desc()).limit(12)
    ).all()
    out_sizes = dict(db.execute(
        select(Job.id, MediaAsset.size_bytes).join(MediaAsset, MediaAsset.id == Job.output_asset_id)
        .where(Job.id.in_([c.id for c in completed]))
    ).all()) if completed else {}

    return {
        "jobs": counts,
        "tasks": task_counts,
        "queue": {"length": task_counts["queued"]},
        "workers": {
            "total": len(workers),
            "busy": sum(1 for w in workers if w.get("state") == "busy"),
            "idle": sum(1 for w in workers if w.get("state") == "idle"),
            "items": workers,
        },
        "storage": {
            "scope": "docker_volume",
            "volume": storage.disk_usage(),
            "rendergrid_bytes": media_bytes,
            "rendergrid_files": media_count,
        },
        "ai": {**probe_ollama(), "latency": _ai_latency(db)},
        "recent_completions": [
            {
                "job_id": str(c.id),
                "finished_at": c.finished_at,
                "elapsed_s": (c.finished_at - c.started_at).total_seconds() if c.started_at else None,
                "input_bytes": c.size_bytes,
                "output_bytes": out_sizes.get(c.id),
            }
            for c in reversed(completed)
        ],
        "recent_events": [
            {"ts": e.ts, "kind": e.kind, "message": e.message, "job_id": str(e.job_id)} for e in events
        ],
        "cluster": _cluster_summary(r),
    }
