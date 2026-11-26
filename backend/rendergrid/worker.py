"""Media worker process.

Loop: pop a job ID from Redis → atomically claim the job row → run FFmpeg with
bounded threads → verify the output → record it. A heartbeat thread publishes
worker state to Redis (TTL key) and renews the job lease. SIGTERM triggers a
graceful stop: the current job finishes, no new job is taken.

Run with:  python -m rendergrid.worker
"""

import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from rendergrid import queue, storage
from rendergrid.config import get_settings
from rendergrid.db import SessionLocal
from rendergrid.media.ffmpeg import FFmpegCancelled, FFmpegError, build_compress_cmd, run_ffmpeg, tail
from rendergrid.media.probe import ProbeError, probe
from rendergrid.models import MediaAsset
from rendergrid.schemas import CompressParams
from rendergrid.services import jobs as job_svc
from rendergrid.services.media import apply_probe

log = logging.getLogger("rendergrid.worker")


class Worker:
    def __init__(self, worker_id: str | None = None):
        self.settings = get_settings()
        # Unique per process start: a restarted container keeps its hostname and PID 1,
        # so a random suffix distinguishes the new incarnation from the dead one.
        self.id = worker_id or f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
        self.r = queue.get_redis()
        self.stop = threading.Event()
        self.current_job: str | None = None
        self.completed = 0
        self.failed = 0
        self.started_at = datetime.now(UTC).isoformat()
        self._last_reap = 0.0

    # ---- heartbeat -------------------------------------------------------
    def publish_state(self) -> None:
        key = queue.WORKER_KEY_PREFIX + self.id
        self.r.hset(key, mapping={
            "id": self.id,
            "hostname": socket.gethostname(),
            "pid": os.getpid(),
            "state": "busy" if self.current_job else ("stopping" if self.stop.is_set() else "idle"),
            "current_job": self.current_job or "",
            "jobs_completed": self.completed,
            "jobs_failed": self.failed,
            "ffmpeg_threads": self.settings.ffmpeg_threads,
            "started_at": self.started_at,
            "last_seen": datetime.now(UTC).isoformat(),
        })
        self.r.expire(key, self.settings.worker_heartbeat_ttl)

    def _heartbeat_loop(self) -> None:
        while not self._hb_stop.is_set():
            try:
                self.publish_state()
                if self.current_job:
                    with SessionLocal() as db:
                        job_svc.extend_lease(db, uuid.UUID(self.current_job), self.id)
            except Exception:
                log.exception("heartbeat failed")
            self._hb_stop.wait(self.settings.worker_heartbeat_seconds)

    # ---- recovery ----------------------------------------------------------
    def maybe_reap(self) -> None:
        if time.monotonic() - self._last_reap < self.settings.reaper_interval_seconds:
            return
        self._last_reap = time.monotonic()
        # Only one worker reaps per interval.
        if not self.r.set(queue.REAPER_LOCK, self.id, nx=True, ex=self.settings.reaper_interval_seconds):
            return
        with SessionLocal() as db:
            result = job_svc.reap(db, self.r)
        if any(result.values()):
            log.info("reaper: %s", result)

    # ---- processing --------------------------------------------------------
    def process(self, job_id: uuid.UUID) -> str | None:
        """Claim and run one job. Returns the terminal status, or None if not claimed."""
        with SessionLocal() as db:
            job = job_svc.claim(db, job_id, self.id)
            if job is None:
                return None
            self.current_job = str(job_id)
            self.publish_state()
            src_rel = job.input_asset.stored_path
            duration = job.input_asset.duration_s
            params = CompressParams.model_validate(job.params)

        job_dir_rel = storage.job_dir_rel(str(job_id))
        job_dir = storage.resolve(job_dir_rel)
        partial = job_dir / "output.partial.mp4"
        final = job_dir / "output.mp4"
        log_path = job_dir / "ffmpeg.log"
        threads = self.settings.ffmpeg_threads
        cmd = build_compress_cmd(storage.resolve(src_rel), partial, params, threads)

        last_write = [0.0]

        def on_progress(p: float) -> None:
            if time.monotonic() - last_write[0] >= 1.0:
                last_write[0] = time.monotonic()
                with SessionLocal() as db:
                    job_svc.set_progress(db, job_id, self.id, round(p, 4))

        def should_cancel() -> bool:
            with SessionLocal() as db:
                return job_svc.cancel_requested(db, job_id)

        status = "failed"
        try:
            with SessionLocal() as db:
                job_svc.add_event(db, job_id, "ffmpeg_started",
                                  f"FFmpeg started (libx264 {params.preset}, CRF {params.crf}, {threads} threads)",
                                  threads=threads)
                db.commit()
            result = run_ffmpeg(cmd, duration_s=duration, log_path=log_path, on_progress=on_progress,
                                should_cancel=should_cancel, timeout_s=self.settings.job_timeout_seconds)
            out_asset = self._verify_output(partial, final, duration, job_dir_rel)
            with SessionLocal() as db:
                ok = job_svc.finish(db, job_id, self.id, "completed", output_asset=out_asset, event=(
                    "completed", f"Completed in {result.elapsed_s:.1f}s; output verified",
                    {"elapsed_s": round(result.elapsed_s, 3), "output_bytes": out_asset.size_bytes},
                ))
            status = "completed" if ok else "lost"
        except FFmpegCancelled:
            partial.unlink(missing_ok=True)
            with SessionLocal() as db:
                job_svc.finish(db, job_id, self.id, "cancelled", event=("cancelled", "FFmpeg stopped by user request", {}))
            status = "cancelled"
        except (FFmpegError, OutputVerificationError) as exc:
            # Deterministic media failures are not retried: same input → same error.
            partial.unlink(missing_ok=True)
            with SessionLocal() as db:
                job_svc.finish(db, job_id, self.id, "failed", error=str(exc)[:2000],
                               event=("failed", "Processing failed", {"log_tail": tail(log_path, 15)}))
            status = "failed"
        except Exception as exc:
            log.exception("unexpected error in job %s", job_id)
            partial.unlink(missing_ok=True)
            with SessionLocal() as db:
                job_svc.finish(db, job_id, self.id, "failed", error=f"Worker error: {exc}"[:2000],
                               event=("failed", "Unexpected worker error", {}))
            status = "failed"
        finally:
            self.current_job = None
            if status == "completed":
                self.completed += 1
            elif status == "failed":
                self.failed += 1
            try:
                self.publish_state()
            except Exception:
                log.exception("could not publish state")
        if status == "lost":
            # Our lease expired and another worker took over; discard our output record.
            log.warning("job %s was reassigned before completion; result discarded", job_id)
        return status

    def _verify_output(self, partial: Path, final: Path, src_duration: float | None, job_dir_rel: str) -> MediaAsset:
        if not partial.exists() or partial.stat().st_size == 0:
            raise OutputVerificationError("FFmpeg produced no output file")
        try:
            info = probe(partial)
        except ProbeError as exc:
            raise OutputVerificationError(f"Output is not readable: {exc}") from exc
        if not info.has_video or not info.duration_s:
            raise OutputVerificationError("Output has no video stream")
        if src_duration:
            tolerance = max(1.0, 0.02 * src_duration)
            if abs(info.duration_s - src_duration) > tolerance:
                raise OutputVerificationError(
                    f"Output duration {info.duration_s:.2f}s differs from input {src_duration:.2f}s")
        partial.replace(final)
        asset = MediaAsset(
            id=uuid.uuid4(), kind="output", original_filename="",
            stored_path=f"{job_dir_rel}/output.mp4", content_type="video/mp4",
            size_bytes=final.stat().st_size, sha256=storage.sha256_file(final),
        )
        apply_probe(asset, info)
        return asset

    # ---- main loop ---------------------------------------------------------
    def run(self) -> None:
        self._hb_stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat_loop, daemon=True)
        hb.start()
        log.info("worker %s started (ffmpeg threads=%s)", self.id, self.settings.ffmpeg_threads)
        try:
            while not self.stop.is_set():
                try:
                    self.maybe_reap()
                    item = self.r.blpop([queue.MEDIA_QUEUE], timeout=2)
                    if item is None:
                        continue
                    _, raw_id = item
                    try:
                        job_id = uuid.UUID(raw_id)
                    except ValueError:
                        log.warning("discarding malformed queue entry %r", raw_id)
                        continue
                    self.process(job_id)
                except Exception:
                    log.exception("worker loop error; backing off")
                    self.stop.wait(2)
        finally:
            self._hb_stop.set()
            hb.join(timeout=5)
            self.r.delete(queue.WORKER_KEY_PREFIX + self.id)
            log.info("worker %s stopped", self.id)


class OutputVerificationError(Exception):
    pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    worker = Worker()

    def handle(signum, _frame):
        log.info("signal %s received; finishing current job then stopping", signum)
        worker.stop.set()

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    worker.run()


if __name__ == "__main__":
    main()
