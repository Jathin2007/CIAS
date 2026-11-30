"""Cloud agent (compose service `cloud-agent`, hybrid mode only).

One small process with the app role's credentials (via the broker) that
  * uploads new uploads/outputs to S3 (storage sync)          — when RG_STORAGE_MODE=s3
  * sends next-in-line tasks to the SQS task queue (dispatch)  — when RG_QUEUE_MODE=sqs

    python -m rendergrid.cloud.agent
"""

import logging
import signal
import threading
import time

from rendergrid.config import get_settings
from rendergrid.db import SessionLocal

log = logging.getLogger("rendergrid.agent")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("botocore").setLevel(logging.WARNING)
    s = get_settings()
    storage_on, queue_on = s.storage_mode == "s3", s.queue_mode == "sqs"
    if not (storage_on or queue_on):
        log.info("local storage and local dispatch: nothing to do. Exiting.")
        return
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("cloud agent started (storage sync: %s, SQS dispatch: %s)", storage_on, queue_on)
    last_sync = 0.0
    last_metrics = 0.0
    while not stop.is_set():
        if time.monotonic() - last_metrics >= 60:
            last_metrics = time.monotonic()
            try:
                from rendergrid.cloud import monitoring
                with SessionLocal() as db:
                    monitoring.publish(monitoring.app_values(db))
            except Exception as exc:  # noqa: BLE001 — metrics must never stop sync or dispatch
                log.warning("could not publish CloudWatch metrics: %s", exc.__class__.__name__)
        try:
            with SessionLocal() as db:
                if queue_on:
                    from rendergrid.cloud.dispatch import dispatch
                    from rendergrid.cloud.queues import get_queue
                    sent = dispatch(db, get_queue())
                    if sent:
                        log.info("dispatched %d task(s) to SQS", len(sent))
                if storage_on and time.monotonic() - last_sync >= s.storage_sync_interval_seconds:
                    from rendergrid.cloud import sync
                    sync.recover_stuck(db)
                    while not stop.is_set() and sync.sync_one(db) is not None:
                        pass
                    last_sync = time.monotonic()
        except Exception:
            log.exception("cloud agent loop error; backing off")
            stop.wait(10)
        stop.wait(2.0 if queue_on else s.storage_sync_interval_seconds)


if __name__ == "__main__":
    main()
