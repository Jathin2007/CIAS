"""Processing-time prediction from this machine's own history — a small, explainable model.

For every completed job the *work* is measured as   source seconds × (pixels / 720p) × (fps / 30)
(just source seconds for audio-only work such as transcription), and the wall time from the
first task's start to completion. Jobs are grouped by operation (type, strategy, and preset or
format); within a group a line  wall = a + b·work  is fitted by least squares. Fewer than 3
similar jobs → the operation-level group; fewer than 3 there → no prediction (never a guess).
Accuracy is reported as leave-one-out mean absolute error on the same history."""

import math
import statistics
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from rendergrid.models import Job, MediaAsset

HISTORY = 300
MIN_SAMPLES = 3
AUDIO_TYPES = ("transcribe", "extract_audio")


@dataclass
class Sample:
    key: tuple
    work: float
    wall: float


def work_of(job_type: str, asset: MediaAsset, params: dict) -> float:
    d = float(asset.duration_s or 0)
    if job_type == "trim":
        d = max(0.0, min(float(params.get("end_s", d)), d) - float(params.get("start_s", 0)))
    if job_type in ("highlights", "short", "scenes", "quality") and d:
        pass
    if job_type == "convert" and params.get("format") == "gif":
        d = min(d, 15.0)
    if job_type in AUDIO_TYPES or job_type == "thumbnail":
        return d if job_type != "thumbnail" else 1.0
    px = (asset.width or 1280) * (asset.height or 720) / (1280 * 720)
    return d * px * (float(asset.fps or 30) / 30)


def key_of(job_type: str, strategy: str, params: dict) -> tuple:
    detail = params.get("preset") or params.get("format") or ""
    return (job_type, strategy, detail)


def history(db: Session) -> list[Sample]:
    jobs = db.scalars(select(Job).options(selectinload(Job.input_asset))
                      .where(Job.status == "completed", Job.started_at.is_not(None), Job.finished_at.is_not(None))
                      .order_by(Job.finished_at.desc()).limit(HISTORY)).all()
    out = []
    for j in jobs:
        wall = (j.finished_at - j.started_at).total_seconds()
        if j.input_asset is None or wall <= 0:
            continue
        out.append(Sample(key_of(j.type, j.strategy, j.params or {}), work_of(j.type, j.input_asset, j.params or {}), wall))
    return out


def _fit(points: list[tuple[float, float]]) -> tuple[float, float]:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in points) / sxx if sxx > 1e-9 else 0.0
    b = max(b, 0.0)                         # more work never takes less time
    return my - b * mx, b


def _loo_mae(points: list[tuple[float, float]]) -> float | None:
    if len(points) < MIN_SAMPLES + 1:
        return None
    errs = []
    for i in range(len(points)):
        a, b = _fit(points[:i] + points[i + 1:])
        errs.append(abs(max(0.5, a + b * points[i][0]) - points[i][1]))
    return statistics.fmean(errs)


def predict(db: Session, job_type: str, strategy: str, params: dict, asset: MediaAsset,
            samples: list[Sample] | None = None) -> dict:
    samples = samples if samples is not None else history(db)
    key = key_of(job_type, strategy, params)
    work = work_of(job_type, asset, params)
    for level, match in (("same operation and settings", lambda s: s.key == key),
                         ("same operation", lambda s: s.key[:2] == key[:2]),
                         ("same job type", lambda s: s.key[0] == key[0])):
        pts = [(s.work, s.wall) for s in samples if match(s)]
        if len(pts) >= MIN_SAMPLES:
            a, b = _fit(pts)
            secs = max(0.5, a + b * work)
            mae = _loo_mae(pts)
            return {"seconds": round(secs, 1), "low": round(max(0.5, secs - (mae or secs * 0.5)), 1),
                    "high": round(secs + (mae or secs * 0.5), 1), "samples": len(pts), "basis": level,
                    "loo_mae_s": round(mae, 1) if mae is not None else None, "work_units": round(work, 2),
                    "model": f"wall = {a:.2f} + {b:.3f} × work"}
    return {"seconds": None, "samples": 0, "basis": "no similar completed jobs on this machine yet",
            "work_units": round(work, 2)}


def accuracy(db: Session, limit: int = 50) -> dict:
    """How good were the predictions made at job creation, against what actually happened?"""
    jobs = db.scalars(select(Job).where(Job.status == "completed", Job.predicted_s.is_not(None),
                                        Job.started_at.is_not(None), Job.finished_at.is_not(None))
                      .order_by(Job.finished_at.desc()).limit(limit)).all()
    pairs = [(j.predicted_s, (j.finished_at - j.started_at).total_seconds()) for j in jobs]
    if not pairs:
        return {"jobs": 0}
    errs = [abs(p - a) for p, a in pairs]
    rel = [abs(p - a) / a for p, a in pairs if a > 0]
    return {"jobs": len(pairs), "mae_s": round(statistics.fmean(errs), 1),
            "median_abs_pct_error": round(statistics.median(rel) * 100, 1) if rel else None,
            "within_25pct": sum(1 for r in rel if r <= 0.25), "worst_s": round(max(errs), 1)}


def forecast_workers(arrivals_per_s: float, median_task_s: float | None) -> int:
    """Little's law: expected concurrent tasks = arrival rate × time each task spends running."""
    if not median_task_s or arrivals_per_s <= 0:
        return 0
    return math.ceil(arrivals_per_s * median_task_s - 1e-9)


def forecast(db: Session) -> dict:
    """Workers likely needed in the next minutes: tasks that arrived in the last 10 minutes × the
    median measured task duration (last 30 minutes). Zero when nothing arrived recently."""
    from datetime import timedelta

    from sqlalchemy import func

    from rendergrid.models import Task
    from rendergrid.services.jobs import now
    t = now()
    arrived = db.scalar(select(func.count()).select_from(Task).where(Task.created_at >= t - timedelta(minutes=10))) or 0
    rows = db.execute(select(Task.started_at, Task.finished_at).where(
        Task.status == "completed", Task.finished_at >= t - timedelta(minutes=30), Task.started_at.is_not(None))).all()
    durs = [(b - a).total_seconds() for a, b in rows if a and b]
    med = statistics.median(durs) if durs else None
    rate = arrived / 600
    return {"arrivals_10min": arrived, "median_task_s": round(med, 1) if med else None,
            "workers": forecast_workers(rate, med)}
