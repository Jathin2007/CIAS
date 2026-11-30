"""Workflows: validated DAGs of media operations, executed as chained jobs.

A workflow may come from the language model (Phase 4) or be written by hand (the
visual builder arrives in Phase 5). Either way it goes through the same strict
path: shape validation → graph validation (references, cycles) → type and
duration flow → parameter allowlists → cross-check against the user's request →
estimate → explicit user approval → execution.

Each step has exactly one input ("source" or another step), so a workflow is a
tree rooted at the uploaded file. Steps become ordinary jobs; when a step's job
completes, steps that consume its output start.
"""

import re
import uuid
from dataclasses import dataclass, field
from typing import Literal

import redis
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.models import MODE_PARALLELISM, Job, MediaAsset, WorkflowRun, WorkflowStep
from rendergrid.schemas import OUTPUT_KIND, PARAMS_BY_TYPE, JobCreate
from rendergrid.services import jobs as job_svc
from rendergrid.services.scheduling import segment_throughput_fps

SUPPORTED_OPS = ("compress", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles", "convert", "watermark",
                 "hls", "short", "scenes", "highlights")
MAX_STEPS = 6

# Things people ask for that RenderGrid cannot do (yet) — reported, never faked.
UNSUPPORTED_HINTS = [
    (r"\blogo\b|image overlay|picture.in.picture", "Image/logo overlays are not supported (text watermarks are)"),
    (r"merge|concat|join|combine", "Merging several videos is planned but not implemented yet"),
    (r"translat", "Translation is not a workflow step: transcribe first, then translate the transcript in the AI Workspace"),
    (r"upscal|enhanc|denois|stabili", "Upscaling/enhancement is not supported"),
]


class StepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    op: Literal["compress", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles", "convert", "watermark",
                "hls", "short", "scenes", "highlights", "unsupported"]
    input: str = Field("source", max_length=16)
    params: dict = Field(default_factory=dict)
    note: str = Field("", max_length=200)
    requested: str = Field("", max_length=120, description="For op=unsupported: what the user asked for")


class WorkflowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field("Workflow", min_length=1, max_length=80)
    mode: Literal["economy", "balanced", "turbo"] = "balanced"
    steps: list[StepIn] = Field(min_length=1, max_length=MAX_STEPS)


@dataclass
class Issue:
    step: str | None
    message: str

    def as_dict(self) -> dict:
        return {"step": self.step, "message": self.message}


@dataclass
class Media:
    kind: Literal["video", "audio", "image", "text", "stream", "report"]
    duration: float | None
    height: int | None
    has_audio: bool


