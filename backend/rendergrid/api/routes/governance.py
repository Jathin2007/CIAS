"""Settings (admin edits, everyone reads), the hypothetical cost estimator, and reports."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from rendergrid import __version__
from rendergrid.config import get_settings
from rendergrid.db import get_db
from rendergrid.models import HARD_MAX_WORKERS, MODE_PARALLELISM
from rendergrid.security import audit
from rendergrid.security.deps import Caller, client_ip, require
from rendergrid.services import costs, reports
from rendergrid.services import settings as settings_svc

router = APIRouter(tags=["governance"])



def period(days: int = 7) -> int:
    """Reporting periods: 1, 7 or 30 days."""
    if days not in reports.PERIODS:
        raise HTTPException(422, f"days must be one of {', '.join(map(str, reports.PERIODS))}")
    return days


@router.get("/settings/cost-model")
def get_cost_model(db: Session = Depends(get_db)):
    return settings_svc.get(db, "cost_model").model_dump()


@router.put("/settings/cost-model")
def put_cost_model(body: dict, request: Request, caller: Caller = Depends(require("admin")),
                   db: Session = Depends(get_db)):
    try:
        new, changed = settings_svc.put(db, "cost_model", body, caller.user_id)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_context=False)) from exc
    if changed:  # prices are not secret: record exactly what changed
        audit.record("settings.cost_model", "ok", user_id=caller.user_id, username=caller.username,
                     ip=client_ip(request), status_code=200, changed=changed)
    return new.model_dump()


@router.get("/settings/runtime")
def runtime():
    """Effective configuration, read-only. An explicit allowlist: no URLs, tokens, ARNs or bucket names."""
    s = get_settings()
    return {
        "version": __version__,
        "modes": {"storage": s.storage_mode, "dispatch": s.queue_mode, "aws_region": s.aws_region
                  if (s.storage_mode == "s3" or s.queue_mode == "sqs") else None},
        "media": {"max_upload_mb": s.max_upload_mb, "allowed_extensions": list(s.allowed_extensions),
                  "ffmpeg_threads_per_worker": s.ffmpeg_threads, "job_timeout_seconds": s.job_timeout_seconds},
        "workers": {"hard_max": HARD_MAX_WORKERS, "memory_bytes": s.worker_memory_bytes,
                    "cpus": s.worker_nano_cpus / 1e9, "mode_parallelism": MODE_PARALLELISM,
                    "lease_seconds": s.job_lease_seconds, "heartbeat_seconds": s.worker_heartbeat_seconds,
                    "max_attempts": s.job_max_attempts, "controller_tick_seconds": s.controller_tick_seconds,
                    "scale_down_delay_seconds": s.scale_down_delay_seconds},
        "ai": {"model": s.ollama_model, "num_ctx": s.ai_num_ctx, "keep_alive": s.ai_keep_alive,
               "max_answer_tokens": s.ai_max_answer_tokens},
        "security": {"session_ttl_hours": s.session_ttl_hours, "session_idle_minutes": s.session_idle_minutes,
                     "script_token_days": s.api_token_days, "cookie_secure": s.cookie_secure,
                     "login_max_failures": s.login_max_failures, "login_window_seconds": s.login_window_seconds,
                     "write_rate_per_minute": s.write_rate_per_minute, "upload_rate_per_10min": s.upload_rate_per_10min,
                     "ai_rate_per_minute": s.ai_rate_per_minute},
        "where_to_change": "These come from .env (see .env.example) and take effect after ./scripts/start.sh.",
    }


@router.get("/costs")
def cost_estimate(days: int = 30, db: Session = Depends(get_db)):
    return costs.estimate(db, days=period(days))


@router.get("/reports/summary")
def report_summary(days: int = 7, db: Session = Depends(get_db)):
    return reports.summary(db, period(days))


@router.get("/reports/export.html")
def report_html(days: int = 7, db: Session = Depends(get_db)):
    days = period(days)
    body = reports.to_html(reports.summary(db, days))
    return Response(body, media_type="text/html; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="rendergrid-report-{days}d.html"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


@router.get("/cloud/monitoring")
def cloud_monitoring(refresh: bool = False):
    """Lambda verifier, CloudWatch metrics and alarms, and the budget (hybrid mode only)."""
    s = get_settings()
    if s.storage_mode != "s3" and s.queue_mode != "sqs":
        return {"mode": "local", "message": "Local mode: AWS monitoring is not used. Switch to hybrid mode to see it."}
    from rendergrid.cloud import monitoring
    from rendergrid.cloud.credentials import CredentialsUnavailable
    try:
        return {"mode": "hybrid", **monitoring.overview(refresh)}
    except CredentialsUnavailable as exc:
        raise HTTPException(503, f"AWS credentials unavailable: {exc}") from exc


@router.get("/cloud/backups")
def cloud_backups():
    """Database backups stored in S3 (made with ./scripts/backup.sh)."""
    s = get_settings()
    if s.storage_mode != "s3":
        return {"mode": "local", "backups": [], "message": "Local mode: backups stay in ./backups on this Mac."}
    from rendergrid.ops.backup import listing
    return {"mode": "hybrid", "backups": listing()}
