"""Scheduling against the real database: priority, deadlines, per-job caps, demand,
deadline escalation, and the cluster/scheduler API."""

import uuid
from datetime import timedelta

from sqlalchemy import select, update

from rendergrid.models import Job, Task
from rendergrid.services import jobs as svc
from rendergrid.services import scheduling


def upload(client, path):
    with path.open("rb") as f:
        return client.post("/api/v1/media", files={"file": ("clip.mp4", f, "video/mp4")}).json()


def create(client, asset_id, **body):
    body.setdefault("params", {"crf": 30, "max_height": 240})
    r = client.post("/api/v1/jobs", json={"input_asset_id": asset_id, **body})
    assert r.status_code == 201, r.text
    return r.json()


def claimed_job(db, worker):
    t = svc.claim_next(db, worker)
    return str(t.job_id) if t else None


def test_high_priority_job_is_served_first(client, db, sample_video):
    a = upload(client, sample_video)
    low = create(client, a["id"], priority="low")
    high = create(client, a["id"], priority="high")
    assert claimed_job(db, "w1") == high["id"]
    assert claimed_job(db, "w2") == low["id"]


def test_earliest_deadline_first_then_no_deadline(client, db, sample_video):
    a = upload(client, sample_video)
    none = create(client, a["id"])
    late = create(client, a["id"], deadline_minutes=120)
    soon = create(client, a["id"], deadline_minutes=10)
    order = [claimed_job(db, f"w{i}") for i in range(3)]
    assert order == [soon["id"], late["id"], none["id"]]


def test_economy_job_runs_one_task_at_a_time(client, db, sample_video):
    a = upload(client, sample_video)
    eco = create(client, a["id"], strategy="segmented", segment_seconds=2, mode="economy")
    assert eco["max_parallel"] == 1
    assert claimed_job(db, "w1") == eco["id"]
    assert svc.claim_next(db, "w2") is None  # cap reached; nothing else runnable
    other = create(client, a["id"])
    assert claimed_job(db, "w2") == other["id"]  # a free worker takes another job instead


def test_turbo_allows_three_concurrent_tasks(client, db, sample_video):
    a = upload(client, sample_video)
    turbo = create(client, a["id"], strategy="segmented", segment_seconds=2, mode="turbo")
    got = [claimed_job(db, f"w{i}") for i in range(4)]
    assert got[:3] == [turbo["id"]] * 3 and got[3] is None


def test_demand_counts_each_job_up_to_its_cap(client, db, sample_video):
    a = upload(client, sample_video)
    create(client, a["id"], strategy="segmented", segment_seconds=2, mode="economy")  # 2 segs + audio
    create(client, a["id"], strategy="segmented", segment_seconds=2, mode="turbo")
    need, runnable, running = scheduling.demand(db)
    assert need == 1 + 3 and runnable == 6 and running == 0


def test_deadline_at_risk_escalates_to_turbo(client, db, sample_video):
    a = upload(client, sample_video)
    # Measured history: 30 frames per second per worker.
    hist = create(client, a["id"], strategy="segmented", segment_seconds=2)
    t0 = svc.now() - timedelta(minutes=5)
    db.execute(update(Task).where(Task.job_id == uuid.UUID(hist["id"]), Task.kind == "video_segment")
               .values(status="completed", output_frames=30, started_at=t0, finished_at=t0 + timedelta(seconds=1)))
    db.execute(update(Job).where(Job.id == uuid.UUID(hist["id"])).values(status="completed"))
    db.commit()
    # 75 frames left at 1 worker ≈ 2.5 s + 5 s assembly allowance; a deadline in 1 minute is safe …
    safe = create(client, a["id"], strategy="segmented", segment_seconds=2, mode="economy", deadline_minutes=1)
    # … so make it tight by moving the deadline to 3 seconds from now.
    db.execute(update(Job).where(Job.id == uuid.UUID(safe["id"])).values(deadline_at=svc.now() + timedelta(seconds=3)))
    db.commit()
    changed = scheduling.escalate_at_risk(db)
    assert [str(c[0]) for c in changed] == [safe["id"]]
    db.expire_all()
    assert db.get(Job, uuid.UUID(safe["id"])).max_parallel == 3
    events = client.get(f"/api/v1/jobs/{safe['id']}").json()["events"]
    assert events[-1]["kind"] == "deadline_escalated"


def test_scheduler_queue_endpoint_orders_jobs(client, sample_video):
    a = upload(client, sample_video)
    create(client, a["id"], priority="low")
    high = create(client, a["id"], priority="high", strategy="segmented", segment_seconds=2, mode="turbo")
    body = client.get("/api/v1/scheduler/queue").json()
    assert [j["job_id"] for j in body["jobs"]][0] == high["id"]
    assert body["jobs"][0]["max_parallel"] == 3 and body["demand"] == 1 + 3


def test_policy_validation_and_audit(client, db):
    assert client.put("/api/v1/cluster/policy", json={"autoscale": True, "min_workers": 3, "max_workers": 2}).status_code == 422
    assert client.put("/api/v1/cluster/policy", json={"autoscale": True, "min_workers": 1, "max_workers": 4}).status_code == 422
    r = client.put("/api/v1/cluster/policy", json={"autoscale": False, "min_workers": 2, "max_workers": 3})
    assert r.status_code == 200 and r.json()["min_workers"] == 2
    body = client.get("/api/v1/cluster").json()
    assert body["controller_online"] is False  # no controller in tests → reported, not invented
    assert body["policy"]["autoscale"] is False
    assert body["events"][0]["kind"] == "policy_changed"
    client.put("/api/v1/cluster/policy", json={"autoscale": True, "min_workers": 1, "max_workers": 3})


def test_jobs_reject_invalid_scheduling_options(client, sample_video):
    a = upload(client, sample_video)
    for bad in ({"mode": "ludicrous"}, {"priority": "urgent"}, {"deadline_minutes": 0}, {"deadline_minutes": 5000}):
        assert client.post("/api/v1/jobs", json={"input_asset_id": a["id"], **bad}).status_code == 422


def test_metrics_endpoint_serialises_samples(client, db):
    from rendergrid.models import MetricSample

    db.add_all([MetricSample(scope="vm", name="docker-vm", cpu_pct=12.5, mem_bytes=3 * 1024**3, mem_limit=8 * 1024**3),
                MetricSample(scope="cluster", name="workers", data={"active": 2, "desired": 3, "demand": 3, "runnable": 4}),
                MetricSample(scope="container", name="rendergrid-api-1", cpu_pct=1.0, mem_bytes=80_000_000)])
    db.commit()
    body = client.get("/api/v1/metrics?minutes=5").json()
    assert body["vm"][0]["cpu_pct"] == 12.5 and isinstance(body["vm"][0]["t"], str)
    assert body["cluster"][0]["desired"] == 3
    assert body["containers"]["rendergrid-api-1"][0]["mem_bytes"] == 80_000_000
