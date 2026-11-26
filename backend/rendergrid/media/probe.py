"""FFprobe wrapper. Arguments are passed as a list — never through a shell."""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


class ProbeError(Exception):
    pass


@dataclass
class ProbeResult:
    duration_s: float | None
    width: int | None
    height: int | None
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    bit_rate: int | None
    format_name: str | None
    raw: dict = field(default_factory=dict)

    @property
    def has_video(self) -> bool:
        return self.video_codec is not None


def _fps(rate: str | None) -> float | None:
    if not rate or rate == "0/0":
        return None
    try:
        num, den = rate.split("/")
        return round(int(num) / int(den), 3) if int(den) else None
    except (ValueError, ZeroDivisionError):
        return None


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def probe(path: Path, timeout: int = 30) -> ProbeResult:
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError("ffprobe timed out") from exc
    if proc.returncode != 0:
        raise ProbeError(proc.stderr.strip()[-500:] or "ffprobe failed")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError("ffprobe returned invalid JSON") from exc

    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = _float(fmt.get("duration")) or (video and _float(video.get("duration")))
    # Keep only the parts of the probe that are useful and bounded in size.
    raw = {
        "format": {k: fmt.get(k) for k in ("format_name", "format_long_name", "duration", "size", "bit_rate", "nb_streams")},
        "streams": [
            {k: s.get(k) for k in ("index", "codec_type", "codec_name", "profile", "width", "height",
                                   "pix_fmt", "r_frame_rate", "sample_rate", "channels", "bit_rate")}
            for s in streams[:8]
        ],
    }
    return ProbeResult(
        duration_s=duration,
        width=_int(video.get("width")) if video else None,
        height=_int(video.get("height")) if video else None,
        fps=_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")) if video else None,
        video_codec=video.get("codec_name") if video else None,
        audio_codec=audio.get("codec_name") if audio else None,
        bit_rate=_int(fmt.get("bit_rate")),
        format_name=fmt.get("format_name"),
        raw=raw,
    )
