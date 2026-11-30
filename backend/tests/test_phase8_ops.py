"""Phase 8 media operations, verified on real outputs: probed codecs, measured pixels, served
playlists, detected cuts — not just HTTP status codes."""

import re
import subprocess
import uuid
from pathlib import Path

import pytest

from conftest import new_client
from rendergrid import storage
from rendergrid.media.highlights import retime, score_windows
from rendergrid.media.probe import probe
from rendergrid.models import Analysis, MediaAsset
from rendergrid.worker import Worker

V1 = "/api/v1"


def upload(c, path: Path, name="clip.mp4"):
    with path.open("rb") as f:
        r = c.post(f"{V1}/media", files={"file": (name, f, "video/mp4")})
    assert r.status_code == 201, r.text
    return r.json()


def run(c, asset_id, type_, **params):
    r = c.post(f"{V1}/jobs", json={"type": type_, "input_asset_id": asset_id, "params": params})
    assert r.status_code == 201, r.text
    Worker(worker_id=f"w-{type_}").drain()
    j = c.get(f"{V1}/jobs/{r.json()['id']}").json()
    assert j["status"] == "completed", (type_, j.get("error"), [e["message"] for e in j["events"]][-3:])
    return j


def out_path(db, j) -> Path:
    return storage.resolve(db.get(MediaAsset, uuid.UUID(j["output_asset"]["id"])).stored_path)


@pytest.fixture(scope="session")
def cuts_video(tmp_path_factory) -> Path:
    """6 s with hard cuts at 2 s and 4 s (three different sources) and a tone."""
    out = tmp_path_factory.mktemp("cuts") / "cuts.mp4"
    srcs = ["testsrc2=size=320x240:rate=25:d=2", "smptebars=size=320x240:rate=25:d=2", "rgbtestsrc=size=320x240:rate=25:d=2"]
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for s in srcs:
        args += ["-f", "lavfi", "-t", "2", "-i", s]
    args += ["-f", "lavfi", "-t", "6", "-i", "sine=frequency=440:sample_rate=48000",
             "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]", "-map", "3:a",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)]
    subprocess.run(args, check=True)
    return out


def ssim_region(a: Path, b: Path, crop: str) -> float:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(a), "-i", str(b), "-filter_complex",
                        f"[0:v]crop={crop}[x];[1:v]crop={crop}[y];[x][y]ssim", "-f", "null", "-"],
                       capture_output=True, text=True)
    return float(re.search(r"All:([\d.]+)", r.stderr).group(1))


def test_convert_produces_the_requested_codecs(client, db, sample_video):
    a = upload(client, sample_video)
    for fmt, codec in (("webm", "vp9"), ("mkv", "h264"), ("mov", "h264"), ("mp4_hevc", "hevc"), ("gif", "gif")):
        j = run(client, a["id"], "convert", format=fmt, quality="small", max_height=240)
        info = probe(out_path(db, j))
        assert info.video_codec == codec and info.height <= 240, (fmt, info.video_codec, info.height)
        if fmt == "webm":
            assert info.audio_codec == "opus"
        if fmt == "gif":
            assert j["output_asset"]["content_type"] == "image/gif"


def test_watermark_changes_only_its_corner_and_text_is_never_interpreted(client, db, sample_video):
    a = upload(client, sample_video)
    text = "RenderGrid %{pts} ' : , [x] \\n"          # filter/expansion syntax must be drawn literally
    j = run(client, a["id"], "watermark", text=text, position="bottom_right", font_size=32, opacity=1.0)
    src, out = storage.resolve(db.get(MediaAsset, uuid.UUID(a["id"])).stored_path), out_path(db, j)
    corner = ssim_region(src, out, "200:60:440:300")    # bottom-right 200x60 of a 640x360 frame
    untouched = ssim_region(src, out, "200:60:0:0")
    assert corner < 0.9 < untouched, (corner, untouched)
    assert client.post(f"{V1}/jobs", json={"type": "watermark", "input_asset_id": a["id"],
                                            "params": {"text": "line1\nline2"}}).status_code == 422


def test_hls_renditions_are_complete_and_served_safely(client, db, sample_video):
    a = upload(client, sample_video)                    # 640x360 source
    j = run(client, a["id"], "hls", renditions=[240, 360, 720], segment_seconds=2)
    hls = client.get(f"{V1}/media/{j['output_asset']['id']}").json()["probe"]["hls"]
    assert [r["height"] for r in hls["renditions"]] == [240, 360]      # 720 dropped: never upscaled
    oid = j["output_asset"]["id"]
    master = client.get(f"{V1}/media/{oid}/hls/master.m3u8")
    assert master.status_code == 200 and master.text.count("#EXT-X-STREAM-INF") == 2
    idx = client.get(f"{V1}/media/{oid}/hls/v0/index.m3u8").text
    seg = re.search(r"(seg_\d{3}\.ts)", idx).group(1)
    ts = client.get(f"{V1}/media/{oid}/hls/v0/{seg}")
    assert ts.status_code == 200 and ts.headers["content-type"] == "video/mp2t" and ts.content[:1] == b"\x47"
    for bad in ("../../uploads/x", "v0/../../x.ts", "v9/index.m3u8", "master.m3u8.bak"):
        assert client.get(f"{V1}/media/{oid}/hls/{bad}").status_code == 404, bad
    assert probe(out_path(db, j)).duration_s == pytest.approx(3.0, abs=0.6)   # FFmpeg can play the stream


