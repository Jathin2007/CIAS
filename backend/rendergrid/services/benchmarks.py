"""Benchmark Lab: the same input through a matrix of strategy × worker count, measured.

The controller calls ``advance`` every tick. One trial runs at a time:

    waiting → warming (policy pinned to N workers; wait for exactly N healthy, idle workers and
               no other active jobs) → running (its job is released) → completed | failed

Every trial's job is created up front by the API, *held* (paused, fully planned): planning a
segmented job reads the source file, and the controller deliberately has no media access. The
controller only releases (resumes) the job when its trial starts; times are measured from then.

Only measured values are stored: wall time and queue wait from job timestamps, frames and size
from the verified output, distinct workers from task records, Docker VM CPU/memory from the
controller's metric samples. The previous cluster policy is restored when the run ends.
"""

import csv
import html
import io
import statistics
import uuid
from datetime import timedelta

import redis
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid import __version__, storage
from rendergrid.config import get_settings
from rendergrid.models import BenchmarkRun, BenchmarkTrial, ClusterEvent, Job, MediaAsset, MetricSample, Task
from rendergrid.schemas import CompressParams, JobCreate
from rendergrid.services import jobs as job_svc
from rendergrid.services.scheduling import get_policy

MAX_TRIALS = 12
MAX_INPUT_SECONDS = 120        # keep heavy tests bounded on a 16 GB laptop (Docker VM is 8 GB)
WARM_TIMEOUT = timedelta(seconds=180)
TRIAL_TIMEOUT = timedelta(minutes=30)
ACTIVE_JOB = ("queued", "running")


class BenchmarkRejected(ValueError):
    pass


