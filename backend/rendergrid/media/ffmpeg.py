"""FFmpeg command construction and supervised execution.

Commands are built from validated, typed parameters and passed to subprocess as
an argument list. No user-provided string ever reaches a shell or a filtergraph.

Segmented encoding (Phase 2) uses the *same* video arguments for every segment,
so the independently encoded H.264 streams can be concatenated losslessly.
"""

import re
import queue
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from rendergrid.schemas import CompressParams


class FFmpegError(Exception):
    def __init__(self, message: str, returncode: int | None = None):
        super().__init__(message)
        self.returncode = returncode

    @property
    def retryable(self) -> bool:
        # Killed by a signal (e.g. the container's OOM killer) → transient.
        # A normal non-zero exit means FFmpeg rejected the input or options → deterministic.
        return self.returncode is not None and self.returncode < 0


class FFmpegCancelled(Exception):
    pass


class FFmpegTimeout(FFmpegError):
    @property
    def retryable(self) -> bool:
        return False


PROGRESS_ARGS = ["-progress", "pipe:1", "-stats_period", "0.5", "-nostats"]


def _base(threads: int) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-threads", str(threads)]


def video_args(params: CompressParams, threads: int) -> list[str]:
    args = ["-c:v", "libx264", "-preset", params.preset, "-crf", str(params.crf), "-pix_fmt", "yuv420p"]
    if params.max_height is not None:
        # Downscale only (never upscale); keep dimensions even for yuv420p.
        h = int(params.max_height)
        args += ["-vf", f"scale=-2:'trunc(min(ih,{h})/2)*2'"]
    return args + ["-threads", str(threads)]


def audio_args(params: CompressParams) -> list[str]:
    return ["-c:a", "aac", "-b:a", f"{params.audio_bitrate_k}k"]


def build_compress_cmd(src: Path, dest: Path, params: CompressParams, threads: int) -> list[str]:
    """Single-pass transcode of the whole file (strategy = single)."""
    return [
        *_base(threads), "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        *video_args(params, threads), *audio_args(params),
        "-movflags", "+faststart", *PROGRESS_ARGS, str(dest),
    ]


def build_trim_cmd(src: Path, dest: Path, start_s: float, end_s: float, threads: int) -> list[str]:
    """Frame-accurate cut: input seek + duration, re-encoded (stream copy would snap to keyframes)."""
    return [
        *_base(threads), "-ss", f"{start_s:.3f}", "-i", str(src), "-t", f"{end_s - start_s:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", str(threads),
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", *PROGRESS_ARGS, str(dest),
    ]


def build_extract_audio_cmd(src: Path, dest: Path, fmt: str, bitrate_k: int, threads: int) -> list[str]:
    codec = {"m4a": "aac", "mp3": "libmp3lame"}[fmt]
    return [
        *_base(threads), "-i", str(src), "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-c:a", codec, "-b:a", f"{int(bitrate_k)}k", *PROGRESS_ARGS, str(dest),
    ]


def build_thumbnail_cmd(src: Path, dest: Path, at_s: float, width: int, threads: int) -> list[str]:
    w = int(width)
    return [
        *_base(threads), "-ss", f"{at_s:.3f}", "-i", str(src), "-map", "0:v:0", "-frames:v", "1",
        "-vf", f"scale='min(iw,{w})':-2", "-q:v", "3", "-update", "1", str(dest),
    ]


# Paths inside a filter expression are parsed by FFmpeg's filtergraph syntax, where ':' ',' '\\'
# '[' ']' ';' and quotes are special. Only server-generated job paths ever get here; enforce that.
_FILTER_SAFE_PATH = re.compile(r"^/[A-Za-z0-9/_.-]+$")


def build_burn_subtitles_cmd(src: Path, srt: Path, dest: Path, font_size: int, crf: int, threads: int) -> list[str]:
    """Re-encode the video with subtitles rendered by libass; audio is copied untouched."""
    path = str(srt)
    if not _FILTER_SAFE_PATH.match(path):
        raise ValueError("subtitle path contains characters not allowed in a filter expression")
    style = f"FontSize={int(font_size)},Outline=2,Shadow=0,MarginV=24"
    return [
        *_base(threads), "-i", str(src), "-map", "0:v:0", "-map", "0:a?",
        "-vf", f"subtitles=filename={path}:force_style='{style}'",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf)), "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart", str(dest),
    ]


