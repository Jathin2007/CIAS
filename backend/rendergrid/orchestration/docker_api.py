"""The only Docker Engine client in RenderGrid. Used by the controller service alone.

Docker API access is host-equivalent, so it is restricted twice:

1. The controller reaches Docker only through a socket proxy (compose service
   `docker-proxy`) that allows container endpoints and /info, and denies images,
   volumes, networks, exec-start, build, system, swarm, secrets, etc.
2. This module exposes a fixed set of operations. Workers are created from one
   hard-coded, hardened template (no privileges, all capabilities dropped,
   read-only root filesystem, resource limits, internal network only), and every
   mutating call first verifies that the target carries RenderGrid's
   controller-managed labels — other containers on the host can never be touched.

There is no generic "run this request" method, and nothing here is reachable
from the API, the frontend or any language model.
"""

import logging
import os
import re
import uuid

import httpx

from rendergrid.config import get_settings

log = logging.getLogger(__name__)

ROLE_LABEL = "com.rendergrid.role"
MANAGED_LABEL = "com.rendergrid.managed-by"
PROJECT_LABEL = "com.rendergrid.project"
WORKER_LABELS = {ROLE_LABEL: "media-worker", MANAGED_LABEL: "controller", PROJECT_LABEL: "rendergrid"}
COMPOSE_PROJECT_LABEL = "com.docker.compose.project"

# Environment variables a worker container receives (copied from the controller's own env).
WORKER_ENV_ALLOWLIST = (
    "RG_DATABASE_URL", "RG_REDIS_URL", "RG_MEDIA_ROOT", "RG_FFMPEG_THREADS",
    "RG_JOB_TIMEOUT_SECONDS", "RG_MAX_UPLOAD_MB", "TMPDIR", "RG_STORAGE_MODE", "RG_QUEUE_MODE",
)  # in local mode workers get no AWS settings at all (and have no internet)
# SQS mode only: what a worker needs to consume the task queue. The worker token maps to the
# consume-only role rendergrid-worker in the broker; the app token is never given to workers.
WORKER_SQS_ENV = ("RG_SQS_TASK_QUEUE_URL", "RG_AWS_REGION", "RG_AWS_BROKER_URL")
DISPATCH_LABEL = "com.rendergrid.dispatch"
_ID = re.compile(r"^[a-f0-9]{12,64}$")


class NotManaged(PermissionError):
    """Raised when asked to act on a container RenderGrid's controller does not own."""


class DockerError(RuntimeError):
    pass


def is_managed_worker(labels: dict | None) -> bool:
    labels = labels or {}
    return all(labels.get(k) == v for k, v in WORKER_LABELS.items())


def is_rendergrid(labels: dict | None) -> bool:
    labels = labels or {}
    return labels.get(COMPOSE_PROJECT_LABEL) == "rendergrid" or labels.get(PROJECT_LABEL) == "rendergrid"


def worker_template(name_suffix: str) -> dict:
    s = get_settings()
    sqs = s.queue_mode == "sqs"
    env = [f"{k}={os.environ[k]}" for k in WORKER_ENV_ALLOWLIST if k in os.environ]
    env += ["PYTHONUNBUFFERED=1", "PYTHONDONTWRITEBYTECODE=1"]
    if sqs:
        env += [f"{k}={os.environ[k]}" for k in WORKER_SQS_ENV if k in os.environ]
        if os.environ.get("RG_AWS_WORKER_BROKER_TOKEN"):
            env.append(f"RG_AWS_BROKER_TOKEN={os.environ['RG_AWS_WORKER_BROKER_TOKEN']}")
    networks = [s.worker_network] + ([s.worker_cloud_network, s.worker_egress_network] if sqs else [])
    return {
        "Image": s.worker_image,
        "Cmd": ["python", "-m", "rendergrid.worker"],
        "Env": env,
        "User": "10001",
        # The image was built by compose and carries com.docker.compose.* labels, which
        # containers inherit. Blank them so compose never treats a managed worker as one
        # of its own service containers (e.g. as an `api` replica or an orphan to remove).
        "Labels": dict(WORKER_LABELS, **{"com.rendergrid.worker-id": name_suffix, DISPATCH_LABEL: s.queue_mode,
                                         COMPOSE_PROJECT_LABEL: "", "com.docker.compose.service": "",
                                         "com.docker.compose.version": ""}),
        "StopSignal": "SIGTERM",
        "HostConfig": {
            "Memory": s.worker_memory_bytes,
            "MemorySwap": s.worker_memory_bytes,  # no swap inside the VM for workers
            "NanoCpus": s.worker_nano_cpus,
            "PidsLimit": 256,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "ReadonlyRootfs": True,
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=64m"},
            "Mounts": [{"Type": "volume", "Source": s.media_volume, "Target": "/data"},
                       # Speech models (Phase 6): read-only; workers never download anything.
                       {"Type": "volume", "Source": s.models_volume, "Target": "/models", "ReadOnly": True}],
            "NetworkMode": s.worker_network,
            "RestartPolicy": {"Name": "no"},  # the controller decides about replacement
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "2"}},
        },
        # Local mode: internal network only (no internet). SQS mode: + broker network + egress to AWS.
        "NetworkingConfig": {"EndpointsConfig": {n: {} for n in networks}},
    }


