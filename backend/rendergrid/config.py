"""Environment-driven configuration. All settings use the RG_ prefix."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RG_", extra="ignore")

    database_url: str = "postgresql+psycopg://rendergrid:rendergrid@postgres:5432/rendergrid"
    redis_url: str = "redis://redis:6379/0"

    # Media storage root (a Docker volume in compose). All stored paths are relative to it.
    media_root: Path = Path("/data")
    max_upload_mb: int = 500
    allowed_extensions: tuple[str, ...] = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")

    # Worker / processing limits.
    ffmpeg_threads: int = 2
    job_lease_seconds: int = 30
    job_max_attempts: int = 3
    job_timeout_seconds: int = 1800
    worker_heartbeat_seconds: int = 5
    worker_heartbeat_ttl: int = 15
    reaper_interval_seconds: int = 5  # dispatcher/reaper tick (also releases retries after backoff)

    # Local AI (native macOS Ollama). One request at a time on this 16 GB machine.
    ollama_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen2.5:3b"
    ai_num_ctx: int = 4096
    ai_timeout_seconds: float = 120.0
    ai_keep_alive: str = "5m"          # Ollama unloads the model after this much idle time
    ai_queue_wait_seconds: float = 20.0  # wait for the single AI slot before answering "busy"
    ai_max_answer_tokens: int = 450

    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # ---- Phase 3 controller (only the controller service uses these) ----
    docker_url: str = "http://docker-proxy:2375"  # allowlisting socket proxy, never the raw socket
    worker_image: str = "rendergrid/python:dev"
    worker_network: str = "rendergrid_rg-data"
    media_volume: str = "rendergrid_rg-media"
    worker_memory_bytes: int = 1024 ** 3
    worker_nano_cpus: int = 2_000_000_000
    controller_tick_seconds: float = 5.0
    scale_up_cooldown_seconds: float = 5.0
    scale_down_delay_seconds: float = 30.0     # surplus must persist this long (hysteresis)
    scale_down_cooldown_seconds: float = 30.0  # no scale-down within this long of any scaling
    worker_start_grace_seconds: float = 45.0   # time allowed for a new worker's first heartbeat
    drain_timeout_seconds: float = 120.0
    vm_memory_reserve_bytes: int = 1536 * 1024 ** 2  # keep this much VM memory free after a scale-up
    cpu_saturation_pct: float = 90.0
    metrics_retention_hours: int = 2

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
