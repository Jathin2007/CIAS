"""FFmpeg command construction and supervised execution.

Commands are built from validated, typed parameters and passed to subprocess as
an argument list. No user-provided string ever reaches a shell or a filtergraph.
"""

import queue
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rendergrid.schemas import CompressParams


class FFmpegError(Exception):
    pass


class FFmpegCancelled(Exception):
    pass


class FFmpegTimeout(FFmpegError):
    pass


def build_compress_cmd(src: Path, dest: Path, params: CompressParams, threads: int) -> list[str]:
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-y",
        "-threads", str(threads),
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264",
        "-preset", params.preset,
        "-crf", str(params.crf),
        "-pix_fmt", "yuv420p",
    ]
    if params.max_height is not None:
        # Downscale only (never upscale); keep width/height even for yuv420p.
        h = int(params.max_height)
        cmd += ["-vf", f"scale=-2:'trunc(min(ih,{h})/2)*2'"]
    cmd += [
        "-c:a", "aac", "-b:a", f"{params.audio_bitrate_k}k",
        "-movflags", "+faststart",
        "-threads", str(threads),
        "-progress", "pipe:1", "-stats_period", "0.5", "-nostats",
        str(dest),
    ]
    return cmd


@dataclass
class RunResult:
    elapsed_s: float
    returncode: int


def run_ffmpeg(
    cmd: list[str],
    *,
    duration_s: float | None,
    log_path: Path,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    timeout_s: float = 1800,
    poll_interval: float = 1.0,
) -> RunResult:
    """Run FFmpeg, parse `-progress` output, enforce timeout and cancellation.

    stderr goes to `log_path` (kept for diagnosis); stdout carries progress records.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log_path.open("w") as log:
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
                elif line.startswith("out_time_us=") and duration_s and on_progress:
                    try:
                        us = int(line.split("=", 1)[1])
                        on_progress(max(0.0, min(0.999, us / (duration_s * 1e6))))
                    except ValueError:
                        pass  # "N/A" early in the stream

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
        raise FFmpegError(f"ffmpeg exited with code {rc}: {tail(log_path, 12)}")
    return RunResult(elapsed_s=time.monotonic() - started, returncode=rc)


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
