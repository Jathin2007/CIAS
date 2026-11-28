"""Chaos Lab: inject one failure into one managed worker and measure the recovery.

Kinds:
  worker_kill   SIGKILL the container of a busy worker (a crash). The controller sees the exit on its
                next tick, removes the container, releases its tasks immediately and scales back up.
  worker_pause  freeze the container (a hung process: alive, but no heartbeat and no lease renewal).
                Recovery comes from whichever fires first: the reaper (lease expiry, 30 s) or the
                controller (heartbeat missing ≥ 20 s → kill and replace).

The API records the request (admin + explicit confirmation). The controller — the only Docker
client — picks a target among *managed, busy* workers and injects; Docker calls go through the
label-checked client, so nothing outside RenderGrid's own workers can be touched.
The measured timeline comes from Postgres (tasks, cluster events, the job), never estimates.
"""

import uuid
from datetime import timedelta

import redis
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.models import ChaosExperiment, ClusterEvent, Job, MediaAsset, Task
from rendergrid.schemas import CompressParams, JobCreate
from rendergrid.services import jobs as job_svc

TARGET_TIMEOUT = timedelta(seconds=120)   # no busy worker by then → the experiment fails
OBSERVE_TIMEOUT = timedelta(minutes=20)
MIN_BUSY_SECONDS = 1.0                    # let the task get going before we hit it
MAX_INPUT_SECONDS = 120
SEGMENT_SECONDS = 10


class ChaosRejected(ValueError):
    pass


class ChaosIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern="^(worker_kill|worker_pause)$")
    confirm: bool = Field(description="Must be true: the user confirmed the failure injection")
    input_asset_id: uuid.UUID | None = Field(None, description="Start a segmented test job from this file")
    job_id: uuid.UUID | None = Field(None, description="Or target a worker busy with this running job")


def create(db: Session, r: redis.Redis, body: ChaosIn, owner_id: uuid.UUID | None) -> ChaosExperiment:
    if not body.confirm:
        raise ChaosRejected("Confirm the experiment: it deliberately breaks a worker")
    if db.scalar(select(ChaosExperiment).where(ChaosExperiment.status.in_(("requested", "injected")))):
        raise ChaosRejected("Another experiment is still running; one at a time")
    job_id = body.job_id
    if body.input_asset_id:
        asset = db.get(MediaAsset, body.input_asset_id)
        if asset is None:
            raise ChaosRejected("Input file not found")
        if not asset.duration_s or asset.duration_s > MAX_INPUT_SECONDS:
            raise ChaosRejected(f"Use a file of at most {MAX_INPUT_SECONDS} s for chaos tests")
        if not asset.local_present:
            raise ChaosRejected("Restore this file to the local volume first (Storage Manager)")
        # Slow preset, source resolution, 10 s segments: each task runs long enough (several
        # controller ticks and heartbeats) to be caught mid-encode. Measured live: 4 s segments at
        # 720p finished before the controller ever saw a task older than 2 s.
        payload = JobCreate(type="compress", input_asset_id=asset.id, strategy="segmented",
                            segment_seconds=SEGMENT_SECONDS, mode="turbo", priority="high",
                            params=CompressParams(crf=23, preset="slow", max_height=None).model_dump())
        job = job_svc.create_job(db, r, payload, asset, storage.resolve(asset.stored_path), owner_id=owner_id)
        job_svc.add_event(db, job.id, "chaos", f"Test job for a {body.kind.replace('_', ' ')} experiment")
        job_id = job.id
    elif job_id:
        job = db.get(Job, job_id)
        if job is None or job.status not in ("queued", "running"):
            raise ChaosRejected("The target job must be queued or running")
    exp = ChaosExperiment(kind=body.kind, owner_id=owner_id, job_id=job_id, status="requested",
                          result={"timeline": [{"at": job_svc.now().isoformat(), "what": "requested"}]})
    db.add(exp)
    db.commit()
    db.refresh(exp)
    return exp


def cancel(db: Session, exp: ChaosExperiment) -> ChaosExperiment:
    if exp.status == "requested":
        exp.status, exp.finished_at, exp.error = "cancelled", job_svc.now(), "cancelled before injection"
        db.commit()
    return exp


# ---- controller side -------------------------------------------------------------------------

def pick_target(exp: ChaosExperiment, workers: list[dict]) -> dict | None:
    """``workers``: [{container_id, state, draining, heartbeat}] from the controller's view.
    Only running, non-draining workers that report a current task qualify."""
    for w in workers:
        hb = w.get("heartbeat") or {}
        if w["state"] != "running" or w.get("draining") or not hb.get("current_task"):
            continue
        if exp.job_id and hb.get("current_job") != str(exp.job_id):
            continue
        if float(hb.get("task_seconds") or MIN_BUSY_SECONDS) < MIN_BUSY_SECONDS:
            continue
        return w
    return None


