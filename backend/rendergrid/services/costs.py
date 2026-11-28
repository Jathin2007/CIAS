"""Cost estimator: measured usage × prices the user entered. Always labelled hypothetical.

Usage is measured, never assumed:
  - busy worker time: sum of (finished − started) over task attempts that finished in the window
    (only each task's last attempt has timestamps, so earlier failed attempts are not counted)
  - S3: bytes of current object versions RenderGrid synced (older versions are not counted)
  - SQS: RenderGrid's own request counters (kept 35 days)
Money appears only for lines whose price was entered; nothing is invented.
"""

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid.cloud.queues import call_counts
from rendergrid.config import get_settings
from rendergrid.models import Job, MediaAsset, Task
from rendergrid.services import settings as settings_svc
from rendergrid.services.jobs import now

GB = 1024 ** 3


def usage(db: Session, days: int) -> dict:
    since = now() - timedelta(days=days)
    busy_s = db.scalar(select(func.coalesce(func.sum(func.extract("epoch", Task.finished_at - Task.started_at)), 0))
                       .where(Task.finished_at >= since, Task.started_at.is_not(None))) or 0
    tasks = db.scalar(select(func.count()).select_from(Task)
                      .where(Task.finished_at >= since, Task.started_at.is_not(None))) or 0
    jobs_done = db.scalar(select(func.count()).select_from(Job).where(Job.finished_at >= since,
                                                                      Job.status == "completed")) or 0
    s3_bytes = db.scalar(select(func.coalesce(func.sum(MediaAsset.size_bytes), 0))
                         .where(MediaAsset.sync_status == "synced")) or 0
    try:
        counts = call_counts(days=min(days, 35))
    except Exception:  # Redis down: report what is known
        counts = {}
    sqs_requests = sum(sum(v.values()) for v in counts.values())
    s = get_settings()
    return {"window_days": days, "busy_worker_seconds": round(float(busy_s), 1), "tasks": tasks,
            "jobs_completed": jobs_done, "s3_stored_bytes": int(s3_bytes), "sqs_requests": sqs_requests,
            "sqs_days_counted": len(counts), "worker_cpus": s.worker_nano_cpus / 1e9,
            "storage_mode": s.storage_mode, "queue_mode": s.queue_mode}


def estimate(db: Session, days: int = 30) -> dict:
    m = settings_svc.get(db, "cost_model")
    u = usage(db, days)
    month = 30 / days                      # scale the measured window to a 30-day month
    lines = []

    def line(name: str, quantity: float, unit: str, price: float | None, price_unit: str, per: float = 1.0,
             basis: str = ""):
        cost = None if price is None else round(quantity / per * price, 4)
        lines.append({"item": name, "quantity": round(quantity, 4), "unit": unit, "price": price,
                      "price_unit": price_unit, "cost": cost, "basis": basis})

    gb = u["s3_stored_bytes"] / GB
    line("S3 storage (current versions)", gb, "GB-month", m.s3_per_gb_month, "per GB-month",
         basis="bytes RenderGrid synced, held for a month")
    sqs_days = max(u["sqs_days_counted"], 1)
    sqs_month = u["sqs_requests"] * 30 / sqs_days
    billable = max(0.0, sqs_month - (m.sqs_free_per_month or 0))
    line("SQS requests (billable, per month)", billable, "requests", m.sqs_per_million, "per million requests",
         per=1_000_000,
         basis=f"{u['sqs_requests']:,} counted over {u['sqs_days_counted']} day(s), scaled to 30 days"
               + (f", minus {m.sqs_free_per_month:,} free" if m.sqs_free_per_month else ""))
    busy_h = u["busy_worker_seconds"] / 3600 * month
    if m.watts_per_busy_worker is not None:
        kwh = busy_h * m.watts_per_busy_worker / 1000
        line("Local electricity (busy workers)", kwh, "kWh", m.electricity_per_kwh, "per kWh",
             basis=f"{busy_h:.2f} busy worker-hours/month × {m.watts_per_busy_worker:g} W (your estimate)")
    else:
        lines.append({"item": "Local electricity (busy workers)", "quantity": None, "unit": "kWh", "price": m.electricity_per_kwh,
                      "price_unit": "per kWh", "cost": None, "basis": "enter watts per busy worker to estimate"})
    vcpu_h = busy_h * u["worker_cpus"]
    line("Same work on cloud vCPUs (comparison only)", vcpu_h, "vCPU-hours", m.cloud_vcpu_hour, "per vCPU-hour",
         basis=f"{busy_h:.2f} busy worker-hours × {u['worker_cpus']:g} vCPU; not billed — RenderGrid runs locally")

    billed = [ln for ln in lines if ln["cost"] is not None and not ln["item"].startswith("Same work")]
    return {"hypothetical": True, "currency": m.currency, "model": m.model_dump(), "usage": u, "lines": lines,
            "monthly_total": round(sum(ln["cost"] for ln in billed), 2) if billed else None,
            "priced_lines": len(billed),
            "note": "Estimate only. Usage is measured by RenderGrid; prices are the ones entered in Settings. "
                    "It is not a bill: check your provider's billing console for actual charges."}
