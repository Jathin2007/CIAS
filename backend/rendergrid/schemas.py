import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


Strategy = Literal["single", "segmented"]
Mode = Literal["economy", "balanced", "turbo"]
Priority = Literal["low", "normal", "high"]


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["compress"] = "compress"
    input_asset_id: uuid.UUID
    params: CompressParams = CompressParams()
    strategy: Strategy = "single"
    segment_seconds: int = Field(6, ge=2, le=60, description="Target segment length (segmented only)")
    mode: Mode = Field("balanced", description="economy: 1 task at a time · balanced: 2 · turbo: 3")
    priority: Priority = "normal"
    deadline_minutes: int | None = Field(None, ge=1, le=1440,
                                         description="Optional deadline; jobs are ordered earliest-deadline-first")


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
