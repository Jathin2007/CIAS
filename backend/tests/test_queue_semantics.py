"""SQS dispatch semantics against moto's SQS emulator (redrive policy included).
These tests encode where SQS differs from the local Postgres + Redis dispatch."""

import json
import time
import uuid
from datetime import timedelta

import boto3
import pytest
from moto import mock_aws
from sqlalchemy import select, update

from rendergrid.cloud import queues as qmod
from rendergrid.cloud.dispatch import dispatch, in_flight
from rendergrid.cloud.queues import SQSTaskQueue
from rendergrid.config import get_settings
from rendergrid.models import Task
from rendergrid.services import jobs as svc
from rendergrid.queue import get_redis
from rendergrid.worker import Worker


@pytest.fixture
def sqs_mode(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "queue_mode", "sqs")
    monkeypatch.setattr(s, "sqs_visibility_seconds", 2)
    monkeypatch.setattr(s, "sqs_wait_seconds", 0)
    monkeypatch.setattr(s, "sqs_dispatch_lookahead", 1)
    with mock_aws():
        c = boto3.client("sqs", region_name="ap-southeast-2")
        dlq = c.create_queue(QueueName="t-dlq")["QueueUrl"]
        dlq_arn = c.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        tq = c.create_queue(QueueName="t-tasks", Attributes={
            "VisibilityTimeout": "2",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"})})["QueueUrl"]
        q = SQSTaskQueue(c, tq, dlq)
        monkeypatch.setattr(q, "POISON_RETRY_DELAY", 0)
        monkeypatch.setattr(qmod, "_queue", q)
        yield q
    qmod.reset_queue()


def upload(client, path):
    with path.open("rb") as f:
        return client.post("/api/v1/media", files={"file": ("clip.mp4", f, "video/mp4")}).json()


def create(client, asset_id, **body):
    body.setdefault("params", {"crf": 32, "max_height": 240})
    r = client.post("/api/v1/jobs", json={"input_asset_id": asset_id, **body})
    assert r.status_code == 201, r.text
    return r.json()


def visible(q):
    return q.stats()["tasks"]["visible"]


def run_to_completion(db, q, worker, job_id, limit=30):
    for _ in range(limit):
        dispatch(db, q, slots=1)
        worker.process_sqs(q, wait_seconds=0)
        if worker_status(db, job_id) == "completed":
            return True
    return False


def worker_status(db, job_id):
    from rendergrid.models import Job
    db.expire_all()
    return db.get(Job, uuid.UUID(job_id)).status


def test_local_mode_has_no_sqs(client):
    qmod.reset_queue()
    assert isinstance(qmod.get_queue(), qmod.LocalTaskQueue)
    body = client.get("/api/v1/queue/status").json()
    assert body["mode"] == "local" and any(r["aspect"] == "Duplicates" for r in body["semantics"])
    assert client.get("/api/v1/queue/dlq").status_code == 409


def test_dispatcher_sends_next_in_line_only(client, db, sqs_mode, sample_video):
    a = upload(client, sample_video)
    create(client, a["id"], priority="low")
    high = create(client, a["id"], priority="high", strategy="segmented", segment_seconds=2, mode="turbo")
    sent = dispatch(db, sqs_mode, slots=1)            # 1 free slot + 1 lookahead
    assert len(sent) == 2 and visible(sqs_mode) == 2
    tasks = {str(t.id): t for t in db.scalars(select(Task).where(Task.id.in_([uuid.UUID(x) for x in sent])))}
    assert {str(t.job_id) for t in tasks.values()} == {high["id"]}  # SQS has no priority: we only send the top
    assert dispatch(db, sqs_mode, slots=1) == [] and in_flight(db) == 2  # no backlog is pushed into SQS


def test_dispatcher_respects_job_caps(client, db, sqs_mode, sample_video):
    a = upload(client, sample_video)
    eco = create(client, a["id"], strategy="segmented", segment_seconds=2, mode="economy")
    sent = dispatch(db, sqs_mode, slots=3)
    assert len(sent) == 1  # economy: one task of this job in flight at a time
    assert str(db.get(Task, uuid.UUID(sent[0])).job_id) == eco["id"]


def test_end_to_end_through_sqs(client, db, sqs_mode, sample_video):
    a = upload(client, sample_video)
    job = create(client, a["id"], strategy="segmented", segment_seconds=2, mode="turbo")
    assert run_to_completion(db, sqs_mode, Worker(worker_id="w-sqs"), job["id"])
    out = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert out["output_asset"]["video_frames"] == 75
    assert visible(sqs_mode) == 0 and sqs_mode.stats()["tasks"]["in_flight"] == 0  # every message acknowledged


def test_duplicate_delivery_is_harmless(client, db, sqs_mode, sample_video):
    a = upload(client, sample_video)
    job = create(client, a["id"])
    t = db.scalars(select(Task).where(Task.job_id == uuid.UUID(job["id"]))).one()
    sqs_mode.send(t.id, t.job_id, 1)
    sqs_mode.send(t.id, t.job_id, 1)          # SQS Standard may deliver a message more than once
    w = Worker(worker_id="w")
    results = [w.process_sqs(sqs_mode, wait_seconds=0) for _ in range(2)]
    assert sorted(results) == ["completed", "duplicate"]
    db.refresh(t)
    assert t.attempts == 1 and visible(sqs_mode) == 0


def test_not_ready_message_is_acked_and_redispatched(client, db, sqs_mode, sample_video):
    a = upload(client, sample_video)
    job = create(client, a["id"])
    assert len(dispatch(db, sqs_mode, slots=1)) == 1
    client.post(f"/api/v1/jobs/{job['id']}/pause")
    w = Worker(worker_id="w")
    assert w.process_sqs(sqs_mode, wait_seconds=0) == "not_ready"
    assert visible(sqs_mode) == 0 and in_flight(db) == 0        # message gone, task still queued in Postgres
    assert dispatch(db, sqs_mode, slots=1) == []                 # paused jobs are not dispatched
    client.post(f"/api/v1/jobs/{job['id']}/resume")
    assert run_to_completion(db, sqs_mode, w, job["id"])


def test_crash_without_ack_redelivers_after_visibility_timeout(client, db, sqs_mode, sample_video):
    a = upload(client, sample_video)
    job = create(client, a["id"])
    dispatch(db, sqs_mode, slots=1)
    first = sqs_mode.receive(wait_seconds=0)                     # a worker takes the message …
    assert svc.claim(db, first.task_id, "dead-worker") is not None  # … claims the task, then dies
    assert sqs_mode.receive(wait_seconds=0) is None              # invisible while "in flight"
    db.execute(update(Task).where(Task.id == first.task_id).values(lease_expires_at=svc.now() - timedelta(seconds=1)))
    db.commit()
    svc.reap(db, get_redis())
    time.sleep(2.5)                                               # visibility timeout passes
    w = Worker(worker_id="survivor")
    db.execute(update(Task).where(Task.id == first.task_id).values(available_at=svc.now()))
    db.commit()
    again = sqs_mode.receive(wait_seconds=0)
    assert again.task_id == first.task_id and again.receive_count == 2  # SQS redelivered it
    sqs_mode.release(again.receipt, 0)
    assert run_to_completion(db, sqs_mode, w, job["id"])
    t = db.get(Task, first.task_id)
    db.refresh(t)
    assert t.attempts == 2


def test_poison_message_reaches_dlq_then_redrive_and_delete(client, sqs_mode):
    w = Worker(worker_id="w")
    sqs_mode.send_poison_test()
    labels = [w.process_sqs(sqs_mode, wait_seconds=0) for _ in range(4)]
    assert labels[:3] == ["poison"] * 3 and labels[3] == "empty"  # 4th receive: SQS moved it to the DLQ
    dead = client.get("/api/v1/queue/dlq").json()["messages"]
    assert len(dead) == 1 and dead[0]["valid_task"] is False and dead[0]["receive_count"] >= 0
    r = client.post(f"/api/v1/queue/dlq/{dead[0]['message_id']}/redrive").json()
    assert r["new_message_id"] and visible(sqs_mode) == 1 and client.get("/api/v1/queue/dlq").json()["messages"] == []
    for _ in range(4):
        w.process_sqs(sqs_mode, wait_seconds=0)
    dead = client.get("/api/v1/queue/dlq").json()["messages"]
    assert client.post(f"/api/v1/queue/dlq/{dead[0]['message_id']}/delete").json()["deleted"]
    assert client.get("/api/v1/queue/dlq").json()["messages"] == []


def test_busy_worker_extends_visibility(sqs_mode, monkeypatch):
    calls = []
    monkeypatch.setattr(sqs_mode, "extend", lambda receipt, seconds=None: calls.append(receipt))
    w = Worker(worker_id="w")
    w.current_receipt, w._last_extend = "rh-1", 0.0
    w._extend_visibility()
    w._extend_visibility()  # second call within the interval: no extra request
    assert calls == ["rh-1"]


def test_status_and_round_trip(client, sqs_mode, monkeypatch):
    from rendergrid.api.routes import queue as qroute
    monkeypatch.setattr(qroute, "_stats_cache", None)
    body = client.get("/api/v1/queue/status").json()
    assert body["mode"] == "sqs" and body["queues"]["tasks"]["max_receive_count"] == 3
    rt = client.post("/api/v1/queue/diagnostics/round-trip").json()
    assert rt["ok"] and rt["queue"] == "t-dlq"
    counts = client.get("/api/v1/queue/status").json()["requests_per_day"]
    today = list(counts.values())[-1]
    assert today["SendMessage"] >= 1 and today["GetQueueAttributes"] >= 1


def test_worker_template_by_dispatch_mode(monkeypatch):
    from rendergrid.orchestration.docker_api import worker_template

    s = get_settings()
    monkeypatch.setenv("RG_AWS_BROKER_TOKEN", "app-secret")
    monkeypatch.setenv("RG_AWS_WORKER_BROKER_TOKEN", "worker-secret")
    monkeypatch.setenv("RG_SQS_TASK_QUEUE_URL", "https://sqs.example/q")
    monkeypatch.setattr(s, "queue_mode", "local")
    t = worker_template("a")
    assert list(t["NetworkingConfig"]["EndpointsConfig"]) == ["rendergrid_rg-data"]
    assert "secret" not in "\n".join(t["Env"]) and "sqs.example" not in "\n".join(t["Env"])
    monkeypatch.setattr(s, "queue_mode", "sqs")
    t = worker_template("b")
    env = "\n".join(t["Env"])
    assert set(t["NetworkingConfig"]["EndpointsConfig"]) == {"rendergrid_rg-data", "rendergrid_rg-cloud", "rendergrid_rg-edge"}
    assert "RG_AWS_BROKER_TOKEN=worker-secret" in env and "app-secret" not in env
    assert t["Labels"]["com.rendergrid.dispatch"] == "sqs"


def test_queue_stats_are_cached(client, sqs_mode, monkeypatch):
    from rendergrid.api.routes import queue as qroute
    monkeypatch.setattr(qroute, "_stats_cache", None)
    calls = []
    real = sqs_mode.stats
    monkeypatch.setattr(sqs_mode, "stats", lambda: calls.append(1) or real())
    for _ in range(3):
        client.get("/api/v1/queue/status")
    assert len(calls) == 1  # one SQS refresh per 15 s however often the page polls
