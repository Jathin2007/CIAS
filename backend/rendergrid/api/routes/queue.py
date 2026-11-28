"""Task dispatch: mode, live queue statistics, dead letters, diagnostics."""

import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from rendergrid.cloud.credentials import CredentialsUnavailable
from rendergrid.cloud.queues import SEMANTICS, QueueError, call_counts, get_queue
from rendergrid.config import get_settings
from rendergrid.db import get_db
from rendergrid.security.deps import Caller, require

router = APIRouter(prefix="/queue", tags=["queue"])


def _sqs():
    if get_settings().queue_mode != "sqs":
        raise HTTPException(409, "Dispatch is in local mode (Postgres + Redis); there is no SQS queue")
    try:
        return get_queue()
    except (CredentialsUnavailable, QueueError) as exc:
        raise HTTPException(503, f"SQS unavailable: {exc}") from exc


@router.get("/status")
def status(db: Session = Depends(get_db)):
    from rendergrid.cloud.dispatch import in_flight

    s = get_settings()
    out = {"mode": s.queue_mode, "semantics": SEMANTICS}
    if s.queue_mode != "sqs":
        return out
    out["dispatched_not_claimed"] = in_flight(db)
    out["requests_per_day"] = call_counts()
    out["free_tier_note"] = ("SQS includes 1 million free requests per month on the AWS free tier; "
                             "these counts are RenderGrid's own calls, measured by the app.")
    global _stats_cache
    try:
        # Each refresh costs 2 SQS requests; cache so an open dashboard stays well inside the free tier.
        if _stats_cache is None or time.monotonic() - _stats_cache[0] > STATS_TTL:
            _stats_cache = (time.monotonic(), get_queue().stats())
        out["queues"], out["stats_age_s"] = _stats_cache[1], round(time.monotonic() - _stats_cache[0], 1)
    except (CredentialsUnavailable, QueueError) as exc:
        out["error"] = str(exc)
    return out


_stats_cache: tuple[float, dict] | None = None
STATS_TTL = 15.0


@router.get("/dlq")
def dlq(_: Caller = Depends(require("admin"))):
    try:
        return {"messages": _sqs().dlq_peek()}
    except QueueError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/dlq/{message_id}/redrive")
def redrive(message_id: str, _: Caller = Depends(require("admin"))):
    try:
        return {"redriven": message_id, "new_message_id": _sqs().dlq_redrive(message_id)}
    except QueueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/dlq/{message_id}/delete")
def delete(message_id: str, _: Caller = Depends(require("admin"))):
    try:
        _sqs().dlq_delete(message_id)
    except QueueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"deleted": message_id}


@router.post("/diagnostics/round-trip")
def round_trip(_: Caller = Depends(require("admin"))):
    q = _sqs()
    if not q.dlq_url:
        raise HTTPException(409, "RG_SQS_DLQ_URL is not set")
    return q.round_trip()


@router.post("/test/poison")
def poison(_: Caller = Depends(require("admin"))):
    """Demo of dead-lettering: send a message workers cannot process. After 3 receives,
    SQS itself moves it to the DLQ (≈ 15–30 s with idle workers)."""
    try:
        return {"message_id": _sqs().send_poison_test()}
    except QueueError as exc:
        raise HTTPException(502, str(exc)) from exc
