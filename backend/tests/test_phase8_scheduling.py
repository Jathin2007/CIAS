"""Phase 8 scheduling: processing-time prediction, predictive autoscaling, anomaly detection."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from rendergrid.models import Anomaly, Job, Task
from rendergrid.orchestration.policy import Memory, Policy, Resources, Timing, WorkerView, decide
from rendergrid.services import anomalies, prediction
from rendergrid.services.jobs import now
from rendergrid.worker import Worker

V1 = "/api/v1"
T0 = datetime(2026, 11, 30, tzinfo=UTC)


def upload(c, path):
    with path.open("rb") as f:
        return c.post(f"{V1}/media", files={"file": ("clip.mp4", f, "video/mp4")}).json()


def worker(i, busy=False):
    return WorkerView(container_id=f"{i:064d}", name=f"w{i}", state="running", created_at=T0 - timedelta(minutes=5),
                      heartbeat={"id": f"w{i}", "state": "busy" if busy else "idle"})


def test_forecast_prewarms_but_respects_the_policy():
    res = Resources(vm_mem_total=8 * 2**30, vm_mem_available=6 * 2**30, vm_cpu_pct=10.0)
    d = decide(T0, Policy(autoscale=True, min_workers=1, max_workers=3), [worker(1)], 0, res, Memory(), Timing(), forecast=2)
    assert d.desired == 2 and d.actions[0].kind == "create" and "pre-warming" in d.actions[0].reason
    d = decide(T0, Policy(autoscale=True, min_workers=1, max_workers=3), [worker(1)], 0, res, Memory(), Timing(), forecast=9)
    assert d.desired == 3                                   # never above the policy maximum
    d = decide(T0, Policy(autoscale=False, min_workers=1, max_workers=1), [worker(1)], 0, res, Memory(), Timing(), forecast=3)
    assert d.desired == 1                                   # a pinned pool ignores the forecast
    assert prediction.forecast_workers(6 / 60, 20.0) == 2   # 6 tasks/min × 20 s each → 2 busy workers
    assert prediction.forecast_workers(0, 20.0) == 0


def test_predictions_come_from_history_and_are_scored(client, db, sample_video):
    a = upload(client, sample_video)
    body = {"type": "compress", "input_asset_id": a["id"], "params": {"crf": 32, "max_height": 240}}
    assert client.post(f"{V1}/jobs/predict", json=body).json()["seconds"] is None      # no history: no guess
    for _ in range(3):
        client.post(f"{V1}/jobs", json=body)
        Worker(worker_id="w-pred").drain()
    p = client.post(f"{V1}/jobs/predict", json=body).json()
    assert p["seconds"] and p["samples"] == 3 and p["basis"] == "same operation and settings"
    j = client.post(f"{V1}/jobs", json=body).json()
    assert db.get(Job, uuid.UUID(j["id"])).predicted_s == p["seconds"]
    Worker(worker_id="w-pred").drain()
    acc = client.get(f"{V1}/predictions/accuracy").json()
    assert acc["jobs"] == 1 and acc["mae_s"] >= 0 and "forecast" in acc


def test_anomalies_open_once_and_close_when_cleared(client, db, sample_video):
    a = upload(client, sample_video)
    j = client.post(f"{V1}/jobs", json={"type": "compress", "input_asset_id": a["id"], "params": {"crf": 32}}).json()
    jid = uuid.UUID(j["id"])
    db.execute(update(Job).where(Job.id == jid).values(status="running", predicted_s=2.0, started_at=now() - timedelta(seconds=90)))
    db.commit()
    first = anomalies.scan(db, vm_mem_available=512 * 2**20, idle_workers=0)
    assert {x.kind for x in first} == {"slow_job", "memory_pressure"}
    assert anomalies.scan(db, vm_mem_available=512 * 2**20) == []                    # not re-opened
    db.execute(update(Job).where(Job.id == jid).values(status="completed", finished_at=now()))
    db.commit()
    anomalies.scan(db, vm_mem_available=4 * 2**30)
    rows = client.get(f"{V1}/anomalies").json()
    assert all(r["closed_at"] for r in rows) and len(rows) == 2
    # Claimable work waiting while workers idle → stuck queue.
    j2 = client.post(f"{V1}/jobs", json={"type": "compress", "input_asset_id": a["id"], "params": {"crf": 32}}).json()
    db.execute(update(Task).where(Task.job_id == uuid.UUID(j2["id"])).values(available_at=now() - timedelta(minutes=6)))
    db.commit()
    assert [x.kind for x in anomalies.scan(db, idle_workers=2)] == ["stuck_queue"]
    assert client.get(f"{V1}/anomalies?open_only=true").json()[0]["kind"] == "stuck_queue"
