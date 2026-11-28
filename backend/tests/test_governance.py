"""Phase 5: settings, the hypothetical cost estimator and reports — all from measured records."""

from conftest import new_client
from rendergrid.models import AuditEvent
from rendergrid.queue import get_redis
from rendergrid.worker import Worker
from sqlalchemy import select

V1 = "/api/v1"


def upload(c, path):
    with path.open("rb") as f:
        return c.post(f"{V1}/media", files={"file": ("clip.mp4", f, "video/mp4")}).json()


def test_cost_model_starts_empty_and_only_admins_change_it(client, db):
    m = client.get(f"{V1}/settings/cost-model").json()
    assert m["currency"] == "USD" and all(m[k] is None for k in ("s3_per_gb_month", "sqs_per_million",
                                                                 "electricity_per_kwh", "cloud_vcpu_hour"))
    with new_client("vee", "viewer") as v:
        assert v.get(f"{V1}/settings/cost-model").status_code == 200
        assert v.put(f"{V1}/settings/cost-model", json={"currency": "EUR"}).status_code == 403
    bad = client.put(f"{V1}/settings/cost-model", json={"currency": "eur", "s3_per_gb_month": -1, "x": 1})
    assert bad.status_code == 422
    ok = client.put(f"{V1}/settings/cost-model", json={"currency": "EUR", "s3_per_gb_month": 0.025,
                                                       "source_note": "provider page, 28 Nov"}).json()
    assert ok["currency"] == "EUR" and ok["s3_per_gb_month"] == 0.025
    ev = db.scalars(select(AuditEvent).where(AuditEvent.action == "settings.cost_model")).one()
    assert ev.detail["changed"]["currency"] == ["USD", "EUR"]


def test_costs_show_measured_usage_and_money_only_for_priced_lines(client, sample_video):
    a = upload(client, sample_video)
    client.post(f"{V1}/jobs", json={"input_asset_id": a["id"], "params": {"crf": 32, "max_height": 240}})
    Worker(worker_id="w").drain()
    r = get_redis()
    r.hset("rg:sqs:calls:20991231", mapping={"ReceiveMessage": 3_000_000})   # a counted day
    est = client.get(f"{V1}/costs?days=30").json()
    assert est["hypothetical"] is True and est["monthly_total"] is None and est["priced_lines"] == 0
    assert est["usage"]["busy_worker_seconds"] > 0 and est["usage"]["jobs_completed"] == 1
    client.put(f"{V1}/settings/cost-model", json={"sqs_per_million": 0.4, "sqs_free_per_month": 1_000_000,
                                                  "watts_per_busy_worker": 20, "electricity_per_kwh": 0.3})
    est = client.get(f"{V1}/costs?days=30").json()
    lines = {ln["item"]: ln for ln in est["lines"]}
    sqs = lines["SQS requests (billable, per month)"]
    # 3M counted over 1 day → 90M a month, minus 1M free = 89M → 89 × 0.4
    assert sqs["quantity"] == 89_000_000 and sqs["cost"] == 35.6
    assert lines["Local electricity (busy workers)"]["cost"] is not None
    assert lines["S3 storage (current versions)"]["cost"] is None                 # no price → no money
    assert lines["Same work on cloud vCPUs (comparison only)"]["cost"] is None
    assert est["monthly_total"] == round(35.6 + lines["Local electricity (busy workers)"]["cost"], 2)
    assert client.get(f"{V1}/costs?days=2").status_code == 422


def test_report_counts_real_activity_and_exports_safely(client, sample_video):
    a = upload(client, sample_video)
    client.post(f"{V1}/jobs", json={"input_asset_id": a["id"], "params": {"crf": 32, "max_height": 240}})
    client.post(f"{V1}/jobs", json={"input_asset_id": a["id"], "strategy": "segmented", "segment_seconds": 2,
                                    "params": {"crf": 32, "max_height": 240}})
    Worker(worker_id="w").drain()
    rep = client.get(f"{V1}/reports/summary?days=7").json()
    j = rep["jobs"]
    assert j["created"] == 2 and j["by_status"] == {"completed": 2} and j["compressed_jobs"] == 2
    assert {s["strategy"] for s in j["compress_by_strategy"]} == {"single", "segmented"}
    assert 0 < j["median_reduction"] < 1 and j["bytes_out"] < j["bytes_in"]
    assert rep["reliability"]["tasks_completed"] >= 2 and rep["reliability"]["tasks_dead"] == 0
    assert rep["security"]["logins"] == {"ok": 1} and rep["costs"]["hypothetical"]
    h = client.get(f"{V1}/reports/export.html?days=7")
    assert h.status_code == 200 and "attachment" in h.headers["content-disposition"]
    assert "default-src 'none'" in h.headers["content-security-policy"] and "<script" not in h.text
    assert "Activity report: last 7 day(s)" in h.text
    assert client.get(f"{V1}/reports/summary?days=3").status_code == 422


def test_runtime_settings_never_expose_secrets(client, monkeypatch):
    from rendergrid.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "aws_broker_token", "super-secret-token")
    body = client.get(f"{V1}/settings/runtime").text
    assert "super-secret-token" not in body and "postgresql" not in body and "redis://" not in body
    assert "arn:aws" not in body and "http" not in body
