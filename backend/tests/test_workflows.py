"""Workflow validation, cross-checking, execution and failure handling (no AI needed)."""

import uuid

from conftest import make_video
from rendergrid.config import get_settings
from rendergrid.models import MediaAsset
from rendergrid.services import workflows as wf
from rendergrid.worker import Worker


def upload(client, path, name="clip.mp4"):
    with path.open("rb") as f:
        return client.post("/api/v1/media", files={"file": (name, f, "video/mp4")}).json()


def W(*steps, mode="balanced"):
    return wf.WorkflowIn.model_validate({"name": "t", "mode": mode, "steps": list(steps)})


def S(id, op, input="source", **params):
    return {"id": id, "op": op, "input": input, "params": params}


def asset(db, a):
    return db.get(MediaAsset, uuid.UUID(a["id"]))


def msgs(v):
    return " | ".join(e.message for e in v.errors)


def test_valid_chain_flows_types_and_durations(client, db, sample_video):
    a = asset(db, upload(client, sample_video))
    v = wf.validate(W(S("s1", "trim", start_s=0.5, end_s=2.5), S("s2", "compress", "s1", max_height=240),
                      S("s3", "extract_audio", "s2"), S("s4", "thumbnail", "s1", at_s=1)), a)
    assert v.valid, msgs(v)
    assert v.order == ["s1", "s2", "s3", "s4"] or v.order.index("s1") < v.order.index("s2") < v.order.index("s3")
    assert v.media["s1"]["duration_s"] == 2.0 and v.media["s2"]["height"] == 240
    assert v.media["s3"]["kind"] == "audio" and v.media["s4"]["kind"] == "image"


def test_cycles_bad_refs_and_duplicates(client, db, sample_video):
    a = asset(db, upload(client, sample_video))
    assert "Circular" in msgs(wf.validate(W(S("a", "compress", "b"), S("b", "compress", "a")), a))
    assert "own output" in msgs(wf.validate(W(S("a", "compress", "a")), a))
    assert "not a step" in msgs(wf.validate(W(S("a", "compress", "zz")), a))
    assert "unique" in msgs(wf.validate(W(S("a", "compress"), S("a", "trim", end_s=1)), a))


def test_type_and_range_errors(client, db, sample_video, tmp_path):
    a = asset(db, upload(client, sample_video))
    assert "needs a video input" in msgs(wf.validate(W(S("s1", "extract_audio"), S("s2", "thumbnail", "s1", at_s=1)), a))
    assert "beyond" in msgs(wf.validate(W(S("s1", "trim", start_s=5, end_s=8)), a))
    assert "beyond" in msgs(wf.validate(W(S("s1", "trim", end_s=2), S("s2", "thumbnail", "s1", at_s=2.5)), a))
    assert "Invalid compress parameters" in msgs(wf.validate(W(S("s1", "compress", crf=99)), a))
    silent = asset(db, upload(client, make_video(tmp_path / "s.mp4", seconds=2, audio=False)))
    assert "no audio" in msgs(wf.validate(W(S("s1", "extract_audio")), silent))


def test_unsupported_operations_are_reported_not_faked(client, db, sample_video):
    a = asset(db, upload(client, sample_video))
    w = wf.WorkflowIn.model_validate({"steps": [
        {"id": "s1", "op": "unsupported", "requested": "add a watermark", "params": {}},
        {"id": "s2", "op": "compress", "input": "s1", "params": {}}]})
    v = wf.validate(w, a)
    assert "Watermarking is planned but not implemented" in msgs(v) and "produces no usable output" in msgs(v)


def test_cross_check_catches_misread_requests(client, db, sample_video):
    w = W(S("s1", "compress", crf=30), S("s2", "thumbnail", "s1", at_s=1))
    warnings = " | ".join(i.message for i in wf.cross_check(
        w, "Convert this video to 720p, compress it, translate it and generate subtitles using minimum computing resources"))
    assert "720p" in warnings                     # resize missing
    assert "thumbnail" in warnings                # thumbnail nobody asked for
    assert "no subtitles step" in warnings        # subtitles (supported since Phase 6) left out
    assert "Translating speech" in warnings       # translation (still unsupported) silently dropped
    assert "minimum resources" in warnings        # mode not economy