class Cell(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy: str = Field(pattern="^(single|segmented)$")
    workers: int = Field(ge=1, le=3)


class BenchmarkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    input_asset_id: uuid.UUID
    params: CompressParams = CompressParams(crf=28, preset="veryfast", max_height=720)
    segment_seconds: int = Field(6, ge=2, le=30)
    matrix: list[Cell] = Field(min_length=1, max_length=6)
    repeats: int = Field(1, ge=1, le=3)

    @field_validator("matrix")
    @classmethod
    def _distinct(cls, v: list[Cell]) -> list[Cell]:
        if len({(c.strategy, c.workers) for c in v}) != len(v):
            raise ValueError("matrix cells must be distinct")
        return v


def create(db: Session, r: redis.Redis, body: BenchmarkIn, asset: MediaAsset,
           owner_id: uuid.UUID | None) -> BenchmarkRun:
    if not asset.duration_s or asset.duration_s > MAX_INPUT_SECONDS:
        raise BenchmarkRejected(f"Benchmark inputs must be at most {MAX_INPUT_SECONDS} s long "
                                f"(this one is {asset.duration_s or 0:.0f} s)")
    if not asset.local_present:
        raise BenchmarkRejected("Restore this file to the local volume first (Storage Manager)")
    if len(body.matrix) * body.repeats > MAX_TRIALS:
        raise BenchmarkRejected(f"At most {MAX_TRIALS} trials per run")
    run = BenchmarkRun(name=body.name.strip(), owner_id=owner_id, input_asset_id=asset.id,
                       input_name=asset.original_filename or f"output {str(asset.id)[:8]}", status="queued",
                       config={"params": body.params.model_dump(), "segment_seconds": body.segment_seconds,
                               "matrix": [c.model_dump() for c in body.matrix], "repeats": body.repeats})
    db.add(run)
    db.flush()
    db.commit()
    seq = 0
    try:
        for rep in range(1, body.repeats + 1):        # interleave repeats so drift affects every cell
            for c in body.matrix:
                payload = JobCreate(type="compress", input_asset_id=asset.id, params=body.params.model_dump(),
                                    strategy=c.strategy, segment_seconds=body.segment_seconds,
                                    mode="turbo", priority="high")
                job = job_svc.create_job(db, r, payload, asset, storage.resolve(asset.stored_path),
                                         owner_id=owner_id, held=True)
                db.add(BenchmarkTrial(run_id=run.id, seq=seq, strategy=c.strategy, workers=c.workers,
                                      repeat=rep, job_id=job.id))
                db.commit()
                seq += 1
    except job_svc.JobRejected as exc:
        db.rollback()
        cancel(db, db.get(BenchmarkRun, run.id))
        raise BenchmarkRejected(f"This input cannot be benchmarked: {exc}") from exc
    db.refresh(run)
    return run


# ---- driver (runs inside the controller) ---------------------------------------------------

def _event(db: Session, message: str, **data) -> None:
    db.add(ClusterEvent(kind="benchmark", message=message, data=data))


def _pin(db: Session, n: int) -> None:
    p = get_policy(db)
    p.autoscale, p.min_workers, p.max_workers = False, n, n


def _restore(db: Session, run: BenchmarkRun) -> None:
    if run.saved_policy:
        p = get_policy(db)
        p.autoscale, p.min_workers, p.max_workers = (run.saved_policy["autoscale"], run.saved_policy["min_workers"],
                                                     run.saved_policy["max_workers"])
        _event(db, f"Benchmark '{run.name}' ended; worker policy restored", run=str(run.id))
        run.saved_policy = None


def _other_active_jobs(db: Session, own_job: uuid.UUID | None) -> int:
    q = select(func.count()).select_from(Job).where(Job.status.in_(ACTIVE_JOB))
    if own_job:
        q = q.where(Job.id != own_job)
    return db.scalar(q) or 0


def advance(db: Session, r: redis.Redis, *, healthy: int, busy: int, environment: dict | None = None) -> None:
    """One step of the active run. ``healthy``/``busy`` are the controller's live worker counts."""
    run = db.scalar(select(BenchmarkRun).where(BenchmarkRun.status == "running"))
    if run is None:
        run = db.scalar(select(BenchmarkRun).where(BenchmarkRun.status == "queued").order_by(BenchmarkRun.created_at))
        if run is None:
            return
        p = get_policy(db)
        s = get_settings()
        run.saved_policy = {"autoscale": p.autoscale, "min_workers": p.min_workers, "max_workers": p.max_workers}
        run.status, run.started_at = "running", job_svc.now()
        run.environment = {"app_version": __version__, "queue_mode": s.queue_mode, "storage_mode": s.storage_mode,
                           "ffmpeg_threads_per_worker": s.ffmpeg_threads, "worker_memory_bytes": s.worker_memory_bytes,
                           "worker_cpus": s.worker_nano_cpus / 1e9, **(environment or {})}
        _event(db, f"Benchmark '{run.name}' started ({len(run.trials)} trials); worker policy saved", run=str(run.id))
        db.commit()

    trial = next((t for t in run.trials if t.status not in ("completed", "failed", "cancelled")), None)
    now = job_svc.now()
    if trial is None:
        run.status, run.finished_at = "completed", now
        if not any(t.status == "completed" for t in run.trials):
            run.status, run.error = "failed", "no trial completed"
        _restore(db, run)
        db.commit()
        return

    if trial.status == "waiting":
        _pin(db, trial.workers)
        trial.status, trial.warm_started_at = "warming", now
        trial.note = f"waiting for exactly {trial.workers} idle worker(s)"
        db.commit()
        return

    if trial.status == "warming":
        if _other_active_jobs(db, None):
            trial.warm_started_at, trial.note = now, "waiting for other jobs to finish (fair measurement)"
        elif healthy == trial.workers and busy == 0:
            job = db.get(Job, trial.job_id) if trial.job_id else None
            if job is None or job.status != "paused":
                trial.status, trial.finished_at = "failed", now
                trial.note = f"its job is {job.status if job else 'gone'}, not held; was it changed by hand?"
                db.commit()
                return
            trial.status, trial.started_at = "running", now
            trial.note = f"running on {trial.workers} worker(s)"
            db.commit()
            job_svc.resume(db, r, job)   # release: tasks become claimable now
            return
        elif now - trial.warm_started_at > WARM_TIMEOUT:
            _cancel_job(db, trial)
            trial.status, trial.finished_at = "failed", now
            trial.note = (f"the pool did not reach {trial.workers} idle worker(s) within {WARM_TIMEOUT.seconds} s "
                          f"(had {healthy} healthy, {busy} busy); the controller may lack memory headroom")
        else:
            trial.note = f"waiting for exactly {trial.workers} idle worker(s): {healthy} healthy, {busy} busy"
        db.commit()
        return

    if trial.status == "running":
        job = db.get(Job, trial.job_id) if trial.job_id else None
        if job is None:
            trial.status, trial.note, trial.finished_at = "failed", "job disappeared", now
        elif job.status == "paused":
            trial.note = "its job was paused by hand; the measurement includes the pause"
        elif job.status == "completed":
            measure(db, trial, job)
            trial.status, trial.finished_at = "completed", job.finished_at
            trial.note = ""
        elif job.status in ("failed", "cancelled"):
            trial.status, trial.finished_at = "failed", now
            trial.note = f"job {job.status}: {job.error or ''}"[:500]
        elif now - trial.started_at > TRIAL_TIMEOUT:
            job_svc.request_cancel(db, job)
            trial.status, trial.finished_at, trial.note = "failed", now, "trial exceeded 30 minutes; job cancelled"
        db.commit()


def measure(db: Session, trial: BenchmarkTrial, job: Job) -> None:
    t0 = trial.started_at                     # when the controller released the held job
    trial.wall_s = round((job.finished_at - t0).total_seconds(), 3)
    first = db.scalar(select(func.min(Task.started_at)).where(Task.job_id == job.id))
    trial.queue_wait_s = round((first - t0).total_seconds(), 3) if first else None
    out = job.output_asset
    trial.frames = (out.video_frames if out else None) or job.total_frames
    trial.output_bytes = out.size_bytes if out else None
    trial.workers_used = db.scalar(select(func.count(func.distinct(Task.worker_id)))
                                   .where(Task.job_id == job.id, Task.status == "completed")) or None
    cpu, mem = db.execute(select(func.avg(MetricSample.cpu_pct), func.max(MetricSample.mem_bytes))
                          .where(MetricSample.scope == "vm", MetricSample.ts >= t0,
                                 MetricSample.ts <= job.finished_at)).one()
    trial.vm_cpu_avg = round(float(cpu), 1) if cpu is not None else None
    trial.vm_mem_peak = int(mem) if mem is not None else None


def _cancel_job(db: Session, trial: BenchmarkTrial) -> None:
    job = db.get(Job, trial.job_id) if trial.job_id else None
    if job is not None and job.status in ("queued", "running", "paused"):
        job_svc.request_cancel(db, job)


def cancel(db: Session, run: BenchmarkRun) -> BenchmarkRun:
    if run.status not in ("queued", "running"):
        return run
    for t in run.trials:
        if t.status not in ("completed", "failed"):
            _cancel_job(db, t)
            t.status, t.note = "cancelled", "run cancelled"
    run.status, run.finished_at = "cancelled", job_svc.now()
    _restore(db, run)
    db.commit()
    return run


# ---- read models and export ------------------------------------------------------------------

def summary(run: BenchmarkRun) -> list[dict]:
    """Median of repeats per (strategy, workers) cell, with speed-up against the baseline cell
    (single × 1 worker if measured, else the first measured cell). Only completed trials count."""
    cells: dict[tuple[str, int], list[BenchmarkTrial]] = {}
    for t in run.trials:
        if t.status == "completed" and t.wall_s:
            cells.setdefault((t.strategy, t.workers), []).append(t)
    if not cells:
        return []
    order = [(c["strategy"], c["workers"]) for c in run.config.get("matrix", [])]
    keys = [k for k in order if k in cells]
    base_key = ("single", 1) if ("single", 1) in cells else keys[0]
    base = statistics.median(t.wall_s for t in cells[base_key])
    out = []
    for k in keys:
        ts = cells[k]
        wall = statistics.median(t.wall_s for t in ts)
        frames = ts[0].frames
        out.append({"strategy": k[0], "workers": k[1], "trials": len(ts), "wall_s_median": round(wall, 2),
                    "wall_s_min": round(min(t.wall_s for t in ts), 2), "wall_s_max": round(max(t.wall_s for t in ts), 2),
                    "fps": round(frames / wall, 1) if frames else None, "speedup": round(base / wall, 2),
                    "baseline": k == base_key, "output_bytes": ts[0].output_bytes,
                    "workers_used": max((t.workers_used or 0) for t in ts) or None})
    return out


CSV_FIELDS = ["seq", "repeat", "strategy", "workers", "status", "wall_s", "queue_wait_s", "frames", "fps",
              "output_bytes", "workers_used", "vm_cpu_avg", "vm_mem_peak", "job_id", "started_at", "finished_at", "note"]


def trial_row(t: BenchmarkTrial) -> dict:
    return {"seq": t.seq, "repeat": t.repeat, "strategy": t.strategy, "workers": t.workers, "status": t.status,
            "wall_s": t.wall_s, "queue_wait_s": t.queue_wait_s, "frames": t.frames,
            "fps": round(t.frames / t.wall_s, 2) if t.frames and t.wall_s else None,
            "output_bytes": t.output_bytes, "workers_used": t.workers_used, "vm_cpu_avg": t.vm_cpu_avg,
            "vm_mem_peak": t.vm_mem_peak, "job_id": str(t.job_id) if t.job_id else None,
            "started_at": t.started_at.isoformat() if t.started_at else None,
            "finished_at": t.finished_at.isoformat() if t.finished_at else None, "note": t.note}


def _csv_safe(v):
    """Neutralise spreadsheet formula injection in text cells (names come from users)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return "" if v is None else v


def to_csv(run: BenchmarkRun) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["# RenderGrid benchmark", _csv_safe(run.name), str(run.id)])
    w.writerow(["# input", _csv_safe(run.input_name), "status", run.status,
                "started", run.started_at.isoformat() if run.started_at else ""])
    w.writerow(["# params", *(f"{k}={v}" for k, v in run.config.get("params", {}).items()),
                f"segment_seconds={run.config.get('segment_seconds')}"])
    w.writerow(["# environment", *(f"{k}={v}" for k, v in sorted(run.environment.items()))])
    w.writerow(CSV_FIELDS)
    for t in run.trials:
        row = trial_row(t)
        w.writerow([_csv_safe(row[f]) for f in CSV_FIELDS])
    return buf.getvalue()


def _bar_svg(rows: list[dict]) -> str:
    if not rows:
        return ""
    width, bar_h, gap, label_w = 640, 22, 10, 170
    top = max(r["wall_s_median"] for r in rows) or 1
    h = len(rows) * (bar_h + gap) + 10
    parts = [f'<svg viewBox="0 0 {width} {h}" width="100%" role="img" aria-label="Median wall time per configuration">']
    for i, r in enumerate(rows):
        y = 5 + i * (bar_h + gap)
        w = (width - label_w - 90) * r["wall_s_median"] / top
        fill = "#53694E" if r["baseline"] else "#A54832"
        label = html.escape(f'{r["strategy"]} × {r["workers"]}')
        parts.append(f'<text x="0" y="{y + 15}" font-size="12" fill="#28231F">{label}</text>'
                     f'<rect x="{label_w}" y="{y}" width="{w:.1f}" height="{bar_h}" fill="{fill}"/>'
                     f'<text x="{label_w + w + 6:.1f}" y="{y + 15}" font-size="12" fill="#28231F">'
                     f'{r["wall_s_median"]:.1f} s · {r["speedup"]:.2f}×</text>')
    parts.append("</svg>")
    return "".join(parts)


def to_html(run: BenchmarkRun) -> str:
    """A self-contained report (no external resources): opens offline, prints cleanly."""
    e = html.escape
    rows = summary(run)
    env = "".join(f"<tr><th>{e(str(k))}</th><td>{e(str(v))}</td></tr>" for k, v in sorted(run.environment.items()))
    params = "".join(f"<tr><th>{e(str(k))}</th><td>{e(str(v))}</td></tr>"
                     for k, v in {**run.config.get("params", {}), "segment_seconds": run.config.get("segment_seconds"),
                                  "repeats": run.config.get("repeats")}.items())
    summ = "".join(
        f"<tr><td>{e(r['strategy'])}</td><td>{r['workers']}</td><td>{r['trials']}</td><td>{r['wall_s_median']:.2f}</td>"
        f"<td>{r['wall_s_min']:.2f}–{r['wall_s_max']:.2f}</td><td>{r['fps'] if r['fps'] is not None else '—'}</td>"
        f"<td>{r['speedup']:.2f}×{' (baseline)' if r['baseline'] else ''}</td>"
        f"<td>{r['workers_used'] or '—'}</td></tr>" for r in rows)
    trials = "".join(
        "<tr>" + "".join(f"<td>{e('' if v is None else str(v))}</td>" for k, v in trial_row(t).items()
                         if k not in ("job_id", "started_at", "finished_at")) + "</tr>" for t in run.trials)
    heads = "".join(f"<th>{e(k)}</th>" for k in CSV_FIELDS if k not in ("job_id", "started_at", "finished_at"))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Benchmark: {e(run.name)}</title>
<style>
body{{font:14px/1.5 -apple-system,system-ui,sans-serif;background:#F5EFE5;color:#28231F;max-width:960px;margin:0 auto;padding:32px 16px}}
h1,h2{{font-family:Georgia,serif;font-weight:400}} h1{{font-size:34px;margin:0}} h2{{font-size:22px;border-bottom:1px solid #D9CDBD;padding-bottom:4px;margin-top:32px}}
table{{border-collapse:collapse;width:100%;font-size:12.5px}} th,td{{text-align:left;border-bottom:1px solid #D9CDBD;padding:4px 8px 4px 0}}
th{{font-weight:500;color:#6b6157}} .meta{{color:#6b6157;font-family:ui-monospace,monospace;font-size:12px}}
.wrap{{overflow-x:auto}}
</style></head><body>
<div class="meta">RenderGrid AI · Benchmark Lab · {e(str(run.id))}</div>
<h1>{e(run.name)}</h1>
<p class="meta">Input: {e(run.input_name)} · status {e(run.status)} · started {e(run.started_at.isoformat() if run.started_at else '—')}
 · finished {e(run.finished_at.isoformat() if run.finished_at else '—')}</p>
<p>Every value below was measured on this machine; nothing is estimated. Wall time runs from job creation to the
verified output. Speed-up is relative to the baseline configuration.</p>
<h2>Results (median of repeats)</h2>{_bar_svg(rows)}
<div class="wrap"><table><tr><th>Strategy</th><th>Workers</th><th>Trials</th><th>Median wall s</th><th>Range s</th><th>Frames/s</th>
<th>Speed-up</th><th>Workers used</th></tr>{summ or '<tr><td colspan="8">No completed trials.</td></tr>'}</table></div>
<h2>Every trial</h2><div class="wrap"><table><tr>{heads}</tr>{trials}</table></div>
<h2>Parameters</h2><table>{params}</table>
<h2>Environment</h2><table>{env}</table>
</body></html>"""
