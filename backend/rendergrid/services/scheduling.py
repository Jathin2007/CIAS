"""Scheduling read models shared by the controller and the API.

Estimates use *measured* throughput from recently completed segment tasks on this
machine; with no history, no estimate is made (and no job is escalated).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from rendergrid.models import ClusterPolicy, Job, Task
from rendergrid.services.jobs import now

ASSEMBLY_ALLOWANCE_S = 5.0
SAFETY_FACTOR = 1.2


def segment_throughput_fps(db: Session, sample: int = 30) -> float | None:
    """Frames per second per worker, from the most recent completed segment tasks."""
    rows = db.execute(
        select(Task.output_frames, Task.started_at, Task.finished_at)
        .where(Task.kind == "video_segment", Task.status == "completed",
               Task.output_frames.is_not(None), Task.started_at.is_not(None), Task.finished_at.is_not(None))
        .order_by(Task.finished_at.desc()).limit(sample)
    ).all()
    frames = sum(r.output_frames for r in rows)
    secs = sum((r.finished_at - r.started_at).total_seconds() for r in rows)
    return frames / secs if rows and secs > 0 else None


def demand(db: Session) -> tuple[int, int, int]:
    """(worker demand, runnable tasks, running tasks) over active jobs.
    demand = Σ_jobs min(max_parallel, running + runnable)."""
    rows = db.execute(text("""
        SELECT j.max_parallel,
               count(*) FILTER (WHERE t.status = 'running') AS running,
               count(*) FILTER (WHERE t.status = 'queued' AND t.available_at <= now()) AS runnable
        FROM jobs j JOIN tasks t ON t.job_id = j.id
        WHERE j.status IN ('queued', 'running') AND NOT j.cancel_requested
        GROUP BY j.id, j.max_parallel
    """)).all()
    need = sum(min(r.max_parallel, r.running + r.runnable) for r in rows)
    return need, sum(r.runnable for r in rows), sum(r.running for r in rows)


@dataclass
class DeadlineEstimate:
    remaining_frames: int
    fps_per_worker: float | None
    seconds_needed: float | None
    finish_at: datetime | None
    at_risk: bool | None   # None = cannot estimate


def estimate(db: Session, job: Job, parallel: int | None = None, fps: float | None = None) -> DeadlineEstimate:
    remaining = int(db.scalar(
        select(func.coalesce(func.sum(Task.weight), 0))
        .where(Task.job_id == job.id, Task.kind == "video_segment", Task.status != "completed")
    ) or 0)
    fps = fps if fps is not None else segment_throughput_fps(db)
    if job.strategy != "segmented" or fps is None:
        return DeadlineEstimate(remaining, fps, None, None, None)
    p = parallel or job.max_parallel
    secs = remaining / (fps * p) + ASSEMBLY_ALLOWANCE_S
    finish = now() + timedelta(seconds=secs * SAFETY_FACTOR)
    risk = None if job.deadline_at is None else finish > job.deadline_at
    return DeadlineEstimate(remaining, round(fps, 2), round(secs, 1), finish, risk)


def jobs_with_deadlines(db: Session) -> list[Job]:
    return list(db.scalars(select(Job).where(
        Job.deadline_at.is_not(None), Job.status.in_(("queued", "running")), Job.cancel_requested.is_(False))))


def escalate_at_risk(db: Session) -> list[tuple[uuid.UUID, int, int]]:
    """Raise max_parallel to 3 for segmented jobs predicted to miss their deadline.
    Returns (job_id, old, new) for each escalation."""
    from rendergrid.services.jobs import add_event  # local import avoids a cycle

    changed = []
    fps = segment_throughput_fps(db)
    if fps is None:
        return changed
    for job in jobs_with_deadlines(db):
        if job.strategy != "segmented" or job.max_parallel >= 3:
            continue
        est = estimate(db, job, fps=fps)
        if est.at_risk:
            old = job.max_parallel
            job.max_parallel = 3
            add_event(db, job.id, "deadline_escalated",
                      f"Deadline at risk: estimated {est.seconds_needed:.0f}s at {old} parallel "
                      f"({est.remaining_frames} frames left, {fps:.1f} fps/worker measured); parallelism raised to 3",
                      old=old, new=3)
            changed.append((job.id, old, 3))
    db.commit()
    return changed


def get_policy(db: Session) -> ClusterPolicy:
    """The single policy row, created with defaults if missing."""
    p = db.get(ClusterPolicy, 1)
    if p is None:
        p = ClusterPolicy(id=1, autoscale=True, min_workers=1, max_workers=3)
        db.add(p)
        db.commit()
    return p
