"""Anomaly detection over measured state. Each rule compares a measurement with what RenderGrid
expects; an anomaly is opened once per (kind, subject) and closed when the condition clears."""

import statistics
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid.models import Anomaly, Job, Task
from rendergrid.services.jobs import now

GiB = 1024 ** 3


def _open(db: Session, found: dict[tuple[str, str], dict]) -> list[Anomaly]:
    """Reconcile: open new findings, refresh existing ones, close those that no longer hold."""
    current = {(a.kind, a.subject): a for a in db.scalars(select(Anomaly).where(Anomaly.closed_at.is_(None)))}
    opened = []
    for key, f in found.items():
        if key in current:
            current[key].message, current[key].data = f["message"], f["data"]
        else:
            a = Anomaly(kind=key[0], subject=key[1], severity=f["severity"], message=f["message"], data=f["data"])
            db.add(a)
            opened.append(a)
    for key, a in current.items():
        if key not in found:
            a.closed_at = now()
    db.commit()
    return opened


def scan(db: Session, vm_mem_available: int | None = None, idle_workers: int = 0) -> list[Anomaly]:
    t = now()
    found: dict[tuple[str, str], dict] = {}

    # 1. A job running far longer than its own prediction.
    for j in db.scalars(select(Job).where(Job.status == "running", Job.predicted_s.is_not(None),
                                          Job.started_at.is_not(None))):
        el = (t - j.started_at).total_seconds()
        if el > max(2 * j.predicted_s, j.predicted_s + 30):
            found[("slow_job", str(j.id))] = {"severity": "warning", "data": {"elapsed_s": round(el), "predicted_s": j.predicted_s},
                                               "message": f"Job {str(j.id)[:8]} has run {el:.0f}s; predicted {j.predicted_s:.0f}s"}

    # 2. A straggler segment: much slower than its siblings in the same job.
    for task in db.scalars(select(Task).where(Task.status == "running", Task.kind == "video_segment",
                                              Task.started_at.is_not(None))):
        done = db.execute(select(Task.started_at, Task.finished_at).where(
            Task.job_id == task.job_id, Task.kind == "video_segment", Task.status == "completed")).all()
        durs = [(b - a).total_seconds() for a, b in done if a and b]
        if len(durs) >= 2:
            med = statistics.median(durs)
            el = (t - task.started_at).total_seconds()
            if el > max(3 * med, med + 20):
                found[("straggler", str(task.id))] = {
                    "severity": "warning", "data": {"elapsed_s": round(el), "sibling_median_s": round(med, 1), "worker": task.worker_id},
                    "message": f"Segment {task.seq} of job {str(task.job_id)[:8]} on {task.worker_id} has run {el:.0f}s; "
                               f"its siblings took {med:.0f}s"}

    # 3. A burst of dead-lettered tasks.
    dead = db.scalar(select(func.count()).select_from(Task).where(Task.status == "dead",
                                                                   Task.finished_at >= t - timedelta(minutes=15))) or 0
    if dead >= 3:
        found[("failure_burst", "cluster")] = {"severity": "critical", "data": {"dead_tasks_15min": dead},
                                               "message": f"{dead} tasks were dead-lettered in the last 15 minutes"}

    # 4. Memory pressure in the Docker VM.
    if vm_mem_available is not None and vm_mem_available < GiB:
        found[("memory_pressure", "docker-vm")] = {"severity": "warning", "data": {"available_bytes": vm_mem_available},
                                                   "message": f"Docker VM has only {vm_mem_available / GiB:.2f} GiB available"}

    # 5. Work waiting while workers are idle (the scheduler or dispatch is stuck).
    stuck = db.scalar(select(func.count()).select_from(Task).join(Job, Job.id == Task.job_id).where(
        Task.status == "queued", Task.available_at <= t - timedelta(minutes=5),
        Job.status.in_(("queued", "running")))) or 0
    if stuck and idle_workers:
        found[("stuck_queue", "cluster")] = {"severity": "critical", "data": {"tasks": stuck, "idle_workers": idle_workers},
                                             "message": f"{stuck} task(s) claimable for over 5 minutes while {idle_workers} worker(s) are idle"}
    return _open(db, found)
