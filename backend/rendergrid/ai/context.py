"""Facts given to the language model.

Everything comes from Postgres, Redis or the controller's published state. The
snapshot is compact (the model has a 4096-token context) and marks what is
unknown instead of omitting it silently.

Untrusted text — file names, error messages, FFmpeg logs, event messages — is
sanitised (control characters removed, length-bounded) and later wrapped in a
<data> block that the system prompt declares to be data, never instructions.
"""

import json
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid import queue, storage
from rendergrid.models import ClusterEvent, ClusterPolicy, Job, MediaAsset, Task
from rendergrid.services import scheduling
from rendergrid.services.jobs import job_stats
from rendergrid.services.scheduling import get_policy

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text: str | None, limit: int = 200) -> str:
    """Remove control characters, neutralise our own delimiters, and bound length."""
    t = _CTRL.sub(" ", text or "")
    t = t.replace("<data", "‹data").replace("</data", "‹/data")
    t = re.sub(r"[ \t]+", " ", t).strip()
    return t if len(t) <= limit else t[: limit - 1] + "…"


def data_block(source: str, payload) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload, separators=(",", ":"), default=str)
    return f'<data source="{source}">\n{body}\n</data>'


def infrastructure(db: Session) -> dict:
    """A bounded, factual snapshot (≈1–2 KB) for the Copilot."""
    r = queue.get_redis()
    state = queue.cluster_state(r)
    policy = get_policy(db)
    counts = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    task_counts = dict(db.execute(select(Task.status, func.count()).group_by(Task.status)).all())

    active = db.scalars(select(Job).where(Job.status.in_(("queued", "running", "paused")))
                        .order_by(Job.priority.desc(), Job.created_at).limit(5)).all()
    stats = job_stats(db, [j.id for j in active])
    failed = db.scalars(select(Job).where(Job.status == "failed").order_by(Job.finished_at.desc()).limit(3)).all()
    events = db.scalars(select(ClusterEvent).order_by(ClusterEvent.id.desc()).limit(8)).all()
    fps = scheduling.segment_throughput_fps(db)
    usage = storage.disk_usage()

    ctx = {
        "cluster": (
            {"controller": "offline (no state published)"} if state is None else {
                "workers_active": state["active"], "workers_desired": state["desired"],
                "demand": state["demand"], "runnable_tasks": state["runnable_tasks"],
                "running_tasks": state["running_tasks"], "holding": [clean(h, 120) for h in state["holding"]],
                "workers": [{"name": w["name"], "health": w["health"],
                             "doing": w["current_kind"] or w["activity"],
                             "cpu_pct": w["cpu_pct"], "mem_mb": round(w["mem_bytes"] / 1e6) if w["mem_bytes"] else None}
                            for w in state["workers"]],
                "docker_vm": {"cpu_pct": state["vm"]["cpu_pct"],
                              "mem_used_gb": round((state["vm"]["mem_total"] - state["vm"]["mem_available"]) / 1024**3, 2)
                              if state["vm"]["mem_total"] else None,
                              "mem_total_gb": round(state["vm"]["mem_total"] / 1024**3, 2) if state["vm"]["mem_total"] else None},
                "macos_host_metrics": "not available (not observable from Docker)",
            }),
        "policy": {"autoscale": policy.autoscale, "min_workers": policy.min_workers,
                   "max_workers": policy.max_workers, "hard_max": 3} if policy else None,
        "jobs": {"by_status": counts, "tasks_by_status": task_counts},
        "active_jobs": [{
            "id": str(j.id)[:8], "type": j.type, "strategy": j.strategy, "mode": j.mode,
            "priority": ["low", "normal", "high"][j.priority], "status": j.status,
            "progress_pct": round(stats.get(j.id, {}).get("progress", 0) * 100),
            "deadline": j.deadline_at.isoformat(timespec="seconds") if j.deadline_at else None,
        } for j in active],
        "recent_failures": [{"id": str(j.id)[:8], "type": j.type, "error": clean(j.error, 160)} for j in failed],
        "recent_cluster_events": [{"t": e.ts.strftime("%H:%M:%S"), "kind": e.kind, "msg": clean(e.message, 110)}
                                  for e in reversed(events)],
        "throughput_fps_per_worker": round(fps, 1) if fps else "unknown (no completed segments)",
        "storage": {"docker_volume_free_gb": round(usage["free_bytes"] / 1024**3, 1),
                    "media_file_count": db.scalar(select(func.count()).select_from(MediaAsset))},
        "reference_mode_definitions": {"note": "definitions only; each job has its own mode (see active_jobs)",
                                       "economy": "1 task at a time", "balanced": "up to 2", "turbo": "up to 3"},
    }
    return ctx


def job_facts(db: Session, job: Job, log_tail: str) -> dict:
    tasks = sorted(job.tasks, key=lambda t: (t.kind, t.seq))
    src = job.input_asset
    return {
        "job": {"id": str(job.id)[:8], "type": job.type, "strategy": job.strategy, "mode": job.mode,
                "status": job.status, "params": job.params, "error": clean(job.error, 600)},
        "input": None if src is None else {
            "name": clean(src.original_filename, 80), "duration_s": src.duration_s, "size_bytes": src.size_bytes,
            "video": f"{src.video_codec} {src.width}x{src.height} @ {src.fps}fps" if src.video_codec else None,
            "audio": src.audio_codec, "container": src.format_name},
        "tasks": [{"kind": t.kind, "seq": t.seq, "status": t.status, "attempts": t.attempts,
                   "error": clean(t.error, 200)} for t in tasks[:12]],
        "events": [{"kind": e.kind, "msg": clean(e.message, 160)} for e in job.events[-10:]],
        "ffmpeg_log_tail": clean(log_tail, 2500),
    }


_NUM = re.compile(r"(?<![\w.:/-])(\d+(?:[.,]\d+)?)\s*(%|percent|gb|gib|mb|mib|kb|s|ms|fps|frames|workers?|tasks?|jobs?)?(?![\w:])", re.I)


def _numbers_in(obj) -> list[float]:
    out: list[float] = []
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, str):
        out += [float(m.replace(",", ".")) for m in re.findall(r"\d+(?:[.,]\d+)?", obj)]
    elif isinstance(obj, dict):
        for v in obj.values():
            out += _numbers_in(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _numbers_in(v)
    return out


def unverified_numbers(answer: str, facts: dict) -> list[str]:
    """Figures in a model answer that do not appear (within 5%) anywhere in the facts it was
    given. A deterministic guard against invented metrics; shown to the user as a warning."""
    known = _numbers_in(facts)
    flagged: list[str] = []
    for m in _NUM.finditer(answer):
        x = float(m.group(1).replace(",", "."))
        if x <= 3 and not m.group(2):  # small counts ("1 worker", "2 steps") are too ambiguous to judge
            continue
        ok = any(abs(x - k) <= max(0.05 * abs(k), 0.051) for k in known)
        if not ok:
            text = m.group(0).strip()
            if text not in flagged:
                flagged.append(text)
    return flagged[:8]
