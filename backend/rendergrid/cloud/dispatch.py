"""SQS-mode dispatcher: Postgres decides, SQS delivers.

SQS Standard queues have no priority and no ordering, so the dispatcher never puts a
backlog into SQS. Each tick it sends only the next-in-line runnable tasks — in the
scheduler's own order (priority → earliest deadline → oldest job), within each job's
parallelism cap — and only as many as there are free worker slots (+ a small
lookahead). The backlog, its order and its priorities stay in Postgres.
"""

import logging
from datetime import timedelta

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from rendergrid import queue as redisq
from rendergrid.cloud.queues import QueueError, SQSTaskQueue
from rendergrid.config import get_settings
from rendergrid.models import Task
from rendergrid.services.jobs import now

log = logging.getLogger("rendergrid.dispatch")

_NEXT_IN_LINE = text("""
    SELECT t.id, t.job_id, j.priority
    FROM tasks t JOIN jobs j ON j.id = t.job_id
    WHERE t.status = 'queued' AND t.available_at <= now() AND t.dispatched_at IS NULL
      AND j.status IN ('queued', 'running') AND NOT j.cancel_requested
      AND (SELECT count(*) FROM tasks r
           WHERE r.job_id = t.job_id AND (r.status = 'running' OR (r.status = 'queued' AND r.dispatched_at IS NOT NULL)))
          < j.max_parallel
    ORDER BY j.priority DESC, j.deadline_at ASC NULLS LAST, j.created_at ASC,
             CASE t.kind WHEN 'assemble' THEN 0 WHEN 'audio' THEN 2 ELSE 1 END, t.seq
    LIMIT :n
""")


def worker_slots() -> int:
    state = redisq.cluster_state(redisq.get_redis()) or {}
    healthy = [w for w in state.get("workers", []) if w.get("health") == "healthy"]
    busy = sum(1 for w in healthy if w.get("current_task"))
    return max(1, len(healthy) - busy) if healthy else 1


def in_flight(db: Session) -> int:
    return int(db.scalar(text("SELECT count(*) FROM tasks WHERE status = 'queued' AND dispatched_at IS NOT NULL")) or 0)


def dispatch(db: Session, q: SQSTaskQueue, slots: int | None = None) -> list[str]:
    """Send next-in-line tasks to SQS. Returns the task ids sent."""
    s = get_settings()
    # A queued task dispatched long ago without being claimed lost its message (deleted as
    # "not ready", or expired): make it eligible again.
    db.execute(update(Task).where(Task.status == "queued", Task.dispatched_at.is_not(None),
                                  Task.dispatched_at < now() - timedelta(seconds=s.sqs_redispatch_after_seconds))
               .values(dispatched_at=None, sqs_message_id=None))
    db.commit()
    budget = (worker_slots() if slots is None else slots) + s.sqs_dispatch_lookahead - in_flight(db)
    sent: list[str] = []
    while budget > 0:
        rows = db.execute(_NEXT_IN_LINE, {"n": 1}).all()  # one at a time: each send changes the caps
        if not rows:
            break
        row = rows[0]
        try:
            msg_id = q.send(row.id, row.job_id, row.priority)
        except QueueError as exc:
            log.warning("dispatch failed: %s", exc)
            break
        db.execute(update(Task).where(Task.id == row.id).values(dispatched_at=now(), sqs_message_id=msg_id))
        db.commit()
        sent.append(str(row.id))
        budget -= 1
    return sent
