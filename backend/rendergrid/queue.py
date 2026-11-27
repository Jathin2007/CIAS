"""Redis signalling for workers.

Phase 3: Postgres decides *which* task runs next (priority, deadline, per-job
parallelism caps — see services/jobs.claim_next). Redis is only a doorbell that
wakes idle workers early; without it they still poll every couple of seconds.
Worker heartbeats, drain requests and the controller's published state also live here.
"""

import json

import redis

from rendergrid.config import get_settings

DOORBELL = "rg:doorbell"
WORKER_KEY_PREFIX = "rg:worker:"
DRAIN_KEY_PREFIX = "rg:drain:"
REAPER_LOCK = "rg:lock:reaper"
CLUSTER_STATE = "rg:cluster:state"

_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _client


def ring(r: redis.Redis, n: int = 1) -> None:
    """Wake up to n idle workers. Bounded so the list can never grow."""
    if n <= 0:
        return
    pipe = r.pipeline()
    pipe.lpush(DOORBELL, *(["1"] * min(n, 8)))
    pipe.ltrim(DOORBELL, 0, 15)
    pipe.execute()


def wait_for_bell(r: redis.Redis, timeout: int = 2) -> None:
    r.blpop([DOORBELL], timeout=timeout)


def list_workers(r: redis.Redis) -> list[dict]:
    workers = []
    for key in r.scan_iter(match=f"{WORKER_KEY_PREFIX}*", count=100):
        data = r.hgetall(key)
        if data:
            data["ttl_s"] = r.ttl(key)
            workers.append(data)
    return sorted(workers, key=lambda w: w.get("started_at", ""))


def request_drain(r: redis.Redis, worker_id: str, ttl: int = 600) -> None:
    r.set(DRAIN_KEY_PREFIX + worker_id, "1", ex=ttl)


def drain_requested(r: redis.Redis, worker_id: str) -> bool:
    return bool(r.exists(DRAIN_KEY_PREFIX + worker_id))


def publish_cluster_state(r: redis.Redis, state: dict, ttl: int = 30) -> None:
    r.set(CLUSTER_STATE, json.dumps(state, default=str), ex=ttl)


def cluster_state(r: redis.Redis) -> dict | None:
    raw = r.get(CLUSTER_STATE)
    return json.loads(raw) if raw else None
