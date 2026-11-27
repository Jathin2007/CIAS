"""End-to-end flows through the real API, Postgres, Redis and FFmpeg.
Workers run in-process (`Worker.process` / `Worker.drain`) instead of separate containers."""

import hashlib
import subprocess
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.media.probe import count_video_frames
from rendergrid.models import Task
from rendergrid.services import jobs as svc
from rendergrid.worker import Worker

from conftest import make_video


def upload(client, path, name="clip.mp4"):
    with path.open("rb") as f:
        return client.post("/api/v1/media", files={"file": (name, f, "video/mp4")})


def create(client, asset_id, **body):
    body.setdefault("params", {"crf": 30, "max_height": 240})
    resp = client.post("/api/v1/jobs", json={"input_asset_id": asset_id, **body})
    assert resp.status_code == 201, resp.text
    return resp.json()


def tasks_of(db, job_id):
    db.expire_all()
    return list(db.scalars(select(Task).where(Task.job_id == uuid.UUID(job_id)).order_by(Task.kind, Task.seq)))


def expire_lease(db, task_id):
    db.execute(update(Task).where(Task.id == task_id)
               .values(lease_expires_at=svc.now() - timedelta(seconds=1)))
    db.commit()


def make_due(db, job_id):
    db.execute(update(Task).where(Task.job_id == uuid.UUID(job_id)).values(available_at=svc.now()))
    db.commit()


# ---- uploads ---------------------------------------------------------------------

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
    assert set(uploads.iterdir()) == before  # nothing left behind on disk


def test_upload_enforces_size_limit(client, sample_video, monkeypatch):
    monkeypatch.setattr(type(get_settings()), "max_upload_bytes", property(lambda self: 10_000))
    assert upload(client, sample_video).status_code == 413


def test_job_params_validated(client, sample_video):
    asset = upload(client, sample_video).json()
    resp = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"], "params": {"crf": 5}})
    assert resp.status_code == 422
    resp = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"], "strategy": "segmented",
                                             "segment_seconds": 1})
    assert resp.status_code == 422
    resp = client.post("/api/v1/jobs", json={"input_asset_id": str(uuid.uuid4())})
    assert resp.status_code == 422


# ---- single strategy -----------------------------------------------------------------