class DockerAPI:
    def __init__(self, base_url: str | None = None, timeout: float = 10.0):
        self.http = httpx.Client(base_url=base_url or get_settings().docker_url, timeout=timeout)

    # ---- read-only ----------------------------------------------------------------
    def _get(self, path: str, **params) -> dict | list:
        r = self.http.get(path, params=params)
        if r.status_code >= 400:
            raise DockerError(f"GET {path} → {r.status_code}: {r.text[:200]}")
        return r.json()

    def ping(self) -> bool:
        try:
            return self.http.get("/_ping").status_code == 200
        except httpx.HTTPError:
            return False

    def info(self) -> dict:
        return self._get("/info")

    def list_rendergrid(self) -> list[dict]:
        """All RenderGrid containers (compose services and managed workers), any state."""
        return [c for c in self._get("/containers/json", all=1) if is_rendergrid(c.get("Labels"))]

    def list_workers(self) -> list[dict]:
        return [c for c in self.list_rendergrid() if is_managed_worker(c.get("Labels"))]

    def inspect(self, cid: str) -> dict:
        self._check_id(cid)
        return self._get(f"/containers/{cid}/json")

    def inspect_self(self, hostname: str) -> dict:
        """The controller's own container (hostname = short container id)."""
        if not re.fullmatch(r"[a-f0-9]{12}", hostname):
            raise ValueError("hostname is not a container id")
        return self._get(f"/containers/{hostname}/json")

    def stats(self, cid: str) -> dict:
        self._check_id(cid)
        return self._get(f"/containers/{cid}/stats", stream="false", **{"one-shot": "true"})

    # ---- mutating (managed workers only) ----------------------------------------------
    def create_worker(self) -> tuple[str, str]:
        suffix = uuid.uuid4().hex[:6]
        name = f"rendergrid-mw-{suffix}"
        r = self.http.post("/containers/create", params={"name": name}, json=worker_template(suffix))
        if r.status_code >= 400:
            raise DockerError(f"create worker → {r.status_code}: {r.text[:300]}")
        cid = r.json()["Id"]
        self._post(f"/containers/{cid}/start", expect=(204, 304))
        return cid, name

    def stop(self, cid: str, timeout_s: int = 60) -> None:
        self._require_managed(cid)
        self._post(f"/containers/{cid}/stop", params={"t": timeout_s}, expect=(204, 304), timeout=timeout_s + 15)

    def kill(self, cid: str) -> None:
        self._require_managed(cid)
        self._post(f"/containers/{cid}/kill", expect=(204, 409))

    def pause(self, cid: str) -> None:
        """Chaos Lab only: freeze a managed worker (simulates a hung process)."""
        self._require_managed(cid)
        self._post(f"/containers/{cid}/pause", expect=(204,))

    def unpause(self, cid: str) -> None:
        self._require_managed(cid)
        self._post(f"/containers/{cid}/unpause", expect=(204, 409))

    def remove(self, cid: str) -> None:
        self._require_managed(cid)
        r = self.http.delete(f"/containers/{cid}", params={"force": "true"})
        if r.status_code not in (204, 404):
            raise DockerError(f"remove {cid[:12]} → {r.status_code}: {r.text[:200]}")

    # ---- guards -------------------------------------------------------------------
    def _require_managed(self, cid: str) -> None:
        labels = (self.inspect(cid).get("Config") or {}).get("Labels")
        if not is_managed_worker(labels):
            raise NotManaged(f"container {cid[:12]} is not a RenderGrid-managed worker; refusing")

    @staticmethod
    def _check_id(cid: str) -> None:
        if not _ID.match(cid):
            raise ValueError(f"invalid container id {cid!r}")

    def _post(self, path: str, params: dict | None = None, expect=(200, 201, 204), timeout: float | None = None):
        r = self.http.post(path, params=params, timeout=timeout or self.http.timeout)
        if r.status_code not in expect:
            raise DockerError(f"POST {path} → {r.status_code}: {r.text[:200]}")
        return r
