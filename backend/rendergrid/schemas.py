import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Preset = Literal["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]


class CompressParams(BaseModel):
    """Validated compression options. Every field is an allowlisted value."""

    model_config = ConfigDict(extra="forbid")

    crf: int = Field(28, ge=18, le=36, description="x264 constant rate factor; higher = smaller file")
    preset: Preset = "veryfast"
    max_height: Literal[240, 360, 480, 720, 1080] | None = Field(
        None, description="Downscale to at most this height. Never upscales."
    )
    audio_bitrate_k: Literal[64, 96, 128, 160] = 96


class TrimParams(BaseModel):
    """Cut [start_s, end_s) out of the input (re-encoded for frame accuracy)."""

    model_config = ConfigDict(extra="forbid")

    start_s: float = Field(0.0, ge=0, le=86400)
    end_s: float = Field(gt=0, le=86400)

    @model_validator(mode="after")
    def _order(self):
        if self.end_s - self.start_s < 0.5:
            raise ValueError("end_s must be at least 0.5 s after start_s")
        return self


class AudioParams(BaseModel):
    """Extract the audio track to a standalone file."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["m4a", "mp3"] = "m4a"
    bitrate_k: Literal[64, 96, 128, 160, 192] = 128


class ThumbnailParams(BaseModel):
    """One JPEG frame at a point in time (never upscaled)."""

    model_config = ConfigDict(extra="forbid")

    at_s: float = Field(1.0, ge=0, le=86400)
    width: Literal[320, 640, 1280] = 640


# Whisper language codes offered for transcription ("auto" lets the model detect it).
SpeechLanguage = Literal["auto", "en", "hi", "te", "ta", "kn", "ml", "mr", "bn", "gu", "ur", "es", "fr", "de",
                         "ja", "zh", "ar"]


class TranscribeParams(BaseModel):
    """Speech to text with the local Whisper model; writes a transcript plus SRT/VTT files."""

    model_config = ConfigDict(extra="forbid")

    language: SpeechLanguage = "auto"


class SubtitleParams(BaseModel):
    """Burn subtitles into the video (re-encoded). Reuses an existing transcript of the same file."""

    model_config = ConfigDict(extra="forbid")

    language: SpeechLanguage = "auto"
    font_size: Literal[16, 20, 24, 28] = 20
    crf: int = Field(23, ge=18, le=36)


Height = Literal[240, 360, 480, 720, 1080]


class ConvertParams(BaseModel):
    """Re-encode into another container/codec: WebM (VP9/Opus), MKV, MOV, HEVC MP4 or an animated GIF."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["webm", "mkv", "mov", "mp4_hevc", "gif"] = "webm"
    max_height: Height | None = None
    quality: Literal["high", "balanced", "small"] = "balanced"


class WatermarkParams(BaseModel):
    """Burn a short text watermark into the video (the text is drawn, never interpreted)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=60)
    position: Literal["top_left", "top_right", "bottom_left", "bottom_right", "center"] = "bottom_right"
    font_size: Literal[18, 24, 32, 40, 48] = 24
    opacity: float = Field(0.7, ge=0.2, le=1.0)

    @model_validator(mode="after")
    def _printable(self):
        if any(not c.isprintable() for c in self.text):
            raise ValueError("watermark text must be a single line of printable characters")
        self.text = self.text.strip()
        if not self.text:
            raise ValueError("watermark text is empty")
        return self


class HlsParams(BaseModel):
    """Adaptive HLS: up to three renditions (never upscaled) with segment-aligned keyframes."""

    model_config = ConfigDict(extra="forbid")

    renditions: list[Height] = Field(default_factory=lambda: [360, 720], min_length=1, max_length=3)
    segment_seconds: int = Field(4, ge=2, le=10)

    @model_validator(mode="after")
    def _distinct(self):
        self.renditions = sorted(set(self.renditions))
        return self


class QualityParams(BaseModel):
    """SSIM/PSNR of an output against its own source, plus loudness. The reference is resolved by
    the server from the job that produced the output; it is never taken from the request."""

    model_config = ConfigDict(extra="forbid")

    reference_asset_id: str | None = None


class SceneParams(BaseModel):
    """Scene-cut detection (FFmpeg scdet). Threshold in percent: lower finds more cuts."""

    model_config = ConfigDict(extra="forbid")

    threshold: float = Field(12.0, ge=4.0, le=50.0)


class HighlightParams(BaseModel):
    """Candidate highlights scored from audio energy, scene cuts and (if transcribed) speech density."""

    model_config = ConfigDict(extra="forbid")

    count: int = Field(4, ge=1, le=8)
    clip_seconds: int = Field(5, ge=2, le=15)


class ShortParams(BaseModel):
    """A short video assembled from the highest-scoring highlights."""

    model_config = ConfigDict(extra="forbid")

    max_seconds: int = Field(30, ge=6, le=60)
    clip_seconds: int = Field(5, ge=2, le=10)
    vertical: bool = True
    subtitles: bool = True


JobType = Literal["compress", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles", "convert", "watermark",
                  "hls", "quality", "scenes", "highlights", "short"]
PARAMS_BY_TYPE: dict[str, type[BaseModel]] = {
    "compress": CompressParams, "trim": TrimParams, "extract_audio": AudioParams, "thumbnail": ThumbnailParams,
    "transcribe": TranscribeParams, "subtitles": SubtitleParams, "convert": ConvertParams,
    "watermark": WatermarkParams, "hls": HlsParams, "quality": QualityParams, "scenes": SceneParams,
    "highlights": HighlightParams, "short": ShortParams,
}
# What each job type consumes and produces (used by workflow validation too).
OUTPUT_KIND = {"compress": "video", "trim": "video", "extract_audio": "audio", "thumbnail": "image",
               "transcribe": "text", "subtitles": "video", "convert": "video", "watermark": "video", "hls": "stream",
               "quality": "report", "scenes": "report", "highlights": "report", "short": "video"}
REPORT_TYPES = ("quality", "scenes", "highlights")

Strategy = Literal["single", "segmented"]
Mode = Literal["economy", "balanced", "turbo"]
Priority = Literal["low", "normal", "high"]


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: JobType = "compress"
    input_asset_id: uuid.UUID
    params: dict = Field(default_factory=dict, description="Validated against the schema for `type`")
    strategy: Strategy = "single"
    segment_seconds: int = Field(6, ge=2, le=60, description="Target segment length (segmented only)")
    mode: Mode = Field("balanced", description="economy: 1 task at a time · balanced: 2 · turbo: 3")
    priority: Priority = "normal"
    deadline_minutes: int | None = Field(None, ge=1, le=1440,
                                         description="Optional deadline; jobs are ordered earliest-deadline-first")


    @model_validator(mode="after")
    def _validate_params(self):
        # Every job type has an allowlisted parameter schema; unknown keys are rejected.
        self.params = PARAMS_BY_TYPE[self.type].model_validate(self.params).model_dump()
        if self.strategy == "segmented" and self.type != "compress":
            raise ValueError("only compress jobs can use the segmented strategy")
        return self


class PolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    autoscale: bool
    min_workers: int = Field(ge=0, le=3)
    max_workers: int = Field(ge=1, le=3)


class MediaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    duration_s: float | None
    width: int | None
    height: int | None
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    bit_rate: int | None
    format_name: str | None
    video_frames: int | None = None
    sync_status: str = "local_only"
    object_version: str | None = None
    synced_at: datetime | None = None
    local_present: bool = True
    created_at: datetime


class MediaDetail(MediaOut):
    probe: dict


class JobEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ts: datetime
    kind: str
    message: str
    data: dict


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    seq: int
    status: str
    params: dict
    weight: float
    progress: float
    attempts: int
    max_attempts: int
    worker_id: str | None
    error: str | None
    available_at: datetime
    output_bytes: int | None
    output_frames: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DeadTaskOut(TaskOut):
    job_id: uuid.UUID


class TaskCounts(BaseModel):
    total: int = 0
    pending: int = 0
    queued: int = 0
    running: int = 0
    completed: int = 0
    dead: int = 0
    cancelled: int = 0


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    status: str
    strategy: str
    segment_seconds: int | None
    total_frames: int | None
    mode: str = "balanced"
    priority: int = 1
    deadline_at: datetime | None = None
    max_parallel: int = 2
    params: dict
    progress: float = 0.0
    task_counts: TaskCounts = TaskCounts()
    workers: list[str] = []
    cancel_requested: bool
    predicted_s: float | None = None
    batch_id: uuid.UUID | None = None
    error: str | None
    input_asset_id: uuid.UUID
    output_asset_id: uuid.UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    input_asset: MediaOut | None = None
    output_asset: MediaOut | None = None


class JobDetail(JobOut):
    events: list[JobEventOut]
    tasks: list[TaskOut]