def test_single_strategy_flow(client, sample_video, tmp_path):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], params={"crf": 30, "preset": "veryfast", "max_height": 240})
    assert job["status"] == "queued" and job["strategy"] == "single"
    assert job["task_counts"]["queued"] == 1
    assert job["mode"] == "balanced" and job["max_parallel"] == 2

    assert Worker(worker_id="test-worker").drain() == 1

    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed" and detail["progress"] == 1.0
    assert [t["kind"] for t in detail["tasks"]] == ["transcode"]
    assert detail["tasks"][0]["attempts"] == 1 and detail["workers"] == ["test-worker"]
    out = detail["output_asset"]
    assert out["height"] == 240 and out["size_bytes"] < asset["size_bytes"]

    dl = client.get(f"/api/v1/media/{out['id']}/content", params={"download": True})
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert hashlib.sha256(dl.content).hexdigest() == out["sha256"]
    path = tmp_path / "downloaded.mp4"
    path.write_bytes(dl.content)
    subprocess.run(["ffprobe", "-v", "error", str(path)], check=True)
    part = client.get(f"/api/v1/media/{out['id']}/content", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    assert "Output #0" in client.get(f"/api/v1/jobs/{job['id']}/log").text

    ov = client.get("/api/v1/system/overview").json()
    assert ov["jobs"]["completed"] == 1 and ov["tasks"]["completed"] == 1
    assert ov["recent_completions"][0]["output_bytes"] == out["size_bytes"]


# ---- segmented strategy -------------------------------------------------------------

def test_segmented_flow_is_frame_exact_with_audio(client, db, sample_video):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    # 75 frames @25fps, 50-frame segments → 2 segments + audio + assemble
    assert job["total_frames"] == 75 and job["task_counts"]["total"] == 4
    assert job["task_counts"]["pending"] == 1  # assembly waits for its dependencies

    # Two "workers" share the queue, as two containers would.
    w1, w2 = Worker(worker_id="w-one"), Worker(worker_id="w-two")
    assert w1.process_next() == "completed"
    assert w2.process_next() == "completed"
    assert w1.drain() == 2  # remaining segment/audio, then the assembly it unlocked

    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed", detail["error"]
    assert detail["progress"] == 1.0
    assert set(detail["workers"]) == {"w-one", "w-two"}
    segs = [t for t in detail["tasks"] if t["kind"] == "video_segment"]
    assert [t["output_frames"] for t in segs] == [50, 25]
    out = detail["output_asset"]
    assert out["video_frames"] == 75 and out["audio_codec"] == "aac" and out["height"] == 240
    assert out["duration_s"] == pytest.approx(3.0, abs=0.1)
    path = get_settings().media_root / f"jobs/{job['id']}/output.mp4"
    assert count_video_frames(path) == 75
    # Intermediate files are removed after a verified assembly.
    assert sorted(p.name for p in path.parent.iterdir()) == ["ffmpeg.log", "output.mp4"]


def test_segmented_without_audio(client, tmp_path):
    asset = upload(client, make_video(tmp_path / "silent.mp4", seconds=2, audio=False)).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    assert job["task_counts"]["total"] == 2  # one segment + assembly, no audio task
    Worker(worker_id="w").drain()
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed"
    assert detail["output_asset"]["audio_codec"] is None and detail["output_asset"]["video_frames"] == 50


def test_duplicate_dispatch_is_idempotent(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    seg = next(t for t in tasks_of(db, job["id"]) if t.kind == "video_segment")
    w = Worker(worker_id="w1")
    assert w.process(seg.id) == "completed"
    assert w.process(seg.id) is None  # a duplicate delivery never re-runs finished work
    db.refresh(seg)
    assert seg.attempts == 1


# ---- failures, retries, dead-letter, checkpoints ---------------------------------------

def test_lease_expiry_requeues_and_checkpoint_keeps_finished_segments(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    r = queue.get_redis()
    by_kind = {(t.kind, t.seq): t for t in tasks_of(db, job["id"])}
    seg0, seg1 = by_kind[("video_segment", 0)], by_kind[("video_segment", 1)]

    assert Worker(worker_id="survivor").process(seg0.id) == "completed"

    # A worker claims segment 1 and dies (no completion, lease stops being renewed).
    assert svc.claim(db, seg1.id, "dead-worker") is not None
    expire_lease(db, seg1.id)
    result = svc.reap(db, r)
    assert result["requeued"] == [str(seg1.id)]
    t = db.get(Task, seg1.id)
    db.refresh(t)
    assert t.status == "queued" and t.attempts == 1 and t.worker_id is None
    assert "dead-worker" in t.error

    # The dead worker's late completion is rejected (fencing).
    assert not svc.complete_task(db, r, t, "dead-worker", output_path=None, output_bytes=None)

    make_due(db, job["id"])  # skip the retry backoff
    Worker(worker_id="replacement").drain()
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed"
    tasks = {(x["kind"], x["seq"]): x for x in detail["tasks"]}
    assert tasks[("video_segment", 0)]["attempts"] == 1   # checkpoint: not re-run
    assert tasks[("video_segment", 1)]["attempts"] == 2
    assert any(e["kind"] == "task_requeued" for e in detail["events"])


def test_retries_exhausted_dead_letter_then_retry_job_from_checkpoint(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    r = queue.get_redis()
    tasks = {(t.kind, t.seq): t for t in tasks_of(db, job["id"])}
    Worker(worker_id="w").process(tasks[("video_segment", 0)].id)

    victim = tasks[("video_segment", 1)]
    for attempt in range(victim.max_attempts):
        make_due(db, job["id"])
        assert svc.claim(db, victim.id, f"crashy-{attempt}") is not None
        expire_lease(db, victim.id)
        svc.reap(db, r)
    db.expire_all()
    assert db.get(Task, victim.id).status == "dead"
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "failed" and "Segment 1" in detail["error"]
    dead = client.get("/api/v1/tasks/dead").json()
    assert [d["id"] for d in dead] == [str(victim.id)]

    # Retry resumes from the checkpoint: segment 0 is reused, not re-encoded.
    resp = client.post(f"/api/v1/jobs/{job['id']}/retry")
    assert resp.status_code == 200, resp.text
    assert client.post(f"/api/v1/jobs/{job['id']}/retry").status_code == 409
    Worker(worker_id="w2").drain()
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed"
    seg0 = next(t for t in detail["tasks"] if t["kind"] == "video_segment" and t["seq"] == 0)
    assert seg0["attempts"] == 1 and seg0["worker_id"] == "w"
    assert client.get("/api/v1/tasks/dead").json() == []


def test_deterministic_ffmpeg_failure_is_dead_lettered_without_retry(client, sample_video, db, monkeypatch):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"])
    from rendergrid.media import ffmpeg as ff

    def broken(*a, **k):
        raise ff.FFmpegError("ffmpeg exited with code 1: invalid option", returncode=1)

    monkeypatch.setattr(ff, "run_ffmpeg", broken)
    assert Worker(worker_id="w").drain() == 1
    t = tasks_of(db, job["id"])[0]
    assert t.status == "dead" and t.attempts == 1
    assert client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "failed"


def test_transient_failure_retries_with_backoff(client, sample_video, db, monkeypatch):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"])
    from rendergrid.media import ffmpeg as ff

    real = ff.run_ffmpeg
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ff.FFmpegError("killed by signal 9", returncode=-9)
        return real(*a, **k)

    monkeypatch.setattr(ff, "run_ffmpeg", flaky)
    w = Worker(worker_id="w")
    w.drain()
    t = tasks_of(db, job["id"])[0]
    assert t.status == "queued" and t.attempts == 1 and t.available_at > svc.now()
    make_due(db, job["id"])
    w.drain()
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "completed" and detail["tasks"][0]["attempts"] == 2
    assert any(e["kind"] == "task_retry" for e in detail["events"])


# ---- user actions -----------------------------------------------------------------

def test_pause_and_resume(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    assert client.post(f"/api/v1/jobs/{job['id']}/pause").json()["status"] == "paused"
    assert client.post(f"/api/v1/jobs/{job['id']}/pause").status_code == 409
    w = Worker(worker_id="w")
    assert w.drain() == 0  # nothing is claimable while paused
    assert all(t.status in ("queued", "pending") for t in tasks_of(db, job["id"]))
    assert client.post(f"/api/v1/jobs/{job['id']}/resume").json()["status"] == "running"
    w.drain()
    assert client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "completed"


def test_cancel_closes_all_tasks(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    resp = client.post(f"/api/v1/jobs/{job['id']}/cancel").json()
    assert resp["status"] == "cancelled"
    assert {t["status"] for t in resp["tasks"]} == {"cancelled"}
    assert Worker(worker_id="w").drain() == 0


def test_cancel_stops_a_running_task(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"])
    task = tasks_of(db, job["id"])[0]
    w = Worker(worker_id="w")
    # Cancel as soon as FFmpeg starts reporting progress.
    from rendergrid.media import ffmpeg as ff

    real = ff.run_ffmpeg

    def cancelling(cmd, **kw):
        client.post(f"/api/v1/jobs/{job['id']}/cancel")
        return real(cmd, **{**kw, "poll_interval": 0.05})

    ff_run, ff.run_ffmpeg = ff.run_ffmpeg, cancelling
    try:
        assert w.process(task.id) == "cancelled"
    finally:
        ff.run_ffmpeg = ff_run
    assert tasks_of(db, job["id"])[0].status == "cancelled"


def test_variable_frame_rate_rejected_for_segmentation(client, tmp_path):
    vfr = tmp_path / "vfr.mkv"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=30", "-frames:v", "60", "-vf", "setpts=N*N/900/TB",
                    "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "ultrafast", str(vfr)], check=True)
    asset = upload(client, vfr, name="vfr.mkv").json()
    resp = client.post("/api/v1/jobs", json={"input_asset_id": asset["id"], "strategy": "segmented"})
    assert resp.status_code == 422 and "variable frame rate" in resp.json()["detail"]


def test_delete_upload_removes_jobs_and_files(client, sample_video):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"])
    assert client.delete(f"/api/v1/media/{asset['id']}").status_code == 409  # active job
    Worker(worker_id="w").drain()
    assert client.delete(f"/api/v1/media/{asset['id']}").status_code == 204
    assert client.get(f"/api/v1/jobs/{job['id']}").status_code == 404
    root = get_settings().media_root
    assert not (root / "uploads" / asset["id"]).exists()
    assert not (root / "jobs" / job["id"]).exists()


@pytest.mark.parametrize("bad", ["not-a-uuid", "../../etc"])
def test_invalid_ids_rejected(client, bad):
    assert client.get(f"/api/v1/media/{bad}").status_code in (404, 422)


def test_controller_releases_tasks_of_a_dead_container_immediately(client, sample_video, db):
    asset = upload(client, sample_video).json()
    job = create(client, asset["id"], strategy="segmented", segment_seconds=2)
    seg = next(t for t in tasks_of(db, job["id"]) if t.kind == "video_segment")
    assert svc.claim(db, seg.id, "abcdef123456-x1y2z3") is not None  # lease still valid
    other = next(t for t in tasks_of(db, job["id"]) if t.kind == "audio")
    assert svc.claim(db, other.id, "999999999999-aaaaaa") is not None  # a different, live worker
    out = svc.release_dead_worker(db, queue.get_redis(), "abcdef123456", "died (container exited)")
    assert out["requeued"] == [str(seg.id)]
    db.expire_all()
    assert db.get(Task, seg.id).status == "queued"
    assert db.get(Task, other.id).status == "running"  # untouched
    with pytest.raises(ValueError):
        svc.release_dead_worker(db, queue.get_redis(), "abc", "x")  # too short to be safe