@dataclass
class Validation:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    media: dict[str, dict] = field(default_factory=dict)   # step id → output description

    @property
    def valid(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        return {"valid": self.valid, "errors": [e.as_dict() for e in self.errors],
                "warnings": [w.as_dict() for w in self.warnings], "order": self.order, "outputs": self.media}


def _unsupported_reason(text: str) -> str:
    for pattern, reason in UNSUPPORTED_HINTS:
        if re.search(pattern, text, re.I):
            return reason
    return "This operation is not available in RenderGrid"


def validate(wf: WorkflowIn, asset: MediaAsset) -> Validation:
    v = Validation()
    steps = {s.id: s for s in wf.steps}
    if len(steps) != len(wf.steps):
        v.errors.append(Issue(None, "Step ids must be unique"))
        return v

    # References and cycles (single input per step → follow the chain).
    for s in wf.steps:
        if s.input == s.id:
            v.errors.append(Issue(s.id, "A step cannot use its own output as input"))
        elif s.input != "source" and s.input not in steps:
            v.errors.append(Issue(s.id, f"Input '{s.input}' is not a step in this workflow"))
    if v.errors:
        return v
    for s in wf.steps:
        seen, cur = {s.id}, s.input
        while cur != "source":
            if cur in seen:
                v.errors.append(Issue(s.id, f"Circular dependency: {' → '.join([*seen, cur])}"))
                return v
            seen.add(cur)
            cur = steps[cur].input

    # Topological order (parents before children, otherwise in declared order).
    placed: set[str] = set()
    while len(v.order) < len(wf.steps):
        for s in wf.steps:
            if s.id not in placed and (s.input == "source" or s.input in placed):
                v.order.append(s.id)
                placed.add(s.id)

    # Operations, parameters, and media flow.
    source = Media("video" if asset.video_codec and not (asset.content_type or "").startswith(("audio/", "image/"))
                   else "image" if (asset.content_type or "").startswith("image/") else "audio",
                   asset.duration_s, asset.height, bool(asset.audio_codec))
    out: dict[str, Media] = {}
    for sid in v.order:
        s = steps[sid]
        src = source if s.input == "source" else out.get(s.input)
        if s.op == "unsupported":
            v.errors.append(Issue(sid, f"{s.requested or 'Requested operation'}: "
                                       f"{_unsupported_reason(s.requested + ' ' + s.note)}"))
            continue
        if src is None:
            v.errors.append(Issue(sid, f"Input '{s.input}' produces no usable output"))
            continue
        try:
            params = PARAMS_BY_TYPE[s.op].model_validate(s.params)
        except ValidationError as exc:
            msgs = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'params'}: {e['msg']}" for e in exc.errors())
            v.errors.append(Issue(sid, f"Invalid {s.op} parameters — {msgs}"))
            continue
        if src.kind != "video":
            v.errors.append(Issue(sid, f"{s.op} needs a video input, but '{s.input}' produces {src.kind}"))
            continue
        d = src.duration
        if s.op == "compress":
            h = min(src.height, params.max_height) if (src.height and params.max_height) else src.height
            if params.max_height and src.height and params.max_height >= src.height:
                v.warnings.append(Issue(sid, f"max_height {params.max_height} does not reduce a {src.height}p input"))
            out[sid] = Media("video", d, h, src.has_audio)
        elif s.op == "trim":
            if d is not None and params.start_s >= d:
                v.errors.append(Issue(sid, f"Trim start {params.start_s:g}s is beyond the input's {d:.1f}s"))
                continue
            end = min(params.end_s, d) if d is not None else params.end_s
            if d is not None and params.end_s > d:
                v.warnings.append(Issue(sid, f"Trim end {params.end_s:g}s is past the input's end; clamped to {d:.1f}s"))
            out[sid] = Media("video", end - params.start_s, src.height, src.has_audio)
        elif s.op == "extract_audio":
            if not src.has_audio:
                v.errors.append(Issue(sid, f"'{s.input}' has no audio track to extract"))
                continue
            out[sid] = Media("audio", d, None, True)
        elif s.op == "thumbnail":
            if d is not None and params.at_s >= d:
                v.errors.append(Issue(sid, f"Thumbnail time {params.at_s:g}s is beyond the input's {d:.1f}s"))
                continue
            out[sid] = Media("image", None, None, False)
        elif s.op in ("transcribe", "subtitles"):
            if not src.has_audio:
                v.errors.append(Issue(sid, f"'{s.input}' has no audio track, so there is no speech to {s.op.replace('subtitles', 'subtitle')}"))
                continue
            out[sid] = Media("text", d, None, False) if s.op == "transcribe" else Media("video", d, src.height, True)
        elif s.op == "convert":
            h = min(src.height, params.max_height) if (src.height and params.max_height) else src.height
            gif = params.format == "gif"
            if gif and d and d > 15:
                v.warnings.append(Issue(sid, "A GIF keeps only the first 15 seconds"))
            out[sid] = Media("image" if gif else "video", min(d, 15.0) if (gif and d) else d, min(h or 480, 480) if gif else h,
                             False if gif else src.has_audio)
        elif s.op == "watermark":
            out[sid] = Media("video", d, src.height, src.has_audio)
        elif s.op == "hls":
            out[sid] = Media("stream", d, max(params.renditions), src.has_audio)
        elif s.op == "short":
            if d is not None and d < params.clip_seconds * 2:
                v.errors.append(Issue(sid, f"'{s.input}' ({d:.1f}s) is too short for {params.clip_seconds}s highlights"))
                continue
            out[sid] = Media("video", min(d or params.max_seconds, params.max_seconds), 1280 if params.vertical else src.height,
                             src.has_audio)
        elif s.op in ("scenes", "highlights"):
            out[sid] = Media("report", d, None, False)
        s.params = params.model_dump()  # normalised, defaults filled in
    v.media = {k: {"kind": m.kind, "duration_s": round(m.duration, 2) if m.duration else None,
                   "height": m.height, "has_audio": m.has_audio} for k, m in out.items()}
    return v


