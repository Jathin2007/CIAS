"""Whisper transcription and subtitle files.

Runs inside a worker: CPU, int8, the worker's FFmpeg thread budget. Segments are produced
lazily, so the caller can report progress and stop between segments (cancel, lost lease)."""

import re
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from rendergrid.config import get_settings
from rendergrid.speech.catalog import installed, model_dir

_model_cache: dict[str, object] = {}  # one loaded model per worker process (≈ 0.3 GB for base, int8)


class ModelMissing(Exception):
    pass


class Stopped(Exception):
    """The job was cancelled or this worker lost its lease mid-transcription."""


@dataclass
class Transcript:
    language: str
    language_probability: float
    duration_s: float
    segments: list[dict] = field(default_factory=list)   # {"start", "end", "text"}
    model: str = ""
    processing_s: float = 0.0
    quality: dict = field(default_factory=dict)   # measured confidence signals, see transcribe()

    @property
    def text(self) -> str:
        return " ".join(s["text"] for s in self.segments).strip()


def _load(name: str):
    s = get_settings()
    if not installed(s.models_dir, name):
        raise ModelMissing(f"Speech model '{name}' is not installed; run ./scripts/fetch-model.sh once (needs internet)")
    if name not in _model_cache:
        from faster_whisper import WhisperModel  # heavy import, only where speech runs
        _model_cache[name] = WhisperModel(str(model_dir(s.models_dir, name)), device="cpu", compute_type="int8",
                                          cpu_threads=s.ffmpeg_threads, num_workers=1, local_files_only=True)
    return _model_cache[name]


SAMPLE_RATE = 16_000


def decode(path: Path, timeout_s: int = 600):
    """Decode any FFmpeg-readable file to 16 kHz mono float32 samples with the system FFmpeg
    (a fixed argument list; PyAV 19 is incompatible with faster-whisper 1.2.1's decoder call)."""
    import numpy as np
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path), "-map", "0:a:0",
           "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"could not decode audio: {r.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(audio: Path, *, language: str | None = None, on_segment: Callable[[float], bool] | None = None) -> Transcript:
    """Transcribe ``audio`` (any FFmpeg-readable file). ``on_segment(seconds_done)`` is called after
    each segment; returning False stops the transcription (raises Stopped)."""
    s = get_settings()
    model = _load(s.whisper_model)
    started = time.perf_counter()
    segments: Iterator
    samples = decode(audio)
    # One fallback temperature only: measured on Hindi with the base model, Whisper's default six-step
    # fallback took 158 s for 6 s of audio and still produced garbage.
    segments, info = model.transcribe(samples, language=language, beam_size=s.whisper_beam_size,
                                      vad_filter=True, condition_on_previous_text=False, temperature=(0.0, 0.4))
    t = Transcript(language=info.language, language_probability=round(info.language_probability, 3),
                   duration_s=round(info.duration, 3), model=s.whisper_model)
    deadline = started + max(60.0, info.duration * MAX_REALTIME_FACTOR)
    logprobs, dropped = [], 0
    for seg in segments:
        text = seg.text.strip()
        if text and hallucinated(text, seg.avg_logprob, seg.compression_ratio):
            dropped += 1
        elif text:
            t.segments.append({"start": round(seg.start, 2), "end": round(seg.end, 2), "text": text})
            logprobs.append(seg.avg_logprob)
        if on_segment and not on_segment(seg.end):
            raise Stopped()
        if time.perf_counter() > deadline:
            raise TooSlow(f"Transcription exceeded {MAX_REALTIME_FACTOR:g}× the audio length; the model is struggling "
                          f"with this audio (detected language {info.language}, p={info.language_probability:.2f})")
    t.processing_s = round(time.perf_counter() - started, 2)
    mean_lp = round(sum(logprobs) / len(logprobs), 3) if logprobs else None
    t.quality = {"mean_logprob": mean_lp, "dropped_segments": dropped,
                 "low_confidence": bool(dropped or info.language_probability < 0.7 or (mean_lp is not None and mean_lp < -0.8)),
                 "language_supported_well": info.language in WELL_SUPPORTED.get(s.whisper_model, ())}
    return t


# Measured on this machine (Phase 6 report): base is reliable for English; Hindi came out in the
# wrong script with invented characters. Other languages are allowed but flagged.
WELL_SUPPORTED = {"base": ("en",)}
MAX_REALTIME_FACTOR = 8.0
_REPEAT = re.compile(r"(.)\1{9,}")


class TooSlow(Exception):
    pass


def hallucinated(text: str, avg_logprob: float, compression_ratio: float) -> bool:
    """Whisper's known failure shapes: a long run of one character, highly repetitive text
    (compression ratio > 2.4), or text the model itself scores as very unlikely."""
    return bool(_REPEAT.search(text)) or compression_ratio > 2.4 or avg_logprob < -1.2


# ---- subtitle files ------------------------------------------------------------------------

def _wrap(text: str, width: int = 42) -> str:
    """At most two lines of about ``width`` characters (broadcast-style subtitle lines)."""
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width and len(lines) < 1:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    lines.append(cur)
    return "\n".join(lines)


def _ts(seconds: float, sep: str) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _cues(segments: list[dict]) -> list[tuple[float, float, str]]:
    out = []
    for s in segments:
        start, end = float(s["start"]), max(float(s["end"]), float(s["start"]) + 0.3)
        # A subtitle file is plain text: strip anything that could be read as markup by a player.
        text = s["text"].replace("-->", "→").replace("<", "‹").replace(">", "›").replace("{", "(").replace("}", ")")
        out.append((start, end, _wrap(text)))
    return out


def to_srt(segments: list[dict]) -> str:
    return "".join(f"{i}\n{_ts(a, ',')} --> {_ts(b, ',')}\n{t}\n\n" for i, (a, b, t) in enumerate(_cues(segments), 1))


def to_vtt(segments: list[dict]) -> str:
    return "WEBVTT\n\n" + "".join(f"{_ts(a, '.')} --> {_ts(b, '.')}\n{t}\n\n" for a, b, t in _cues(segments))


def stamp(seconds: float) -> str:
    """mm:ss (or h:mm:ss) — the format answers must use to cite the transcript."""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
