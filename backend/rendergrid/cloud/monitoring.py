"""AWS monitoring (Phase 8): RenderGrid's own CloudWatch metrics, the object-verifier Lambda,
alarms and the cost budget — read through the least-privilege app role.

Free-tier discipline, measured against AWS pricing rules:
  * 7 custom metrics in total (4 from the Lambda, 3 from the app) — the free tier covers 10;
  * reads use GetMetricStatistics/DescribeAlarms/FilterLogEvents (covered by the 1M free API
    requests; GetMetricData is not, so it is never used);
  * the overview is cached for 5 minutes and the budget for 6 hours.
"""

import json
import time
from datetime import UTC, datetime, timedelta

from rendergrid.cloud.credentials import session
from rendergrid.config import get_settings

NAMESPACE = "RenderGrid"
FUNCTION = "rendergrid-object-verifier"
BUDGET = "rendergrid-monthly"
APP_METRICS = ("WorkersActive", "TasksQueued", "AnomaliesOpen")
_cache: dict[str, tuple[float, dict]] = {}


def publish(values: dict[str, float]) -> None:
    """One PutMetricData request per minute from the cloud agent (≈ 43k requests/month, free)."""
    cw = session().client("cloudwatch", region_name=get_settings().aws_region)
    cw.put_metric_data(Namespace=NAMESPACE, MetricData=[
        {"MetricName": k, "Value": float(v), "Unit": "Count"} for k, v in values.items() if k in APP_METRICS])


def app_values(db) -> dict[str, float]:
    from sqlalchemy import func, select

    from rendergrid import queue
    from rendergrid.models import Anomaly, Task
    state = queue.cluster_state(queue.get_redis()) or {}
    return {"WorkersActive": state.get("active", 0) or 0,
            "TasksQueued": db.scalar(select(func.count()).select_from(Task).where(Task.status == "queued")) or 0,
            "AnomaliesOpen": db.scalar(select(func.count()).select_from(Anomaly).where(Anomaly.closed_at.is_(None))) or 0}


def _stat(cw, ns: str, name: str, dims: list[dict], stat: str, hours: int = 24, period: int = 3600) -> list[dict]:
    end = datetime.now(UTC)
    r = cw.get_metric_statistics(Namespace=ns, MetricName=name, Dimensions=dims, StartTime=end - timedelta(hours=hours),
                                 EndTime=end, Period=period, Statistics=[stat])
    return sorted(({"t": p["Timestamp"].isoformat(), "v": p[stat]} for p in r["Datapoints"]), key=lambda x: x["t"])


def overview(refresh: bool = False) -> dict:
    hit = _cache.get("overview")
    if hit and not refresh and time.monotonic() - hit[0] < 300:
        return {**hit[1], "cached_age_s": round(time.monotonic() - hit[0])}
    s = get_settings()
    sess = session()
    region = s.aws_region
    cw, lam, logs = (sess.client(n, region_name=region) for n in ("cloudwatch", "lambda", "logs"))
    out: dict = {"region": region, "generated_at": datetime.now(UTC).isoformat()}
    try:
        cfg = lam.get_function_configuration(FunctionName=FUNCTION)
        out["lambda"] = {"name": FUNCTION, "state": cfg.get("State"), "runtime": cfg.get("Runtime"),
                         "architecture": (cfg.get("Architectures") or ["?"])[0], "memory_mb": cfg.get("MemorySize"),
                         "timeout_s": cfg.get("Timeout"), "last_modified": cfg.get("LastModified")}
    except Exception as exc:  # noqa: BLE001
        out["lambda"] = {"error": f"{exc.__class__.__name__}"}
    sum24 = lambda ns, m, d=(): sum(p["v"] for p in _stat(cw, ns, m, list(d), "Sum"))  # noqa: E731
    fn_dim = [{"Name": "FunctionName", "Value": FUNCTION}]
    out["last_24h"] = {"invocations": sum24("AWS/Lambda", "Invocations", fn_dim), "errors": sum24("AWS/Lambda", "Errors", fn_dim),
                       "objects_verified": sum24(NAMESPACE, "ObjectsVerified"), "objects_mismatched": sum24(NAMESPACE, "ObjectsMismatched"),
                       "objects_skipped": sum24(NAMESPACE, "ObjectsSkipped"), "verified_bytes": sum24(NAMESPACE, "VerifiedBytes")}
    recent = []
    try:
        ev = logs.filter_log_events(logGroupName=f"/aws/lambda/{FUNCTION}", filterPattern='"result"',
                                    startTime=int((time.time() - 86400) * 1000), limit=50)
        for e in ev.get("events", []):
            try:
                recent.append({**json.loads(e["message"]), "at": datetime.fromtimestamp(e["timestamp"] / 1000, UTC).isoformat()})
            except ValueError:
                pass
    except Exception as exc:  # noqa: BLE001
        out["log_error"] = exc.__class__.__name__
    out["recent_verifications"] = sorted(recent, key=lambda r: r["at"], reverse=True)[:15]
    alarms = cw.describe_alarms(AlarmNamePrefix="RenderGrid-").get("MetricAlarms", [])
    out["alarms"] = [{"name": a["AlarmName"], "state": a["StateValue"], "reason": a.get("StateReason", "")[:200],
                      "description": a.get("AlarmDescription", ""), "updated": a.get("StateUpdatedTimestamp").isoformat()
                      if a.get("StateUpdatedTimestamp") else None} for a in alarms]
    out["app_metrics"] = {m: _stat(cw, NAMESPACE, m, [], "Maximum", hours=6, period=300) for m in APP_METRICS}
    out["budget"] = budget(sess)
    out["cost_controls"] = {"custom_metrics": 7, "custom_metrics_free": 10,
                            "reads": "GetMetricStatistics, DescribeAlarms, FilterLogEvents (free API requests)"}
    _cache["overview"] = (time.monotonic(), out)
    return {**out, "cached_age_s": 0}


def budget(sess=None) -> dict:
    hit = _cache.get("budget")
    if hit and time.monotonic() - hit[0] < 6 * 3600:
        return hit[1]
    sess = sess or session()
    try:
        account = sess.client("sts").get_caller_identity()["Account"]
        b = sess.client("budgets", region_name="us-east-1").describe_budget(AccountId=account, BudgetName=BUDGET)["Budget"]
        spend = b.get("CalculatedSpend", {})
        out = {"name": BUDGET, "limit": b["BudgetLimit"]["Amount"], "unit": b["BudgetLimit"]["Unit"],
               "actual": spend.get("ActualSpend", {}).get("Amount"), "forecast": spend.get("ForecastedSpend", {}).get("Amount"),
               "alerts": "e-mail at 50% of actual and 100% of forecast"}
    except Exception as exc:  # noqa: BLE001
        out = {"error": exc.__class__.__name__}
    _cache["budget"] = (time.monotonic(), out)
    return out