def record_injection(db: Session, exp: ChaosExperiment, target: dict) -> None:
    hb = target.get("heartbeat") or {}
    t = job_svc.now()
    exp.status, exp.injected_at = "injected", t
    exp.target_container, exp.target_worker = target["container_id"][:12], hb.get("id")
    exp.target_task = uuid.UUID(hb["current_task"])
    if exp.job_id is None and hb.get("current_job"):
        exp.job_id = uuid.UUID(hb["current_job"])
    task = db.get(Task, exp.target_task)
    exp.result = {**exp.result, "target_kind": task.kind if task else None,
                  "target_attempt": task.attempts if task else None,
                  "timeline": exp.result.get("timeline", []) + [
                      {"at": t.isoformat(), "what": f"{'SIGKILL' if exp.kind == 'worker_kill' else 'paused (frozen)'} "
                                                    f"{exp.target_container} while it ran {task.kind if task else 'a task'}"}]}
    db.add(ClusterEvent(kind="chaos_injected", container=exp.target_container,
                        message=f"Chaos Lab: {exp.kind.replace('_', ' ')} on {exp.target_container} "
                                f"(task {str(exp.target_task)[:8]})", data={"experiment": str(exp.id)}))
    db.commit()


def observe(db: Session, exp: ChaosExperiment) -> None:
    """Rebuild the measured timeline after an injection; finish when the job is terminal."""
    t0 = exp.injected_at
    now = job_svc.now()
    marks: dict[str, float] = {}

    events = db.scalars(select(ClusterEvent).where(ClusterEvent.ts >= t0).order_by(ClusterEvent.id)).all()
    detected = next((e for e in events if e.container == exp.target_container
                     and e.kind in ("worker_failed", "worker_unhealthy")), None)
    if detected:
        marks["detected_s"] = (detected.ts - t0).total_seconds()
        marks["detected_by"] = detected.kind
    recovered = next((e for e in events if e.kind == "tasks_recovered" and e.container == exp.target_container), None)
    if recovered:
        marks["tasks_released_s"] = (recovered.ts - t0).total_seconds()
    replaced = next((e for e in events if e.kind == "scale_up" and (not detected or e.ts >= detected.ts)), None)
    if replaced:
        marks["replacement_started_s"] = (replaced.ts - t0).total_seconds()

    task = db.get(Task, exp.target_task) if exp.target_task else None
    if task is not None and task.started_at and task.started_at > t0:
        marks["task_restarted_s"] = (task.started_at - t0).total_seconds()
        marks["task_restarted_on"] = task.worker_id
        marks["task_attempts"] = task.attempts
    job = db.get(Job, exp.job_id) if exp.job_id else None
    out = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in marks.items()}

    if job is not None and job.status in ("completed", "failed", "cancelled"):
        out["job_status"] = job.status
        out["job_finished_s"] = round((job.finished_at - t0).total_seconds(), 1) if job.finished_at else None
        if job.status == "completed":
            frames_out = job.output_asset.video_frames if job.output_asset else None
            out["frames_expected"], out["frames_output"] = job.total_frames, frames_out
            out["frames_ok"] = job.total_frames is None or frames_out == job.total_frames
        dead = db.scalars(select(Task).where(Task.job_id == job.id, Task.status == "dead")).all()
        out["dead_tasks"] = len(dead)
        out["verdict"] = ("recovered: job completed with every frame after the failure"
                          if job.status == "completed" and out.get("frames_ok", True) and not dead
                          else f"not recovered: job {job.status}")
        exp.status, exp.finished_at = "completed", now
    elif now - t0 > OBSERVE_TIMEOUT:
        out["verdict"] = "timed out after 20 minutes without the job finishing"
        exp.status, exp.finished_at, exp.error = "failed", now, out["verdict"]
    exp.result = {**exp.result, **out}
    db.commit()


def expire_requests(db: Session) -> None:
    for exp in db.scalars(select(ChaosExperiment).where(ChaosExperiment.status == "requested")):
        job = db.get(Job, exp.job_id) if exp.job_id else None
        if job is not None and job.status in ("completed", "failed", "cancelled"):
            exp.status, exp.finished_at = "failed", job_svc.now()
            exp.error = (f"the test job {job.status} before any task ran long enough to target; "
                         "use a longer or higher-resolution input")
        elif job_svc.now() - exp.requested_at > TARGET_TIMEOUT:
            exp.status, exp.finished_at = "failed", job_svc.now()
            exp.error = "no busy worker to target within 120 s (is a job running?)"
    db.commit()
