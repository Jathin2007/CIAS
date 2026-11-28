"""Phase 5 laboratory: the Benchmark Lab driver and exports, and the Chaos Lab's request,
targeting and measured-recovery logic (the Docker calls themselves are covered in test_docker_api)."""

import uuid
from datetime import timedelta

from sqlalchemy import select, update

from conftest import new_client
from rendergrid.models import BenchmarkRun, BenchmarkTrial, ChaosExperiment, ClusterEvent, Job, Task
from rendergrid.queue import get_redis
from rendergrid.services import benchmarks as bench
from rendergrid.services import chaos
from rendergrid.services import jobs as job_svc
from rendergrid.services.scheduling import get_policy
from rendergrid.worker import Worker

V1 = "/api/v1"


def upload(c, path):
    with path.open("rb") as f:
        return c.post(f"{V1}/media", files={"file": ("clip.mp4", f, "video/mp4")}).json()


def bench_body(asset_id, **kw):
    return {"name": "single vs segmented", "input_asset_id": asset_id, "segment_seconds": 2,
            "params": {"crf": 32, "preset": "ultrafast", "max_height": 240},
            "matrix": [{"strategy": "single", "workers": 1}, {"strategy": "segmented", "workers": 2}], **kw}


def step(db, healthy, busy=0):
    db.expire_all()
    bench.advance(db, get_redis(), healthy=healthy, busy=busy, environment={"docker_vm_cpus": 8})
    db.expire_all()


def trial(db, run_id, seq) -> BenchmarkTrial:
    return db.scalar(select(BenchmarkTrial).where(BenchmarkTrial.run_id == uuid.UUID(run_id), BenchmarkTrial.seq == seq))


# ---- Benchmark Lab ------------------------------------------------------------------------------

def test_benchmark_runs_the_matrix_measures_and_restores_policy(client, db, sample_video):
    a = upload(client, sample_video)
    p = get_policy(db)
    p.autoscale, p.min_workers, p.max_workers = True, 1, 3
    db.commit()
    with new_client("vic", "viewer") as v:
        assert v.post(f"{V1}/benchmarks", json=bench_body(a["id"])).status_code == 403
    run = client.post(f"{V1}/benchmarks", json=bench_body(a["id"])).json()
    assert run["status"] == "queued" and run["trials_total"] == 2
    held = [db.get(Job, uuid.UUID(t["job_id"])) for t in run["trials"]]
    assert [j.status for j in held] == ["paused", "paused"] and held[1].total_frames == 75  # planned up front
    assert Worker(worker_id="eager").drain() == 0          # held jobs cannot be claimed

    step(db, healthy=1)                                    # start: save policy, pin to 1
    t0 = trial(db, run["id"], 0)
    assert t0.status == "warming" and (get_policy(db).autoscale, get_policy(db).min_workers) == (False, 1)
    step(db, healthy=0)                                    # pool not ready yet
    assert trial(db, run["id"], 0).status == "warming" and "0 healthy" in trial(db, run["id"], 0).note
    step(db, healthy=1)                                    # exactly 1 idle worker → job starts
    assert trial(db, run["id"], 0).status == "running"
    Worker(worker_id="w1").drain()
    step(db, healthy=1)
    t0 = trial(db, run["id"], 0)
    assert t0.status == "completed" and t0.wall_s > 0 and t0.frames == 75 and t0.workers_used == 1

    step(db, healthy=1)                                    # next trial pins 2 workers
    assert trial(db, run["id"], 1).status == "warming" and get_policy(db).min_workers == 2
    step(db, healthy=2, busy=1)                            # a busy worker: not a clean start
    assert trial(db, run["id"], 1).status == "warming"
    step(db, healthy=2)
    Worker(worker_id="w2").drain()
    step(db, healthy=2)
    step(db, healthy=2)                                    # no trials left → finish, restore policy
    db.expire_all()
    r = db.get(BenchmarkRun, uuid.UUID(run["id"]))
    assert r.status == "completed" and r.saved_policy is None
    assert r.environment["docker_vm_cpus"] == 8 and r.environment["ffmpeg_threads_per_worker"] >= 1
    p = get_policy(db)
    assert (p.autoscale, p.min_workers, p.max_workers) == (True, 1, 3)

    body = client.get(f"{V1}/benchmarks/{run['id']}").json()
    rows = body["summary"]
    assert [(x["strategy"], x["workers"]) for x in rows] == [("single", 1), ("segmented", 2)]
    assert rows[0]["baseline"] and rows[0]["speedup"] == 1.0 and rows[1]["speedup"] > 0
    assert all(t["status"] == "completed" for t in body["trials"])