def segment_seek_seconds(start_frame: int, rate: Fraction) -> str:
    """Seek target half a frame *before* the first wanted frame.

    With input seeking while transcoding, FFmpeg decodes from the previous
    keyframe and drops frames whose timestamp is below the target, so the first
    kept frame is exactly `start_frame` even with floating-point rounding.
    """
    if start_frame == 0:
        return "0"
    return f"{float((start_frame - Fraction(1, 2)) / rate):.6f}"


def build_segment_cmd(src: Path, dest: Path, params: CompressParams, threads: int,
                      start_frame: int, frame_count: int, rate: Fraction) -> list[str]:
    """Encode exactly `frame_count` video frames starting at `start_frame` (no audio)."""
    return [
        *_base(threads),
        "-ss", segment_seek_seconds(start_frame, rate), "-i", str(src),
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-frames:v", str(frame_count),
        *video_args(params, threads),
        *PROGRESS_ARGS, str(dest),
    ]


def build_audio_cmd(src: Path, dest: Path, params: CompressParams, threads: int) -> list[str]:
    """Encode the whole audio track once, so there are no AAC priming gaps at segment joins."""
    return [
        *_base(threads), "-i", str(src),
        "-map", "0:a:0", "-vn", "-sn", "-dn",
        *audio_args(params), *PROGRESS_ARGS, str(dest),
    ]


def write_concat_list(list_path: Path, segment_names: list[str]) -> None:
    # Names are generated by us ("seg_0000.mp4"), relative to the list file.
    for name in segment_names:
        if not name.replace("_", "").replace(".", "").isalnum():
            raise ValueError(f"unsafe segment name {name!r}")
    list_path.write_text("".join(f"file '{n}'\n" for n in segment_names))


def build_assemble_cmd(list_path: Path, audio: Path | None, dest: Path) -> list[str]:
    """Losslessly join video segments (stream copy) and mux the separately encoded audio."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-f", "concat", "-i", str(list_path)]
    if audio is not None:
        cmd += ["-i", str(audio), "-map", "0:v:0", "-map", "1:a:0"]
    else:
        cmd += ["-map", "0:v:0"]
    return cmd + ["-c", "copy", "-movflags", "+faststart", *PROGRESS_ARGS, str(dest)]


@dataclass
class RunResult:
    elapsed_s: float
    returncode: int


def run_ffmpeg(
    cmd: list[str],
    *,
    log_path: Path,
    duration_s: float | None = None,
    total_frames: int | None = None,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    timeout_s: float = 1800,
    poll_interval: float = 1.0,
) -> RunResult:
    """Run FFmpeg, parse `-progress` output, enforce timeout and cancellation.

    Progress uses the frame counter when `total_frames` is known (exact), otherwise
    output time vs `duration_s`. stderr goes to `log_path` (kept for diagnosis).
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log_path.open("a") as log:
        log.write(f"\n$ {' '.join(cmd)}\n")
        log.flush()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True, bufsize=1)
        lines: queue.Queue[str | None] = queue.Queue()

        def reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        threading.Thread(target=reader, daemon=True).start()

        last_check = 0.0
        eof = False
        try:
            while True:
                try:
                    line = lines.get(timeout=poll_interval)
                except queue.Empty:
                    line = ""
                if line is None:
                    eof = True
                elif on_progress and line:
                    p = _parse_progress(line, duration_s, total_frames)
                    if p is not None:
                        on_progress(max(0.0, min(0.999, p)))

                now = time.monotonic()
                if now - last_check >= poll_interval:
                    last_check = now
                    if now - started > timeout_s:
                        _terminate(proc)
                        raise FFmpegTimeout(f"ffmpeg exceeded timeout of {timeout_s:.0f}s")
                    if should_cancel and should_cancel():
                        _terminate(proc)
                        raise FFmpegCancelled()
                if eof:
                    break
            rc = proc.wait(timeout=30)
        except BaseException:
            _terminate(proc)
            raise

    if rc != 0:
        raise FFmpegError(f"ffmpeg exited with code {rc}: {tail(log_path, 12)}", returncode=rc)
    return RunResult(elapsed_s=time.monotonic() - started, returncode=rc)


def _parse_progress(line: str, duration_s: float | None, total_frames: int | None) -> float | None:
    key, _, value = line.strip().partition("=")
    try:
        if total_frames and key == "frame":
            return int(value) / total_frames
        if not total_frames and duration_s and key == "out_time_us":
            return int(value) / (duration_s * 1e6)
    except ValueError:
        return None  # "N/A" early in the stream
    return None


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def tail(path: Path, n: int = 50) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except OSError:
        return ""
