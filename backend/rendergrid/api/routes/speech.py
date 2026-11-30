"""Speech (Phase 6): model status, transcripts and their files, transcript Q&A and summaries.
Transcription itself runs as ordinary jobs (POST /jobs with type transcribe or subtitles)."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.ai import client
from rendergrid.config import get_settings
from rendergrid.db import get_db
from rendergrid.models import MediaAsset, Transcript
from rendergrid.security.deps import Caller, limited, require
from rendergrid.speech import qa, search as search_svc, translate as tr_svc
from rendergrid.speech.catalog import MODELS, installed

router = APIRouter(tags=["speech"])

STATUS_CODE = {"unavailable": 503, "busy": 429, "invalid": 502, "error": 502}


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=400)


def _get(db: Session, tid: uuid.UUID) -> Transcript:
    t = db.get(Transcript, tid)
    if t is None:
        raise HTTPException(404, "Transcript not found")
    return t


def _view(t: Transcript, segments: bool) -> dict:
    out = {"id": str(t.id), "job_id": str(t.job_id) if t.job_id else None, "asset_id": str(t.asset_id),
           "language": t.language, "language_probability": t.language_probability,
           "requested_language": t.requested_language, "duration_s": t.duration_s, "model": t.model,
           "word_count": t.word_count, "segment_count": len(t.segments), "processing_s": t.processing_s,
           "realtime_factor": round(t.processing_s / t.duration_s, 3) if t.duration_s else None,
           "quality": t.quality, "created_at": t.created_at, "preview": t.text[:200]}
    if segments:
        out["segments"] = t.segments
    return out


@router.get("/speech/status")
def status():
    s = get_settings()
    spec = MODELS.get(s.whisper_model)
    m = installed(s.models_dir, s.whisper_model)
    return {"model": s.whisper_model, "installed": m is not None, "languages": spec.languages if spec else None,
            "revision": spec.revision if spec else None, "size_bytes": sum(f["size"] for f in m["files"].values()) if m else None,
            "fetched_at": m.get("fetched_at") if m else None, "beam_size": s.whisper_beam_size,
            "max_minutes": s.max_transcribe_seconds // 60,
            "install_hint": None if m else "Run ./scripts/fetch-model.sh once (needs internet); then it works offline."}


@router.get("/transcripts")
def list_transcripts(asset_id: uuid.UUID | None = None, job_id: uuid.UUID | None = None, limit: int = 50,
                     db: Session = Depends(get_db)):
    q = select(Transcript).order_by(Transcript.created_at.desc()).limit(min(max(limit, 1), 200))
    if asset_id:
        q = q.where(Transcript.asset_id == asset_id)
    if job_id:
        q = q.where(Transcript.job_id == job_id)
    rows = db.scalars(q).all()
    names = {a.id: a.original_filename for a in db.scalars(select(MediaAsset).where(
        MediaAsset.id.in_({t.asset_id for t in rows})))} if rows else {}
    return [{**_view(t, False), "source": names.get(t.asset_id) or f"output {str(t.asset_id)[:8]}"} for t in rows]


@router.get("/transcripts/{tid}")
def get_transcript(tid: uuid.UUID, db: Session = Depends(get_db)):
    return _view(_get(db, tid), True)


@router.get("/transcripts/{tid}/download")
def download(tid: uuid.UUID, format: Literal["srt", "vtt", "txt", "json"] = "srt", db: Session = Depends(get_db)):
    t = _get(db, tid)
    if format == "txt":
        body = "\n".join(s["text"] for s in t.segments) + "\n"
    else:
        path = storage.resolve(f"{t.files_rel}/transcript.{format}")
        if not path.is_file():
            raise HTTPException(410, "The transcript file is no longer on the volume")
        body = path.read_text()
    ctype = {"srt": "application/x-subrip", "vtt": "text/vtt", "txt": "text/plain", "json": "application/json"}[format]
    return Response(body, media_type=f"{ctype}; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="transcript-{str(t.id)[:8]}.{format}"',
        "X-Content-Type-Options": "nosniff"})


def _ai(fn, *args):
    try:
        return fn(*args)
    except client.AIError as exc:
        raise HTTPException(STATUS_CODE.get(exc.status, 502), str(exc)) from exc


@router.post("/ai/transcripts/{tid}/ask")
def ask(tid: uuid.UUID, body: AskIn, _: Caller = Depends(require("operator")),
        _l: Caller = Depends(limited("ai", "ai_rate_per_minute", 60)), db: Session = Depends(get_db)):
    return _ai(qa.ask, _get(db, tid), body.question)


@router.post("/ai/transcripts/{tid}/summary")
def summary(tid: uuid.UUID, _: Caller = Depends(require("operator")),
            _l: Caller = Depends(limited("ai", "ai_rate_per_minute", 60)), db: Session = Depends(get_db)):
    return _ai(qa.summarize, _get(db, tid))


class TranslateIn(BaseModel):
    target: str = Field(pattern="^(en|hi|te|ta|es|fr|de|ja|zh|ar)$")


@router.post("/ai/transcripts/{tid}/translate", status_code=201)
def translate(tid: uuid.UUID, body: TranslateIn, _: Caller = Depends(require("operator")),
              _l: Caller = Depends(limited("ai", "ai_rate_per_minute", 60)), db: Session = Depends(get_db)):
    try:
        return _view(_ai(tr_svc.translate, db, _get(db, tid), body.target), True)
    except tr_svc.TranslateError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/search")
def search(q: str, ai: bool = True, caller: Caller = Depends(require("viewer")), db: Session = Depends(get_db)):
    q = q.strip()
    if not 2 <= len(q) <= 200:
        raise HTTPException(422, "Search for 2–200 characters")
    if ai:
        from rendergrid.security.deps import _limit
        from rendergrid.config import get_settings
        _limit(f"ai:{caller.user_id}", get_settings().ai_rate_per_minute, 60)
    return search_svc.search(db, q, use_ai=ai)