def test_benchmark_waits_for_other_jobs_and_times_out_on_the_pool(client, db, sample_video, monkeypatch):
    a = upload(client, sample_video)
    other = client.post(f"{V1}/jobs", json={"input_asset_id": a["id"], "params": {"crf": 32}}).json()
    run = client.post(f"{V1}/benchmarks", json=bench_body(a["id"], matrix=[{"strategy": "single", "workers": 3}])).json()
    step(db, healthy=3)
    step(db, healthy=3)
    assert "other jobs" in trial(db, run["id"], 0).note        # fairness: never measured under load
    client.post(f"{V1}/jobs/{other['id']}/cancel")
    monkeypatch.setattr(bench, "WARM_TIMEOUT", timedelta(seconds=0))
    step(db, healthy=1)                                         # pool stuck below 3 → trial fails
    t = trial(db, run["id"], 0)
    assert t.status == "failed" and "did not reach 3" in t.note
    step(db, healthy=1)
    assert db.get(BenchmarkRun, uuid.UUID(run["id"])).status == "failed"
    assert get_policy(db).autoscale is True                     # restored even when nothing completed


def test_benchmark_cancel_restores_policy_and_rejects_long_inputs(client, db, sample_video, monkeypatch):
    a = upload(client, sample_video)
    run = client.post(f"{V1}/benchmarks", json=bench_body(a["id"])).json()
    step(db, healthy=1)
    assert get_policy(db).autoscale is False
    out = client.post(f"{V1}/benchmarks/{run['id']}/cancel").json()
    assert out["status"] == "cancelled"
    db.expire_all()
    assert {db.get(Job, uuid.UUID(t["job_id"])).status for t in out["trials"]} == {"cancelled"}
    assert get_policy(db).autoscale is True
    monkeypatch.setattr(bench, "MAX_INPUT_SECONDS", 1)
    r = client.post(f"{V1}/benchmarks", json=bench_body(a["id"]))
    assert r.status_code == 422 and "at most 1 s" in r.json()["detail"]
    dup = client.post(f"{V1}/benchmarks", json=bench_body(a["id"], matrix=[{"strategy": "single", "workers": 1}] * 2))
    assert dup.status_code == 422


def test_exports_are_safe_and_self_contained(client, db, sample_video):
    a = upload(client, sample_video)
    run = client.post(f"{V1}/benchmarks", json=bench_body(a["id"], name="=HYPERLINK(\"x\") <b>bold</b>")).json()
    csv_r = client.get(f"{V1}/benchmarks/{run['id']}/export.csv")
    assert csv_r.status_code == 200 and "attachment" in csv_r.headers["content-disposition"]
    first = csv_r.text.splitlines()[0]
    assert "'=HYPERLINK" in first                       # formula injection neutralised
    assert "seq,repeat,strategy,workers" in csv_r.text and csv_r.text.count("\nwaiting") == 0
    html_r = client.get(f"{V1}/benchmarks/{run['id']}/export.html")
    assert "default-src 'none'" in html_r.headers["content-security-policy"]
    assert "&lt;b&gt;bold&lt;/b&gt;" in html_r.text and "<b>bold</b>" not in html_r.text
    assert "<script" not in html_r.text and "http" not in html_r.text.split("<body>")[1].split("RenderGrid")[0]


# ---- Chaos Lab --------------------------------------------------------------------------------

def test_chaos_needs_admin_confirmation_and_runs_one_at_a_time(client, db, sample_video):
    a = upload(client, sample_video)
    with new_client("ollie", "operator") as op:
        assert op.post(f"{V1}/chaos", json={"kind": "worker_kill", "confirm": True}).status_code == 403
    assert client.post(f"{V1}/chaos", json={"kind": "worker_kill", "confirm": False}).status_code == 422
    assert client.post(f"{V1}/chaos", json={"kind": "rm_rf", "confirm": True}).status_code == 422
    e = client.post(f"{V1}/chaos", json={"kind": "worker_kill", "confirm": True, "input_asset_id": a["id"]}).json()
    job = db.get(Job, uuid.UUID(e["job_id"]))
    assert e["status"] == "requested" and job.strategy == "segmented" and job.params["preset"] == "slow"
    assert job.segment_seconds == chaos.SEGMENT_SECONDS and job.params["max_height"] is None
    again = client.post(f"{V1}/chaos", json={"kind": "worker_pause", "confirm": True})
    assert again.status_code == 422 and "one at a time" in again.json()["detail"]
    db.execute(update(ChaosExperiment).values(requested_at=job_svc.now() - timedelta(minutes=5)))
    db.commit()
    chaos.expire_requests(db)
    db.expire_all()
    assert db.get(ChaosExperiment, uuid.UUID(e["id"])).status == "failed"


