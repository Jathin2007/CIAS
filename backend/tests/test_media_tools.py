from pathlib import Path

import pytest

from rendergrid import storage
from rendergrid.media.ffmpeg import FFmpegCancelled, FFmpegError, build_compress_cmd, run_ffmpeg
from rendergrid.media.probe import ProbeError, probe
from rendergrid.schemas import CompressParams


def test_probe_reads_metadata(sample_video):
    info = probe(sample_video)
    assert info.has_video
    assert info.width == 640 and info.height == 360
    assert info.video_codec == "h264" and info.audio_codec == "aac"
    assert info.duration_s == pytest.approx(3.0, abs=0.1)
    assert info.fps == pytest.approx(25.0)


def test_probe_rejects_non_media(tmp_path):
    fake = tmp_path / "fake.mp4"
    fake.write_text("this is not a video")
    with pytest.raises(ProbeError):
        probe(fake)


def test_compress_command_is_argument_list_without_shell_metacharacters():
    cmd = build_compress_cmd(Path("/in.mp4"), Path("/out.mp4"),
                             CompressParams(crf=30, preset="fast", max_height=360), threads=2)
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-crf") + 1] == "30"
    assert cmd[cmd.index("-preset") + 1] == "fast"
    assert cmd.count("-threads") == 2
    assert "scale=-2:'trunc(min(ih,360)/2)*2'" in cmd


def test_compress_params_reject_out_of_range_values():
    with pytest.raises(ValueError):
        CompressParams(crf=99)
    with pytest.raises(ValueError):
        CompressParams(preset="placebo; rm -rf /")
    with pytest.raises(ValueError):
        CompressParams(max_height=4320)
    with pytest.raises(ValueError):
        CompressParams.model_validate({"crf": 28, "extra": "x"})


def test_run_ffmpeg_compresses_and_reports_progress(sample_video, tmp_path):
    out = tmp_path / "out.mp4"
    cmd = build_compress_cmd(sample_video, out, CompressParams(crf=32, max_height=240), threads=1)
    seen: list[float] = []
    result = run_ffmpeg(cmd, duration_s=3.0, log_path=tmp_path / "ff.log",
                        on_progress=seen.append, poll_interval=0.1)
    assert result.returncode == 0
    info = probe(out)
    assert info.height == 240
    assert info.duration_s == pytest.approx(3.0, abs=0.2)
    assert out.stat().st_size < sample_video.stat().st_size
    assert seen and all(0 <= p < 1 for p in seen)


def test_run_ffmpeg_cancellation(sample_video, tmp_path):
    cmd = build_compress_cmd(sample_video, tmp_path / "o.mp4", CompressParams(preset="slow"), threads=1)
    with pytest.raises(FFmpegCancelled):
        run_ffmpeg(cmd, duration_s=3.0, log_path=tmp_path / "ff.log",
                   should_cancel=lambda: True, poll_interval=0.05)


def test_run_ffmpeg_failure_raises(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"\x00" * 1024)
    cmd = build_compress_cmd(bad, tmp_path / "o.mp4", CompressParams(), threads=1)
    with pytest.raises(FFmpegError):
        run_ffmpeg(cmd, duration_s=1.0, log_path=tmp_path / "ff.log", poll_interval=0.05)


@pytest.mark.parametrize("rel", ["../etc/passwd", "uploads/../../x", "/etc/passwd", "", "."])
def test_storage_rejects_paths_outside_media_root(rel):
    with pytest.raises(storage.StoragePathError):
        storage.resolve(rel)