def cross_check(wf: WorkflowIn, prompt: str) -> list[Issue]:
    """Deterministic comparison of the plan with the words of the request.
    Catches a small model mapping a request to the wrong operation."""
    p = prompt.lower()
    ops = [s.op for s in wf.steps]
    w: list[Issue] = []
    for m in re.finditer(r"\b(240|360|480|720|1080)\s*p\b", p):
        h = int(m.group(1))
        if not any(s.op == "compress" and s.params.get("max_height") == h for s in wf.steps):
            w.append(Issue(None, f"You asked for {h}p, but no compress step sets max_height {h}"))
    wants = {
        "thumbnail": r"thumbnail|poster|preview image|still|screenshot|cover image",
        "extract_audio": r"(extract|separate|save|get|export).{0,20}(audio|sound|music|mp3)|\bmp3\b|audio (file|track) only",
        "trim": r"\btrim|\bcut\b|first \d+|last \d+|from \d+\s*s|clip",
        "compress": r"compress|smaller|reduce (the )?size|shrink|\d{3,4}\s*p\b|resolution|resize|downscale",
        "subtitles": r"subtit|caption|burn.{0,12}(text|words)|hardsub",
        "transcribe": r"transcri|speech to text|what (is|was) said|\bsrt\b|\bvtt\b",
    }
    for op, pattern in wants.items():
        asked = re.search(pattern, p) is not None
        covered = ((op == "transcribe" and "subtitles" in ops) or
                   (op == "subtitles" and "transcribe" in ops and re.search(r"file|\bsrt\b|\bvtt\b|download", p)))
        if asked and op not in ops and not covered:
            w.append(Issue(None, f"The request seems to ask for {op.replace('_', ' ')}, but the plan has no {op} step"))
        if not asked and op in ops and op != "compress":
            w.append(Issue(None, f"The plan includes {op.replace('_', ' ')}, which the request does not mention"))
    for pattern, reason in UNSUPPORTED_HINTS:
        if re.search(pattern, p) and "unsupported" not in ops:
            w.append(Issue(None, f"{reason}; the plan silently leaves this out"))
    if re.search(r"minimum|minimal|least|low(est)? (compute|resource)|cheap|economy", p) and wf.mode != "economy":
        w.append(Issue(None, "You asked for minimum resources, but the plan's mode is not economy"))
    return w


def estimate(db: Session, wf: WorkflowIn, v: Validation, asset: MediaAsset) -> dict:
    """Rough duration from throughput measured on this machine; none without history."""
    fps_meas = segment_throughput_fps(db)
    src_fps = asset.fps or 30.0
    par = MODE_PARALLELISM[wf.mode]
    steps, total = [], 0.0
    for sid in v.order:
        s = next(x for x in wf.steps if x.id == sid)
        m = v.media.get(sid)
        if m is None:
            continue
        src = next((x for x in wf.steps if x.id == s.input), None)
        dur = (v.media[src.id]["duration_s"] if src else asset.duration_s) or 0
        if s.op == "thumbnail":
            secs = 1.0
        elif s.op in ("scenes", "highlights"):
            secs = max(2.0, dur / 15)
        elif s.op in ("transcribe", "subtitles"):  # Whisper base, CPU int8: measured ≈ real-time factor in report
            secs = max(2.0, dur * 0.25) + (dur * src_fps / fps_meas if (s.op == "subtitles" and fps_meas) else 0)
        elif s.op == "extract_audio":
            secs = max(1.0, dur / 40)
        elif fps_meas:
            if s.op == "trim":  # cost follows the frames encoded, i.e. the trimmed length
                dur = m["duration_s"] or dur
            workers = par if (s.op == "compress" and wf.mode != "economy") else 1
            secs = dur * src_fps / fps_meas / workers + (2.0 if s.op == "compress" and workers > 1 else 0)
        else:
            secs = None
        steps.append({"step": sid, "op": s.op, "seconds": round(secs, 1) if secs is not None else None})
        total += secs or 0
    known = all(x["seconds"] is not None for x in steps)
    return {
        "mode": wf.mode, "max_parallel": par, "steps": steps,
        "total_seconds": round(total, 1) if known else None,
        "basis": (f"{fps_meas:.1f} frames/s per worker, measured from completed segments" if fps_meas
                  else "no throughput history yet; durations unknown"),
        "note": "Sum of step estimates; independent branches may overlap. An estimate, not a guarantee.",
    }


def plan(db: Session, wf: WorkflowIn, asset: MediaAsset, prompt: str | None = None) -> dict:
    v = validate(wf, asset)
    if prompt:
        v.warnings += cross_check(wf, prompt)
    return {"workflow": wf.model_dump(), "validation": v.as_dict(),
            "estimate": estimate(db, wf, v, asset) if v.valid else None}


# ---- execution --------------------------------------------------------------------