def test_target_selection_is_narrow():
    job = uuid.uuid4()
    exp = ChaosExperiment(kind="worker_kill", job_id=job)
    hb = lambda **k: {"id": "w", "state": "busy", "current_task": str(uuid.uuid4()), "current_job": str(job),  # noqa: E731
                      "task_seconds": "5.0", **k}
    workers = [
        {"container_id": "1" * 64, "state": "running", "draining": False, "heartbeat": {"state": "idle", "current_task": ""}},
        {"container_id": "2" * 64, "state": "running", "draining": True, "heartbeat": hb()},
        {"container_id": "3" * 64, "state": "running", "draining": False, "heartbeat": hb(current_job=str(uuid.uuid4()))},
        {"container_id": "4" * 64, "state": "running", "draining": False, "heartbeat": hb(task_seconds="0.2")},
        {"container_id": "5" * 64, "state": "running", "draining": False, "heartbeat": hb()},
    ]
    assert chaos.pick_target(exp, workers)["container_id"] == "5" * 64
    assert chaos.pick_target(exp, workers[:4]) is None


def test_request_fails_fast_when_the_test_job_ends_first(client, db, sample_video):
    a = upload(client, sample_video)
    e = client.post(f"{V1}/chaos", json={"kind": "worker_pause", "confirm": True, "input_asset_id": a["id"]}).json()
    Worker(worker_id="quick").drain()               # the job finishes before anything was injected
    chaos.expire_requests(db)
    db.expire_all()
    exp = db.get(ChaosExperiment, uuid.UUID(e["id"]))
    assert exp.status == "failed" and "before any task ran long enough" in exp.error


def test_recovery_is_measured_from_real_records(client, db, sample_video):
    a = upload(client, sample_video)
    e = client.post(f"{V1}/chaos", json={"kind": "worker_kill", "confirm": True, "input_asset_id": a["id"]}).json()
    exp = db.get(ChaosExperiment, uuid.UUID(e["id"]))
    victim_cid = "abcdef012345" + "0" * 52
    victim = f"{victim_cid[:12]}-dead01"
    task = db.scalars(select(Task).where(Task.job_id == exp.job_id, Task.kind == "video_segment")
                      .order_by(Task.seq)).first()
    assert job_svc.claim(db, task.id, victim) is not None          # the victim is mid-segment …
    chaos.record_injection(db, exp, {"container_id": victim_cid, "heartbeat": {
        "id": victim, "current_task": str(task.id), "current_job": str(exp.job_id)}})
    # … what the controller does on its next tick after the container exits:
    db.add(ClusterEvent(kind="worker_failed", container=victim_cid[:12], message="exited with code 137"))
    db.commit()
    out = job_svc.release_dead_worker(db, get_redis(), victim_cid[:12], "died (container exited)")
    assert [str(task.id)] == out["requeued"]
    db.add(ClusterEvent(kind="tasks_recovered", container=victim_cid[:12], message="recovered 1 task"))
    db.commit()
    chaos.observe(db, exp)
    assert exp.status == "injected" and exp.result["detected_by"] == "worker_failed"
    db.execute(update(Task).where(Task.id == task.id).values(available_at=job_svc.now()))
    db.commit()
    Worker(worker_id="survivor-01").drain()                     # the rest of the cluster finishes the job
    db.expire_all()
    exp = db.get(ChaosExperiment, exp.id)
    chaos.observe(db, exp)
    res = exp.result
    assert exp.status == "completed" and res["job_status"] == "completed"
    assert res["frames_ok"] and res["frames_output"] == res["frames_expected"] == 75
    assert res["task_restarted_on"] == "survivor-01" and res["task_attempts"] == 2
    assert res["verdict"].startswith("recovered") and res["dead_tasks"] == 0
    assert [t["what"] for t in res["timeline"]][0] == "requested"
