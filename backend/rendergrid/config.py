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

    # Local AI (probed for availability only in Phase 1).
    ollama_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen2.5:3b"

    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
