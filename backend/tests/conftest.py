"""Test configuration. Runs inside the api container against an isolated
database (<db>_test), Redis DB 15 and a temporary media root.

    docker compose run --rm api pytest
"""

import os
import subprocess
import tempfile
from pathlib import Path

_base_url = os.environ.get("RG_DATABASE_URL", "postgresql+psycopg://rendergrid:rendergrid@postgres:5432/rendergrid")
_prefix, _dbname = _base_url.rsplit("/", 1)
TEST_DB = f"{_dbname}_test"
os.environ["RG_DATABASE_URL"] = f"{_prefix}/{TEST_DB}"
os.environ["RG_REDIS_URL"] = os.environ.get("RG_REDIS_URL", "redis://redis:6379/0").rsplit("/", 1)[0] + "/15"
_media = tempfile.mkdtemp(prefix="rg-test-media-")
os.environ["RG_MEDIA_ROOT"] = _media
os.environ["TMPDIR"] = tempfile.gettempdir()
# Tests never depend on how the app is being run: local mode, no AWS settings or broker secret.
os.environ["RG_STORAGE_MODE"] = "local"
os.environ["RG_QUEUE_MODE"] = "local"
for _k in ("RG_AWS_BROKER_TOKEN", "RG_S3_BUCKET", "RG_AWS_APP_ROLE_ARN", "RG_AWS_WORKER_BROKER_TOKEN",
           "RG_SQS_TASK_QUEUE_URL", "RG_SQS_DLQ_URL"):
    os.environ.pop(_k, None)

import psycopg  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402


def _ensure_test_db() -> None:
    admin = _prefix.replace("postgresql+psycopg://", "postgresql://") + "/postgres"
    with psycopg.connect(admin, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB,)).fetchone():
            conn.execute(f'CREATE DATABASE "{TEST_DB}"')


_ensure_test_db()

from rendergrid.db import Base, SessionLocal, engine  # noqa: E402
from rendergrid import models  # noqa: E402,F401
from rendergrid.queue import get_redis  # noqa: E402
from rendergrid.security import passwords  # noqa: E402

# Production hashing costs ~0.1 s and 32 MiB per hash; tests use cheap parameters.
# test_auth.py checks the production parameters separately.
PROD_SCRYPT = (passwords.N, passwords.R, passwords.P)
passwords.N, passwords.P = 2 ** 10, 1

TEST_PASSWORD = "correct horse battery staple"


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture(autouse=True)
def clean_state(schema):
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE anomalies, analyses, batches, job_events, tasks, workflow_steps, workflow_runs, jobs, media_assets, cluster_events, metric_samples, ai_actions, ai_interactions, benchmark_trials, benchmark_runs, chaos_experiments, cluster_policy, app_settings, audit_events, auth_sessions, users CASCADE"))
    get_redis().flushdb()
    yield


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def make_user(username: str, role: str):
    from rendergrid.security import users
    with SessionLocal() as db:
        return users.create(db, username, TEST_PASSWORD, role)


def new_client(username: str | None = None, role: str = "admin"):
    """A TestClient as the browser would use it: the cross-site guard header on every request,
    signed in as ``username`` (created with ``role``) unless username is None."""
    from fastapi.testclient import TestClient

    from rendergrid.api.main import app

    c = TestClient(app, headers={"X-RenderGrid-Request": "1"})
    if username:
        make_user(username, role)
        r = c.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
        assert r.status_code == 200, r.text
    return c


@pytest.fixture
def client():
    """Signed in as an admin, so pre-Phase-5 tests exercise behaviour, not permissions."""
    with new_client("admin", "admin") as c:
        yield c


@pytest.fixture
def anon():
    with new_client() as c:
        yield c


def make_video(path: Path, seconds: float = 3, size: str = "640x360", audio: bool = True) -> Path:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    cmd += ["-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory) -> Path:
    return make_video(tmp_path_factory.mktemp("samples") / "sample.mp4")