def test_validate_endpoint_returns_estimate_only_when_valid(client, sample_video):
    a = upload(client, sample_video)
    good = client.post("/api/v1/workflows/validate", json={"input_asset_id": a["id"], "workflow": {
        "name": "x", "steps": [S("s1", "compress", max_height=240)]}}).json()
    assert good["validation"]["valid"] and good["estimate"]["steps"][0]["op"] == "compress"
    bad = client.post("/api/v1/workflows/validate", json={"input_asset_id": a["id"], "workflow": {
        "name": "x", "steps": [S("s1", "trim", start_s=9, end_s=10)]}}).json()
    assert not bad["validation"]["valid"] and bad["estimate"] is None


def test_run_executes_chained_steps_and_collects_outputs(client, sample_video):
    a = upload(client, sample_video)
    body = {"input_asset_id": a["id"], "origin": "manual", "workflow": {"name": "chain", "mode": "economy", "steps": [
        S("cut", "trim", start_s=0.5, end_s=2.5), S("small", "compress", "cut", max_height=240, crf=32),
        S("snd", "extract_audio", format="mp3"), S("pic", "thumbnail", "cut", at_s=1, width=320)]}}
    run = client.post("/api/v1/workflows", json=body)
    assert run.status_code == 201, run.text
    run = run.json()
    started = {s["step_id"]: s["status"] for s in run["steps"]}
    assert started["cut"] == "running" and started["snd"] == "running" and started["small"] == "waiting"
    Worker(worker_id="w").drain()
    done = client.get(f"/api/v1/workflows/{run['id']}").json()
    assert done["status"] == "completed", done["error"]
    out = {s["step_id"]: s["output"] for s in done["steps"]}
    assert out["small"]["height"] == 240 and abs(out["small"]["duration_s"] - 2.0) < 0.15
    assert out["snd"]["content_type"] == "audio/mpeg"
    assert out["pic"]["content_type"] == "image/jpeg" and out["pic"]["width"] == 320
    jobs = client.get("/api/v1/jobs").json()
    small_job = next(j for j in jobs if j["output_asset_id"] == out["small"]["id"])
    assert small_job["input_asset_id"] == out["cut"]["id"]  # chained on the trimmed clip
    # Deleting the source removes the whole chain, including files of downstream jobs.
    assert client.delete(f"/api/v1/media/{a['id']}").status_code == 204
    root = get_settings().media_root / "jobs"
    assert all(not (root / j["id"]).exists() for j in jobs)


def test_invalid_workflow_cannot_run(client, sample_video):
    a = upload(client, sample_video)
    r = client.post("/api/v1/workflows", json={"input_asset_id": a["id"], "workflow": {
        "steps": [{"id": "s1", "op": "unsupported", "requested": "add a watermark", "params": {}}]}})
    assert r.status_code == 422 and "Watermark" in str(r.json())


def test_failed_step_fails_run_and_stops_dependants(client, sample_video, monkeypatch):
    a = upload(client, sample_video)
    from rendergrid.media import ffmpeg as ff

    real = ff.run_ffmpeg

    def broken_trim(cmd, **kw):
        if "-t" in cmd and "-ss" in cmd and "libx264" in cmd and "-frames:v" not in cmd:
            raise ff.FFmpegError("ffmpeg exited with code 1: Invalid data found", returncode=1)
        return real(cmd, **kw)

    monkeypatch.setattr(ff, "run_ffmpeg", broken_trim)
    run = client.post("/api/v1/workflows", json={"input_asset_id": a["id"], "workflow": {"steps": [
        S("cut", "trim", end_s=2), S("small", "compress", "cut")]}}).json()
    Worker(worker_id="w").drain()
    done = client.get(f"/api/v1/workflows/{run['id']}").json()
    assert done["status"] == "failed" and "cut" in done["error"]
    assert {s["step_id"]: s["status"] for s in done["steps"]} == {"cut": "failed", "small": "cancelled"}


def test_cancel_run(client, sample_video):
    a = upload(client, sample_video)
    run = client.post("/api/v1/workflows", json={"input_asset_id": a["id"], "workflow": {"steps": [
        S("s1", "compress"), S("s2", "thumbnail", "s1", at_s=1)]}}).json()
    done = client.post(f"/api/v1/workflows/{run['id']}/cancel").json()
    assert done["status"] == "cancelled" and all(s["status"] == "cancelled" for s in done["steps"])
    assert Worker(worker_id="w").drain() == 0
