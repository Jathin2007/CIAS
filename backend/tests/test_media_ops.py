"""Phase 4 media operations as jobs: trim, extract_audio, thumbnail."""

import uuid

import pytest

from conftest import make_video
from rendergrid.config import get_settings
from rendergrid.media.probe import count_video_frames, probe
from rendergrid.worker import Worker


def upload(client, path, name="clip.mp4"):
    with path.open("rb") as f:
        r = client.post("/api/v1/media", files={"file": (name, f, "video/mp4")})
    assert r.status_code == 201, r.text
    return r.json()


def run_job(client, asset_id, type_, params, expect=201):
    r = client.post("/api/v1/jobs", json={"type": type_, "input_asset_id": asset_id, "params": params})
    assert r.status_code == expect, r.text
    if expect != 201:
        return r.json()
    Worker(worker_id="w").drain()
    return client.get(f"/api/v1/jobs/{r.json()['id']}").json()


def out_path(job):
    return get_settings().media_root / f"jobs/{job['id']}" / job["tasks"][0]["output_bytes"].__class__.__name__


def test_trim_is_frame_accurate(client, sample_video):
    a = upload(client, sample_video)
    job = run_job(client, a["id"], "trim", {"start_s": 1.0, "end_s": 2.5})
    assert job["status"] == "completed", job["error"]
    out = job["output_asset"]
    assert out["duration_s"] == pytest.approx(1.5, abs=0.1)
    assert out["content_type"] == "video/mp4"
    path = get_settings().media_root / f"jobs/{job['id']}/output.mp4"
    assert count_video_frames(path) == pytest.approx(37, abs=1)  # 1.5 s × 25 fps


@pytest.mark.parametrize("fmt,ctype,codec", [("m4a", "audio/mp4", "aac"), ("mp3", "audio/mpeg", "mp3")])
def test_extract_audio(client, sample_video, fmt, ctype, codec):
    a = upload(client, sample_video)
    job = run_job(client, a["id"], "extract_audio", {"format": fmt, "bitrate_k": 96})
    assert job["status"] == "completed", job["error"]
    out = job["output_asset"]
    assert out["content_type"] == ctype and out["audio_codec"] == codec and out["video_codec"] is None
    assert out["duration_s"] == pytest.approx(3.0, abs=0.2)
    dl = client.get(f"/api/v1/media/{out['id']}/content", params={"download": True})
    assert dl.headers["content-disposition"].endswith(f'.{fmt}"')


def test_thumbnail_is_a_jpeg_never_upscaled(client, sample_video):
    a = upload(client, sample_video)  # 640x360
    job = run_job(client, a["id"], "thumbnail", {"at_s": 1.5, "width": 1280})
    assert job["status"] == "completed", job["error"]
    out = job["output_asset"]
    assert out["content_type"] == "image/jpeg" and out["width"] == 640 and out["duration_s"] is None
    info = probe(get_settings().media_root / f"jobs/{job['id']}/output.jpg")
    assert info.video_codec == "mjpeg"


def test_operations_reject_impossible_inputs(client, sample_video, tmp_path):
    a = upload(client, sample_video)
    assert "beyond" in run_job(client, a["id"], "trim", {"start_s": 10, "end_s": 12}, expect=422)["detail"]
    assert "beyond" in run_job(client, a["id"], "thumbnail", {"at_s": 9}, expect=422)["detail"]
    run_job(client, a["id"], "trim", {"start_s": 2, "end_s": 2.2}, expect=422)          # < 0.5 s
    run_job(client, a["id"], "extract_audio", {"format": "wav"}, expect=422)              # not allowlisted
    run_job(client, a["id"], "thumbnail", {"at_s": 1, "width": 999}, expect=422)
    run_job(client, a["id"], "trim", {"start_s": 0, "end_s": 1, "evil": "; rm -rf /"}, expect=422)
    r = client.post("/api/v1/jobs", json={"type": "trim", "input_asset_id": a["id"], "strategy": "segmented",
                                          "params": {"start_s": 0, "end_s": 1}})
    assert r.status_code == 422
    silent = upload(client, make_video(tmp_path / "silent.mp4", seconds=2, audio=False))
    assert "no audio" in run_job(client, silent["id"], "extract_audio", {}, expect=422)["detail"]


def test_outputs_can_feed_further_jobs_but_audio_cannot_be_trimmed(client, sample_video):
    a = upload(client, sample_video)
    audio = run_job(client, a["id"], "extract_audio", {})["output_asset"]
    assert "needs a video input" in run_job(client, audio["id"], "trim", {"start_s": 0, "end_s": 1}, expect=422)["detail"]
    clip = run_job(client, a["id"], "trim", {"start_s": 0, "end_s": 2})["output_asset"]
    thumb = run_job(client, clip["id"], "thumbnail", {"at_s": 0.5, "width": 320})
    assert thumb["status"] == "completed" and thumb["output_asset"]["width"] == 320
    assert uuid.UUID(thumb["input_asset_id"]) == uuid.UUID(clip["id"])
