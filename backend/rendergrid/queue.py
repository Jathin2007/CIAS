"""Redis dispatch queue.

Postgres is the source of truth for task state; Redis only carries task IDs to
wake workers. Delivery is at-least-once: duplicates are harmless because a
worker must atomically claim the task row (status queued → running) before
doing any work, and the dispatcher re-sends anything Redis may have lost.
"""

import redis

from rendergrid.config import get_settings

TASK_QUEUE = "rg:queue:tasks"
WORKER_KEY_PREFIX = "rg:worker:"
REAPER_LOCK = "rg:lock:reaper"

_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _client


def enqueue(r: redis.Redis, task_id: str) -> None:
    r.rpush(TASK_QUEUE, task_id)


def queue_length(r: redis.Redis) -> int:
    return int(r.llen(TASK_QUEUE))


def is_queued(r: redis.Redis, task_id: str) -> bool:
    return r.lpos(TASK_QUEUE, task_id) is not None


def list_workers(r: redis.Redis) -> list[dict]:
    workers = []
    for key in r.scan_iter(match=f"{WORKER_KEY_PREFIX}*", count=100):
        data = r.hgetall(key)
        if data:
            data["ttl_s"] = r.ttl(key)
            workers.append(data)
    return sorted(workers, key=lambda w: w.get("started_at", ""))