def test_quality_is_measured_against_the_true_source(client, db, sample_video):
    a = upload(client, sample_video)
    hi = run(client, a["id"], "compress", crf=18, max_height=None)
    lo = run(client, a["id"], "compress", crf=36, max_height=240)
    res = []
    for j in (hi, lo):
        q = run(client, j["output_asset"]["id"], "quality")
        r = db.query(Analysis).filter_by(job_id=uuid.UUID(q["id"])).one().result
        assert r["reference_asset_id"] == a["id"] and r["vmaf"] is None
        res.append(r)
    assert res[0]["ssim"] > res[1]["ssim"] and res[0]["ssim"] > 0.95       # better encode, better score
    assert res[0]["loudness"]["output"]["integrated_lufs"] < 0
    r = client.post(f"{V1}/jobs", json={"type": "quality", "input_asset_id": a["id"], "params": {}})
    assert r.status_code == 422 and "compares an output with its source" in r.json()["detail"]


def test_scenes_highlights_and_short(client, db, cuts_video):
    a = upload(client, cuts_video, "cuts.mp4")
    run(client, a["id"], "scenes", threshold=10)
    sc = db.query(Analysis).filter_by(asset_id=uuid.UUID(a["id"]), kind="scenes").one().result
    times = [c["time_s"] for c in sc["cuts"]]
    assert any(abs(t - 2.0) < 0.2 for t in times) and any(abs(t - 4.0) < 0.2 for t in times), times
    run(client, a["id"], "highlights", count=2, clip_seconds=2)
    hl = db.query(Analysis).filter_by(asset_id=uuid.UUID(a["id"]), kind="highlights").one().result
    picks = hl["highlights"]
    assert 1 <= len(picks) <= 2 and all(0 <= p["start"] < p["end"] <= 6.1 for p in picks)
    assert all(b["start"] >= a_["end"] for a_, b in zip(picks, picks[1:]))      # non-overlapping, in order
    j = run(client, a["id"], "short", max_seconds=6, clip_seconds=2, vertical=True, subtitles=False)
    info = probe(out_path(db, j))
    assert (info.width, info.height) == (720, 1280) and 1.5 <= info.duration_s <= 6.5


def test_batch_runs_one_operation_over_many_files(client, db, sample_video):
    a, b = upload(client, sample_video), upload(client, sample_video, "second.mp4")
    missing = str(uuid.uuid4())
    r = client.post(f"{V1}/batches", json={"name": "to webm", "type": "convert", "params": {"format": "webm", "quality": "small"},
                                           "asset_ids": [a["id"], b["id"], missing]})
    assert r.status_code == 201, r.text
    batch = r.json()
    assert batch["jobs_total"] == 2 and batch["rejected"][0]["asset_id"] == missing
    Worker(worker_id="w-batch").drain()
    done = client.get(f"{V1}/batches/{batch['id']}").json()
    assert done["status"] == "completed" and done["status_counts"] == {"completed": 2}
    assert all(probe(storage.resolve(db.get(MediaAsset, uuid.UUID(j["output_asset_id"])).stored_path)).video_codec == "vp9"
               for j in done["jobs"])
    bad = client.post(f"{V1}/batches", json={"type": "convert", "params": {"format": "avi"}, "asset_ids": [a["id"]]})
    assert bad.status_code == 422
    with new_client("viewer-b", "viewer") as v:
        assert v.post(f"{V1}/batches", json={"type": "convert", "params": {}, "asset_ids": [a["id"]]}).status_code == 403


def test_highlight_scoring_prefers_loud_busy_windows():
    energy = [-40.0] * 20
    energy[12:15] = [-10.0, -9.0, -11.0]
    scenes = [{"time_s": 13.0, "score": 30.0}]
    picks = score_windows(20.0, scenes, energy, None, clip_seconds=3, count=2)
    assert picks[0]["start"] <= 12 < picks[0]["end"] or picks[1]["start"] <= 12 < picks[1]["end"]
    best = max(picks, key=lambda p: p["score"])
    assert "audio" in best["reasons"] and best["start"] in (11.0, 12.0)
    cues = retime([{"start": 12.5, "end": 14.0, "text": "loud bit"}], [{"start": 12.0, "end": 15.0}])
    assert cues == [{"start": 0.5, "end": 2.0, "text": "loud bit"}]


def test_workflow_chains_new_operations(client, db, cuts_video):
    a = upload(client, cuts_video, "cuts.mp4")
    wf = {"name": "brand and share", "mode": "balanced", "steps": [
        {"id": "w", "op": "watermark", "input": "source", "params": {"text": "RenderGrid"}},
        {"id": "c", "op": "convert", "input": "w", "params": {"format": "webm", "quality": "small"}},
        {"id": "s", "op": "scenes", "input": "source", "params": {"threshold": 10}}]}
    plan = client.post(f"{V1}/workflows/validate", json={"workflow": wf, "input_asset_id": a["id"]}).json()
    assert plan["validation"]["valid"], plan["validation"]
    assert plan["validation"]["outputs"]["c"]["kind"] == "video" and plan["validation"]["outputs"]["s"]["kind"] == "report"
    bad = {**wf, "steps": wf["steps"] + [{"id": "x", "op": "compress", "input": "s", "params": {}}]}
    v = client.post(f"{V1}/workflows/validate", json={"workflow": bad, "input_asset_id": a["id"]}).json()["validation"]
    assert not v["valid"] and any("needs a video input" in e["message"] for e in v["errors"])
    run_ = client.post(f"{V1}/workflows", json={"workflow": wf, "input_asset_id": a["id"]}).json()
    for _ in range(4):
        Worker(worker_id="w-wf").drain()
    r = client.get(f"{V1}/workflows/{run_['id']}").json()
    assert r["status"] == "completed", [(s["step_id"], s["status"], s["error"]) for s in r["steps"]]
    webm = next(s for s in r["steps"] if s["step_id"] == "c")["output"]
    assert probe(storage.resolve(db.get(MediaAsset, uuid.UUID(webm["id"])).stored_path)).video_codec == "vp9"
