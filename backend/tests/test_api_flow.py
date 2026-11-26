"""End-to-end flow through the real API, Postgres, Redis and FFmpeg.
The worker's `process` is invoked in-process instead of a separate container."""

import hashlib
import subprocess
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.models import Job
from rendergrid.services import jobs as job_svc
from rendergrid.worker import Worker


def upload(client, path, name="clip.mp4"):
    with path.open("rb") as f:
        return client.post("/api/v1/media", files={"file": (name, f, "video/mp4")})


def test_health(client):
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["checks"] == {"database": "ok", "redis": "ok"}


def test_upload_extracts_metadata_and_checksum(client, sample_video):
    resp = upload(client, sample_video, name="../../evil name.mp4")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["sha256"] == hashlib.sha256(sample_video.read_bytes()).hexdigest()
    assert body["size_bytes"] == sample_video.stat().st_size
    assert body["width"] == 640 and body["height"] == 360
    assert body["original_filename"] == "evil name.mp4"  # basename only
    assert client.get("/api/v1/media").json()[0]["id"] == body["id"]


def test_upload_rejects_bad_extension(client, tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text("hello")
    with p.open("rb") as f:
        resp = client.post("/api/v1/media", files={"file": ("notes.txt", f, "text/plain")})
    assert resp.status_code == 415


def test_upload_rejects_non_video_content(client, tmp_path):
    p = tmp_path / "fake.mp4"
    p.write_bytes(b"not really a video" * 100)
    uploads = get_settings().media_root / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    before = set(uploads.iterdir())
    resp = upload(client, p)
    assert resp.status_code == 422
    # nothing left behind on disk
    assert set(uploads.iterdir()) == before


def test_upload_enforces_size_limit(client, sample_video, monkeypatch):
    monkeypatch.setattr(type(get_settings()), "max_upload_bytes", property(lambda self: 10_000))
    resp = upload(client, sample_video)
    assert resp.status_code == 413


def test_job_params_validated(client, sample_video):
    asset = upload(client, sample_video).json()
    resp = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"], "params": {"crf": 5}})
    assert resp.status_code == 422
    resp = client.post("/api/v1/jobs", json={"input_asset_id": str(uuid.uuid4())})
    assert resp.status_code == 422


def test_full_compression_flow(client, sample_video, tmp_path):
    asset = upload(client, sample_video).json()
    resp = client.post("/api/v1/jobs", json={
        "input_asset_id": asset["id"], "params": {"crf": 30, "preset": "veryfast", "max_height": 240},
    })
    assert resp.status_code == 201, resp.text
    job = resp.json()
    assert job["status"] == "queued"
    assert queue.queue_length(queue.get_redis()) == 1

    worker = Worker(worker_id="test-worker")
    assert worker.process(uuid.UUID(job["id"])) == "completed"

    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed"
    assert detail["progress"] == 1.0
    assert detail["attempts"] == 1
    assert [e["kind"] for e in detail["events"]] == ["created", "claimed", "ffmpeg_started", "completed"]
    out = detail["output_asset"]
    assert out["height"] == 240 and out["video_codec"] == "h264"
    assert out["size_bytes"] < asset["size_bytes"]

    # Download the real output and verify it.
    dl = client.get(f"/api/v1/media/{out['id']}/content", params={"download": True})
    assert dl.status_code == 200
    assert "attachment" in dl.headers["content-disposition"]
    assert hashlib.sha256(dl.content).hexdigest() == out["sha256"]
    path = tmp_path / "downloaded.mp4"
    path.write_bytes(dl.content)
    subprocess.run(["ffprobe", "-v", "error", str(path)], check=True)

    # Range requests (used by the browser video player).
    part = client.get(f"/api/v1/media/{out['id']}/content", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206
    assert len(part.content) == 100

    log = client.get(f"/api/v1/jobs/{job['id']}/log")
    assert log.status_code == 200 and "Output #0" in log.text

    ov = client.get("/api/v1/system/overview").json()
    assert ov["jobs"]["completed"] == 1
    assert ov["recent_completions"][0]["output_bytes"] == out["size_bytes"]


def test_duplicate_dispatch_is_idempotent(client, sample_video):
    asset = upload(client, sample_video).json()
    job = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"],
                                            "params": {"max_height": 240}}).json()
    w = Worker(worker_id="w1")
    assert w.process(uuid.UUID(job["id"])) == "completed"
    # A duplicate queue delivery must not re-run a finished job.
    assert w.process(uuid.UUID(job["id"])) is None


def test_cancel_queued_job(client, sample_video):
    asset = upload(client, sample_video).json()
    job = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"]}).json()
    resp = client.post(f"/api/v1/jobs/{job['id']}/cancel")
    assert resp.json()["status"] == "cancelled"
    assert Worker(worker_id="w").process(uuid.UUID(job["id"])) is None


def test_reaper_requeues_expired_lease_then_fails_after_max_attempts(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job_id = uuid.UUID(client.post("/api/v1/jobs", json={"input_asset_id": asset["id"]}).json()["id"])
    r = queue.get_redis()
    r.delete(queue.MEDIA_QUEUE)

    # Simulate a worker that claimed the job and then died.
    assert job_svc.claim(db, job_id, "dead-worker") is not None
    db.execute(update(Job).where(Job.id == job_id)
               .values(lease_expires_at=job_svc.now() - timedelta(seconds=1)))
    db.commit()
    result = job_svc.reap(db, r)
    assert result["requeued"] == [str(job_id)]
    db.expire_all()
    job = db.get(Job, job_id)
    assert job.status == "queued" and job.worker_id is None
    assert queue.is_queued(r, str(job_id))

    # The dead worker's late completion write is rejected (fencing).
    assert job_svc.finish(db, job_id, "dead-worker", "completed") is False

    # Exhaust attempts.
    db.execute(update(Job).where(Job.id == job_id).values(attempts=job.max_attempts - 1))
    db.commit()
    assert job_svc.claim(db, job_id, "dead-again") is not None
    db.execute(update(Job).where(Job.id == job_id)
               .values(lease_expires_at=job_svc.now() - timedelta(seconds=1)))
    db.commit()
    assert job_svc.reap(db, r)["failed"] == [str(job_id)]
    db.expire_all()
    assert db.get(Job, job_id).status == "failed"


def test_delete_upload_removes_jobs_and_files(client, sample_video):
    asset = upload(client, sample_video).json()
    job = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"],
                                            "params": {"max_height": 240}}).json()
    # Active job blocks deletion.
    assert client.delete(f"/api/v1/media/{asset['id']}").status_code == 409
    Worker(worker_id="w").process(uuid.UUID(job["id"]))
    assert client.delete(f"/api/v1/media/{asset['id']}").status_code == 204
    assert client.get(f"/api/v1/jobs/{job['id']}").status_code == 404
    root = get_settings().media_root
    assert not (root / "uploads" / asset["id"]).exists()
    assert not (root / "jobs" / job["id"]).exists()


@pytest.mark.parametrize("bad", ["not-a-uuid", "../../etc"])
def test_invalid_ids_rejected(client, bad):
    assert client.get(f"/api/v1/media/{bad}").status_code in (404, 422)
