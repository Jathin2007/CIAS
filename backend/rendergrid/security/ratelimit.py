"""Fixed-window rate limits in Redis. A window key expires on its own; nothing to clean up."""

import time

import redis


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"Too many requests; try again in {retry_after} s")
        self.retry_after = retry_after


def hit(r: redis.Redis, bucket: str, limit: int, window_s: int, cost: int = 1) -> int:
    """Count one hit; raise RateLimited when the window is full. Returns the count so far."""
    window = int(time.time()) // window_s
    key = f"rg:rl:{bucket}:{window}"
    pipe = r.pipeline()
    pipe.incrby(key, cost)
    pipe.expire(key, window_s + 5)
    count = int(pipe.execute()[0])
    if count > limit:
        raise RateLimited(window_s - int(time.time()) % window_s)
    return count


def peek(r: redis.Redis, bucket: str, window_s: int) -> int:
    window = int(time.time()) // window_s
    return int(r.get(f"rg:rl:{bucket}:{window}") or 0)


def clear(r: redis.Redis, bucket: str, window_s: int) -> None:
    window = int(time.time()) // window_s
    r.delete(f"rg:rl:{bucket}:{window}")