class WorkflowRejected(Exception):
    def __init__(self, validation: dict):
        super().__init__("workflow is not valid")
        self.validation = validation


def start(db: Session, r: redis.Redis, wf: WorkflowIn, asset: MediaAsset, origin: str,
          prompt: str | None = None, owner_id: uuid.UUID | None = None) -> WorkflowRun:
    v = validate(wf, asset)
    if not v.valid:
        raise WorkflowRejected(v.as_dict())
    run = WorkflowRun(name=wf.name, origin=origin, prompt=prompt, dag=wf.model_dump(),
                      estimate=estimate(db, wf, v, asset), input_asset_id=asset.id, status="running", owner_id=owner_id)
    db.add(run)
    db.flush()
    for sid in v.order:
        s = next(x for x in wf.steps if x.id == sid)
        db.add(WorkflowStep(run_id=run.id, step_id=s.id, op=s.op, input_ref=s.input, params=s.params))
    db.commit()
    advance(db, r, run.id)
    db.refresh(run)
    return run


def _job_payload(step: WorkflowStep, run: WorkflowRun, input_asset: MediaAsset) -> JobCreate:
    mode = run.dag.get("mode", "balanced")
    body = {"type": step.op, "input_asset_id": input_asset.id, "params": step.params, "mode": mode}
    if step.op == "compress" and mode != "economy" and (input_asset.duration_s or 0) >= 12:
        body.update(strategy="segmented", segment_seconds=6)
    return JobCreate.model_validate(body)


def advance(db: Session, r: redis.Redis, run_id: uuid.UUID) -> None:
    """Start steps whose input is ready; finish or fail the run. Idempotent; serialised
    per run with a Redis lock so concurrent callers never start a step twice."""
    lock = r.lock(f"rg:lock:wf:{run_id}", timeout=60, blocking_timeout=10)
    if not lock.acquire():
        return
    try:
        run = db.get(WorkflowRun, run_id)
        db.refresh(run)
        if run is None or run.status != "running":
            return
        steps = {s.step_id: s for s in run.steps}
        failed = None
        for s in steps.values():
            if s.status == "running" and s.job_id:
                job = db.get(Job, s.job_id)
                db.refresh(job)
                if job.status == "completed":
                    s.status = "completed"
                elif job.status in ("failed", "cancelled"):
                    s.status = "failed"
                    failed = f"Step {s.step_id} ({s.op}) {job.status}: {job.error or ''}".strip(": ")
        db.commit()
        if failed:
            for s in steps.values():
                if s.status == "running" and s.job_id:
                    job_svc.request_cancel(db, db.get(Job, s.job_id))
                    s.status = "cancelled"
                elif s.status == "waiting":
                    s.status = "cancelled"
            run.status, run.error, run.finished_at = "failed", failed[:2000], job_svc.now()
            db.commit()
            return
        for s in steps.values():
            if s.status != "waiting":
                continue
            if s.input_ref == "source":
                input_asset = db.get(MediaAsset, run.input_asset_id)
            else:
                parent = steps[s.input_ref]
                if parent.status != "completed":
                    continue
                input_asset = db.get(Job, parent.job_id).output_asset
            try:
                job = job_svc.create_job(db, r, _job_payload(s, run, input_asset), input_asset,
                                         storage.resolve(input_asset.stored_path), owner_id=run.owner_id)
            except job_svc.JobRejected as exc:
                s.status = "failed"
                run.status, run.error, run.finished_at = "failed", f"Step {s.step_id}: {exc}", job_svc.now()
                db.commit()
                return
            job.workflow_run_id = run.id
            s.job_id, s.status = job.id, "running"
            db.commit()
        if all(s.status == "completed" for s in steps.values()):
            run.status, run.finished_at = "completed", job_svc.now()
            db.commit()
    finally:
        try:
            lock.release()
        except redis.exceptions.LockError:
            pass


def advance_all(db: Session, r: redis.Redis) -> int:
    ids = list(db.scalars(select(WorkflowRun.id).where(WorkflowRun.status == "running")))
    for rid in ids:
        advance(db, r, rid)
    return len(ids)


def cancel(db: Session, run: WorkflowRun) -> WorkflowRun:
    if run.status != "running":
        return run
    for s in run.steps:
        if s.status == "running" and s.job_id:
            job_svc.request_cancel(db, db.get(Job, s.job_id))
        if s.status in ("running", "waiting"):
            s.status = "cancelled"
    run.status, run.finished_at, run.error = "cancelled", job_svc.now(), "Cancelled by user"
    db.commit()
    return run
