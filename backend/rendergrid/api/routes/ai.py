"""Local AI endpoints. Everything degrades gracefully when Ollama is unreachable:
these endpoints return 503 with a clear message; the rest of RenderGrid is unaffected."""

import json
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.ai import client, copilot, diagnose as diag, models as ai_models, workflow_gen
from rendergrid.ai.context import infrastructure, unverified_numbers
from rendergrid.db import SessionLocal, get_db
from rendergrid.security.deps import Caller, ensure_owner, limited, require
from rendergrid.models import AIAction, AIInteraction, Job, MediaAsset
from rendergrid.services.jobs import now

router = APIRouter(prefix="/ai", tags=["ai"])

STATUS_CODE = {"unavailable": 503, "busy": 429, "invalid": 502, "error": 502}


def _raise(exc: client.AIError):
    raise HTTPException(STATUS_CODE.get(exc.status, 502), str(exc)) from exc


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=copilot.MAX_QUESTION)
    history: list[dict] = Field(default_factory=list, max_length=20)


class DraftIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=workflow_gen.MAX_PROMPT)
    input_asset_id: uuid.UUID


class UnloadIn(BaseModel):
    model: str = Field(max_length=64)


def latency_stats(db: Session, hours: int = 24) -> dict:
    since = now() - timedelta(hours=hours)
    rows = db.execute(select(AIInteraction.kind, func.count(), func.percentile_cont(0.5).within_group(AIInteraction.latency_ms),
                             func.max(AIInteraction.latency_ms))
                      .where(AIInteraction.ts >= since, AIInteraction.status == "ok").group_by(AIInteraction.kind)).all()
    failures = dict(db.execute(select(AIInteraction.status, func.count())
                               .where(AIInteraction.ts >= since, AIInteraction.status != "ok")
                               .group_by(AIInteraction.status)).all())
    last = db.scalar(select(AIInteraction).where(AIInteraction.status == "ok").order_by(AIInteraction.ts.desc()).limit(1))
    return {"window_hours": hours,
            "by_kind": {k: {"calls": n, "median_ms": round(med, 0) if med else None, "max_ms": round(mx, 0) if mx else None}
                        for k, n, med, mx in rows},
            "not_ok": failures,
            "last": None if last is None else {"kind": last.kind, "latency_ms": last.latency_ms, "ts": last.ts}}


@router.get("/status")
def status(db: Session = Depends(get_db)):
    cat = ai_models.catalogue()
    active = next((m for m in cat["models"] if m["active"]), None)
    return {"reachable": cat["reachable"], "model": cat["active_model"], "model_installed": active is not None,
            "model_loaded": bool(active and active["loaded"]), "num_ctx": cat["num_ctx"],
            "keep_alive": cat["keep_alive"], "max_concurrent": 1, "latency": latency_stats(db)}


@router.get("/models")
def models():
    return ai_models.catalogue()


@router.post("/models/unload")
def unload(body: UnloadIn, _: Caller = Depends(require("admin"))):
    names = {m["name"] for m in ai_models.catalogue()["models"]}
    if body.model not in names:
        raise HTTPException(404, "Model is not installed in Ollama")
    try:
        client.unload(body.model)
    except client.AIError as exc:
        _raise(exc)
    return {"unloaded": body.model}


@router.get("/context")
def context(db: Session = Depends(get_db)):
    """Exactly what the Copilot is given — for transparency in the UI."""
    return infrastructure(db)


