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

    # ---- Speech (Phase 6) ----
    models_dir: Path = Path("/models")       # rg-models volume: read-only in workers and the API
    whisper_model: str = "base"              # the model fetched by scripts/fetch-model.sh
    whisper_beam_size: int = 2               # accuracy vs CPU time; measured in the Phase 6 report
    max_transcribe_seconds: int = 1800       # longest input accepted for transcription

    # ---- Authentication (Phase 5) ----
    session_ttl_hours: int = 12            # absolute lifetime of a browser session
    session_idle_minutes: int = 120        # signed out after this long without a request
    api_token_days: int = 90               # lifetime of a script token (scripts/create-admin.sh)
    cookie_secure: bool = False            # True when served over HTTPS; localhost is plain HTTP
    login_max_failures: int = 5            # per username per window, then 429
    login_ip_max_attempts: int = 30        # per client address per window
    login_window_seconds: int = 900
    write_rate_per_minute: int = 120       # state-changing requests per user
    upload_rate_per_10min: int = 30
    ai_rate_per_minute: int = 10

    # ---- Storage mode (Phase 5A) ----
    # local: everything on the Docker volume; works offline, needs no AWS.
    # s3:    hybrid — media stays on the volume for FFmpeg, and every upload and output is also
    #        stored in a private S3 bucket (checksummed, versioned); downloads use presigned URLs.
    storage_mode: str = "local"
    aws_region: str = "ap-southeast-2"
    s3_bucket: str = ""
    s3_prefix: str = "app/"                    # the app role may only touch this prefix
    presign_ttl_seconds: int = 300
    multipart_threshold_mb: int = 8
    # Credentials come from the broker (an isolated container) — never from env vars or files here.
    aws_broker_url: str = "http://aws-broker:8090"
    aws_broker_token: str = ""
    # Broker only: the restricted role it hands out credentials for.
    aws_app_role_arn: str = ""
    aws_session_seconds: int = 3600
    storage_sync_interval_seconds: float = 3.0

    # ---- Task dispatch mode (Phase 5B) ----
    # local: Postgres scheduler + Redis doorbell (offline).
    # sqs:   Postgres still decides order/caps; a dispatcher sends next-in-line task IDs to an SQS
    #        Standard queue; workers long-poll it, extend visibility while busy, delete when done.
    queue_mode: str = "local"
    sqs_task_queue_url: str = ""
    sqs_dlq_url: str = ""
    sqs_visibility_seconds: int = 60
    sqs_wait_seconds: int = 20
    sqs_dispatch_lookahead: int = 1          # extra messages beyond free worker slots
    sqs_redispatch_after_seconds: int = 300  # a queued task whose message vanished is re-sent
    # Broker only: second token → second, consume-only role for workers.
    aws_worker_role_arn: str = ""
    aws_worker_broker_token: str = ""

    # ---- Phase 3 controller (only the controller service uses these) ----
    docker_url: str = "http://docker-proxy:2375"  # allowlisting socket proxy, never the raw socket
    worker_image: str = "rendergrid/python:dev"
    worker_network: str = "rendergrid_rg-data"
    worker_cloud_network: str = "rendergrid_rg-cloud"   # SQS mode only (broker)
    worker_egress_network: str = "rendergrid_rg-edge"   # SQS mode only (HTTPS to AWS)
    media_volume: str = "rendergrid_rg-media"
    models_volume: str = "rendergrid_rg-models"   # speech models, mounted read-only into workers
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
