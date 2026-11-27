"""Cluster, scheduler and metrics read models, plus the operator policy.

The API never talks to Docker. It reads what the controller publishes (Redis) and
records (Postgres), and writes only the validated policy row the controller reads.
"""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.db import get_db
from rendergrid.models import ClusterEvent, ClusterPolicy, Job, MetricSample
from rendergrid.schemas import PolicyIn
from rendergrid.services import scheduling
from rendergrid.services.jobs import now

router = APIRouter(tags=["cluster"])


def _policy(db: Session) -> ClusterPolicy:
    p = db.get(ClusterPolicy, 1)
    if p is None:
        p = ClusterPolicy(id=1, autoscale=True, min_workers=1, max_workers=3)
        db.add(p)
        db.commit()
    return p


@router.get("/cluster")
def cluster(db: Session = Depends(get_db)):
    state = queue.cluster_state(queue.get_redis())
    p = _policy(db)
    events = db.scalars(select(ClusterEvent).order_by(ClusterEvent.id.desc()).limit(40)).all()
    return {
        "controller_online": state is not None,
        "state": state,
        "policy": {"autoscale": p.autoscale, "min_workers": p.min_workers, "max_workers": p.max_workers,
                   "hard_max": 3, "updated_at": p.updated_at},
        "events": [{"id": e.id, "ts": e.ts, "kind": e.kind, "container": e.container, "message": e.message,
                    "data": e.data} for e in events],
    }


@router.put("/cluster/policy")
def set_policy(body: PolicyIn, db: Session = Depends(get_db)):
    if body.min_workers > body.max_workers:
        raise HTTPException(422, "min_workers must not exceed max_workers")
    p = _policy(db)
    changes = {k: (getattr(p, k), v) for k, v in body.model_dump().items() if getattr(p, k) != v}
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    if changes:
        desc = ", ".join(f"{k} {a}→{b}" for k, (a, b) in changes.items())
        db.add(ClusterEvent(kind="policy_changed", message=f"Policy changed: {desc}",
                            data={k: v for k, (_, v) in changes.items()}))
    db.commit()
    return {"autoscale": p.autoscale, "min_workers": p.min_workers, "max_workers": p.max_workers}


def _num(v) -> float | None:
    return float(v) if v is not None else None


@router.get("/metrics")
def metric_series(minutes: int = 15, db: Session = Depends(get_db)):
    """Time series for charts, bucketed to keep payloads small."""
    minutes = max(1, min(minutes, 120))
    bucket = 5 if minutes <= 15 else 15 if minutes <= 60 else 30
    since = now() - timedelta(minutes=minutes)
    rows = db.execute(text("""
        SELECT to_timestamp(floor(extract(epoch FROM ts) / :b) * :b) AS bucket, scope, name,
               avg(cpu_pct) AS cpu, avg(mem_bytes) AS mem, max(mem_limit) AS lim,
               avg((data->>'active')::float) AS active, avg((data->>'desired')::float) AS desired,
               avg((data->>'demand')::float) AS demand, avg((data->>'runnable')::float) AS runnable
        FROM metric_samples WHERE ts >= :since
        GROUP BY 1, 2, 3 ORDER BY 1
    """), {"b": bucket, "since": since}).all()
    vm, cluster_rows, containers = [], [], {}
    for r in rows:
        if r.scope == "vm":
            # (Row.t is a SQLAlchemy attribute, hence the "bucket" alias)
            vm.append({"t": r.bucket, "cpu_pct": r.cpu, "mem_bytes": _num(r.mem), "mem_total": r.lim})
        elif r.scope == "cluster":
            cluster_rows.append({"t": r.bucket, "active": r.active, "desired": r.desired, "demand": r.demand,
                                 "runnable": r.runnable})
        else:
            containers.setdefault(r.name, []).append({"t": r.bucket, "cpu_pct": r.cpu, "mem_bytes": _num(r.mem)})
    return {"bucket_seconds": bucket, "vm": vm, "cluster": cluster_rows, "containers": containers}


@router.get("/scheduler/queue")
def scheduler_queue(db: Session = Depends(get_db)):
    """Active jobs in the order the scheduler serves them, with their limits and deadline risk."""
    jobs = db.scalars(
        select(Job).where(Job.status.in_(("queued", "running", "paused")))
        .order_by(Job.priority.desc(), Job.deadline_at.asc().nulls_last(), Job.created_at.asc())
    ).all()
    counts = {
        (r.job_id, r.status): r.n for r in db.execute(text(
            "SELECT job_id, status, count(*) AS n FROM tasks WHERE job_id = ANY(:ids) GROUP BY job_id, status"),
            {"ids": [j.id for j in jobs]})
    } if jobs else {}
    fps = scheduling.segment_throughput_fps(db)
    out = []
    for rank, j in enumerate(jobs, 1):
        est = scheduling.estimate(db, j, fps=fps)
        c = {s: counts.get((j.id, s), 0) for s in ("pending", "queued", "running", "completed", "dead")}
        out.append({
            "rank": rank, "job_id": j.id, "status": j.status, "strategy": j.strategy, "mode": j.mode,
            "priority": j.priority, "deadline_at": j.deadline_at, "max_parallel": j.max_parallel,
            "created_at": j.created_at, "source": j.input_asset.original_filename if j.input_asset else None,
            "tasks": c, "remaining_frames": est.remaining_frames, "estimate_seconds": est.seconds_needed,
            "estimated_finish": est.finish_at, "at_risk": est.at_risk,
        })
    need, runnable, running = scheduling.demand(db)
    return {"jobs": out, "demand": need, "runnable_tasks": runnable, "running_tasks": running,
            "fps_per_worker": round(fps, 2) if fps else None,
            "ordering": "priority (high→low), then earliest deadline, then oldest job; "
                        "each job limited to its mode's parallelism"}