@router.post("/chat")
def chat(body: ChatIn, caller: Caller = Depends(require("operator")), _l: Caller = Depends(limited("ai", "ai_rate_per_minute", 60))):
    """Streams NDJSON: {"type":"token"} … {"type":"actions"}? {"type":"done"} or {"type":"error"}."""

    def events():
        with SessionLocal() as db:
            try:
                messages, ctx = copilot.build_messages(db, body.question, body.history)
            except Exception as exc:  # context must never break the stream silently
                yield json.dumps({"type": "error", "message": f"Could not build context: {exc.__class__.__name__}"}) + "\n"
                return
            interaction, answer = None, []
            try:
                for ev in client.chat_stream("chat", messages, data={"question": body.question[:500]}):
                    if "token" in ev:
                        answer.append(ev["token"])
                        yield json.dumps({"type": "token", "text": ev["token"]}) + "\n"
                    else:
                        interaction = ev["done"]
            except client.AIError as exc:
                yield json.dumps({"type": "error", "status": exc.status, "message": str(exc)}) + "\n"
                return
            try:
                acts = copilot.propose_actions(db, body.question, interaction.id if interaction else None)
            except client.AIError as exc:
                acts = {"actions": [], "rejected": [], "error": str(exc)}
            if acts.get("actions") or acts.get("rejected") or acts.get("error"):
                yield json.dumps({"type": "actions", **acts}) + "\n"
            unverified = unverified_numbers("".join(answer), ctx)
            if interaction is not None and unverified:
                row = db.get(AIInteraction, interaction.id)
                row.data = {**(row.data or {}), "unverified_numbers": unverified}
                db.commit()
            yield json.dumps({"type": "done", "unverified_numbers": unverified,
                              "claims_action": copilot.claims_action("".join(answer)),
                              "interaction_id": str(interaction.id) if interaction else None,
                              "latency_ms": interaction.latency_ms if interaction else None,
                              "load_ms": interaction.load_ms if interaction else None,
                              "eval_count": interaction.eval_count if interaction else None,
                              "context_bytes": len(json.dumps(ctx, default=str))}) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/actions")
def list_actions(limit: int = 20, db: Session = Depends(get_db)):
    rows = db.scalars(select(AIAction).order_by(AIAction.created_at.desc()).limit(min(max(limit, 1), 100))).all()
    return [{"id": str(a.id), "type": a.type, "summary": a.summary, "reason": a.reason, "status": a.status,
             "created_at": a.created_at, "decided_at": a.decided_at, "result": a.result} for a in rows]


def _decide(action_id: uuid.UUID, approve: bool, caller: Caller, db: Session):
    """Approving executes the change as the approving user, so they need the permission the
    change itself would need: admin for worker policy; owner (or admin) for a job."""
    act = db.get(AIAction, action_id)
    if act is None:
        raise HTTPException(404, "Proposal not found")
    if act.type == "set_worker_policy" and not caller.has("admin"):
        raise HTTPException(403, "Changing the worker policy needs the admin role")
    if act.type != "set_worker_policy":
        job = db.get(Job, uuid.UUID(act.payload["job_id"]))
        ensure_owner(caller, job.owner_id if job else None, "job")
    try:
        a = copilot.decide(db, queue.get_redis(), action_id, approve)
    except copilot.ActionError as exc:
        raise HTTPException(409, str(exc)) from exc
    a.decided_by = caller.user_id
    db.commit()
    return {"id": str(a.id), "status": a.status, "result": a.result, "summary": a.summary}


@router.post("/actions/{action_id}/approve")
def approve(action_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    return _decide(action_id, True, caller, db)


@router.post("/actions/{action_id}/reject")
def reject(action_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    return _decide(action_id, False, caller, db)


@router.post("/diagnose/jobs/{job_id}")
def diagnose_job(job_id: uuid.UUID, caller: Caller = Depends(require("operator")), _l: Caller = Depends(limited("ai", "ai_rate_per_minute", 60)),
                 db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job.status not in ("failed", "cancelled") and not any(t.status == "dead" or t.attempts > 1 for t in job.tasks):
        raise HTTPException(409, "Diagnosis is for failed, cancelled or retried jobs")
    try:
        return diag.diagnose(db, job)
    except client.AIError as exc:
        _raise(exc)


@router.post("/workflows/draft")
def draft_workflow(body: DraftIn, caller: Caller = Depends(require("operator")), _l: Caller = Depends(limited("ai", "ai_rate_per_minute", 60)),
                   db: Session = Depends(get_db)):
    asset = db.get(MediaAsset, body.input_asset_id)
    if asset is None:
        raise HTTPException(404, "Input file not found")
    try:
        return workflow_gen.draft(db, body.prompt, asset)
    except client.AIError as exc:
        _raise(exc)


@router.get("/interactions")
def interactions(limit: int = 30, db: Session = Depends(get_db)):
    rows = db.scalars(select(AIInteraction).order_by(AIInteraction.ts.desc()).limit(min(max(limit, 1), 200))).all()
    return [{"id": str(r.id), "ts": r.ts, "kind": r.kind, "model": r.model, "status": r.status,
             "latency_ms": r.latency_ms, "load_ms": r.load_ms, "eval_count": r.eval_count,
             "prompt_chars": r.prompt_chars, "response_chars": r.response_chars, "error": r.error} for r in rows]
