"""Media worker process.

Loop: ask the scheduler (Postgres) for the highest-ranked runnable task → claim it
atomically → execute it with bounded FFmpeg threads → verify the result → record it
(fenced on ownership). When idle, wait on the Redis doorbell (≤ 2 s). A heartbeat
thread publishes worker state to Redis (TTL key) and renews the task lease. One
worker at a time also runs the dispatcher/reaper.

Graceful stop: SIGTERM, or a drain request from the controller, means the current
task finishes and no new task is taken; then the process exits.

Task kinds:
  transcode      whole file in one pass (strategy = single)
  video_segment  exactly N frames from a frame offset, video only
  audio          whole audio track, encoded once
  assemble       lossless concat of segments + audio mux, then verification

Run with:  python -m rendergrid.worker
"""

import json
import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

from sqlalchemy import select

from rendergrid import queue, storage
from rendergrid.config import get_settings
from rendergrid.db import SessionLocal
from rendergrid.media import ffmpeg
from rendergrid.media.ffmpeg import FFmpegCancelled, FFmpegError
from rendergrid.media.probe import ProbeError, count_video_frames, probe
from rendergrid.models import Analysis, Job, MediaAsset, Task, Transcript
from rendergrid.schemas import (PARAMS_BY_TYPE, AudioParams, CompressParams, SubtitleParams, ThumbnailParams,
                                TranscribeParams, TrimParams)
from rendergrid.services import jobs as svc
from rendergrid.services.media import apply_probe

log = logging.getLogger("rendergrid.worker")


HANDLED_KINDS = ("transcode", "video_segment", "audio", "assemble", "trim", "extract_audio", "thumbnail",
                 "transcribe", "subtitles", "convert", "watermark", "hls", "quality", "scenes", "highlights", "short")


class UnknownTaskKind(Exception):
    pass


class VerificationError(Exception):
    """Output failed an integrity check. Deterministic: not retried."""


class Worker:
    def __init__(self, worker_id: str | None = None):
        self.settings = get_settings()
        # Unique per process start: a restarted container keeps its hostname and PID 1,
        # so a random suffix distinguishes the new incarnation from the dead one.
        self.id = worker_id or f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
        self.r = queue.get_redis()
        self.stop = threading.Event()
        self.current_task: str | None = None
        self.current_receipt: str | None = None   # SQS mode: receipt handle of the message being worked on
        self._last_extend = 0.0
        self.sqs_stats = {"received": 0, "processed": 0, "duplicates": 0, "not_ready": 0, "poison": 0}
        self.current_kind = ""
        self.current_job = ""
        self.task_started = 0.0                  # monotonic time the current task began
        self.completed = 0
        self.failed = 0
        self.started_at = datetime.now(UTC).isoformat()
        self._last_reap = 0.0
        self._hb_stop = threading.Event()

    # ---- heartbeat -------------------------------------------------------------
    def publish_state(self) -> None:
        key = queue.WORKER_KEY_PREFIX + self.id
        self.r.hset(key, mapping={
            "id": self.id,
            "hostname": socket.gethostname(),
            "pid": os.getpid(),
            "state": "busy" if self.current_task else ("draining" if self.stop.is_set() else "idle"),
            "container": socket.gethostname(),
            "current_task": self.current_task or "",
            "current_kind": self.current_kind,
            "current_job": self.current_job,
            "task_seconds": round(time.monotonic() - self.task_started, 1) if self.current_task else 0,
            "tasks_completed": self.completed,
            "tasks_failed": self.failed,
            "ffmpeg_threads": self.settings.ffmpeg_threads,
            "sqs": ",".join(f"{k}={v}" for k, v in self.sqs_stats.items()) if self.settings.queue_mode == "sqs" else "",
            "started_at": self.started_at,
            "last_seen": datetime.now(UTC).isoformat(),
        })
        self.r.expire(key, self.settings.worker_heartbeat_ttl)

    def _heartbeat_loop(self) -> None:
        while not self._hb_stop.is_set():
            try:
                self.publish_state()
                if self.current_task:
                    with SessionLocal() as db:
                        svc.extend_lease(db, uuid.UUID(self.current_task), self.id)
                self._extend_visibility()
            except Exception:
                log.exception("heartbeat failed")
            self._hb_stop.wait(self.settings.worker_heartbeat_seconds)

    def _connect_sqs(self):
        """Build the SQS client via the broker. If credentials are unavailable (e.g. the owner's
        session needs `aws login`), stay up and retry instead of exiting and churning containers."""
        from rendergrid.cloud.credentials import CredentialsUnavailable, reset
        from rendergrid.cloud.queues import QueueError, get_queue, reset_queue
        try:
            return get_queue()
        except (CredentialsUnavailable, QueueError) as exc:
            log.warning("cannot reach SQS yet (%s); retrying in 15 s", exc)
            reset_queue()
            reset()
            self.stop.wait(15)
            return None

    def _extend_visibility(self) -> None:
        """SQS mode: keep the in-progress message invisible. Extended every ~20 s to the full
        timeout, so a crash makes it reappear within one timeout (and costs few requests)."""
        receipt = self.current_receipt
        if receipt and time.monotonic() - self._last_extend >= self.settings.sqs_visibility_seconds / 3:
            from rendergrid.cloud.queues import get_queue
            get_queue().extend(receipt)
            self._last_extend = time.monotonic()

    def process_sqs(self, q, wait_seconds: int | None = None) -> str | None:
        """Receive one SQS message and handle it. Returns the task status, or a short label for
        messages that were not processed ("empty", "poison", "duplicate", "not_ready")."""
        d = q.receive(wait_seconds=wait_seconds)
        if d is None:
            return "empty"
        self.sqs_stats["received"] += 1
        if d.task_id is None:
            # Not a RenderGrid task message. Do not delete it: make it visible again soon, so after
            # maxReceiveCount (3) receives SQS moves it to the dead-letter queue by itself.
            self.sqs_stats["poison"] += 1
            log.warning("poison message %s (receive %d): %s", d.message_id, d.receive_count, d.body[:120])
            q.release(d.receipt, delay_seconds=q.POISON_RETRY_DELAY)
            return "poison"
        with SessionLocal() as db:
            task = svc.claim(db, d.task_id, self.id)
            if task is None:
                status = db.scalar(select(Task.status).where(Task.id == d.task_id))
                if status == "queued":   # paused job, retry backoff or job cap: not runnable now
                    why = svc.not_runnable_reason(db, d.task_id)
                    svc.forget_dispatch(db, d.task_id)
                    self.sqs_stats["not_ready"] += 1
                    label = "not_ready"
                    log.info("message %s for task %s not usable now (%s); acknowledged, will be re-dispatched",
                             d.message_id[:8], str(d.task_id)[:8], why)
                else:                    # already running/completed/dead/cancelled, or gone: a duplicate
                    self.sqs_stats["duplicates"] += 1
                    label = "duplicate"
                    log.info("duplicate message %s for task %s (task is %s); acknowledged",
                             d.message_id[:8], str(d.task_id)[:8], status)
                q.ack(d.receipt)         # Postgres keeps the truth; the dispatcher re-sends if needed
                return label
        self.current_receipt, self._last_extend = d.receipt, time.monotonic()
        try:
            result = self._execute(task)
        finally:
            self.current_receipt = None
        # Any outcome is recorded in Postgres (completed, retry scheduled, dead), so the message is done.
        # If this process dies before here, the message reappears after the visibility timeout.
        q.ack(d.receipt)
        self.sqs_stats["processed"] += 1
        return result

    # ---- dispatcher / reaper -----------------------------------------------------
    def maybe_reap(self) -> None:
        if time.monotonic() - self._last_reap < self.settings.reaper_interval_seconds:
            return
        self._last_reap = time.monotonic()
        if not self.r.set(queue.REAPER_LOCK, self.id, nx=True, ex=self.settings.reaper_interval_seconds):
            return  # another worker is the dispatcher this interval
        with SessionLocal() as db:
            result = svc.reap(db, self.r)
        if result["requeued"] or result["dead"] or result["assembly_queued"]:
            log.info("reaper: %s", result)

    # ---- task execution ----------------------------------------------------------
    def process(self, task_id: uuid.UUID) -> str | None:
        """Claim a specific task and run it. Returns its resulting status, or None if not claimed."""
        with SessionLocal() as db:
            task = svc.claim(db, task_id, self.id)
        return self._execute(task) if task else None

    def process_next(self) -> str | None:
        """Claim the scheduler's next task and run it. Returns None when nothing is runnable."""
        with SessionLocal() as db:
            task = svc.claim_next(db, self.id)
            if task is not None and svc.claimable_count(db) > 0:
                queue.ring(self.r)  # more work waiting: wake another idle worker now
        return self._execute(task) if task else None

    def _execute(self, task: Task) -> str | None:
        task_id = task.id
        try:
            with SessionLocal() as db:
                task = db.get(Task, task_id)
                job = db.get(Job, task.job_id)
                if task.kind not in HANDLED_KINDS:
                    raise UnknownTaskKind(f"this worker build cannot run '{task.kind}' tasks")
                ctx = TaskContext(
                    task=task, job_id=job.id, src=storage.resolve(job.input_asset.stored_path),
                    src_duration=job.input_asset.duration_s, src_name=job.input_asset.original_filename,
                    params=PARAMS_BY_TYPE.get(job.type, CompressParams).model_validate(job.params),
                    job_dir_rel=storage.job_dir_rel(str(job.id)),
                )
        except Exception as exc:
            # Fail the claimed task through the fenced path right away, instead of leaving it
            # "running" until its lease expires (which would silently burn its attempts).
            log.exception("could not prepare task %s", task_id)
            with SessionLocal() as db:
                return svc.fail_task(db, db.get(Task, task_id), self.id, f"Worker could not start task: {exc}",
                                     retryable=True)
        self.current_task, self.current_kind, self.current_job = str(task_id), task.kind, str(ctx.job_id)
        self.task_started = time.monotonic()
        self.publish_state()

        status: str | None = None
        try:
            handler = {"transcode": self._transcode, "video_segment": self._segment,
                       "audio": self._audio, "assemble": self._assemble, "trim": self._trim,
                       "extract_audio": self._extract_audio, "thumbnail": self._thumbnail,
                       "transcribe": self._transcribe, "subtitles": self._subtitles, "convert": self._convert,
                       "watermark": self._watermark, "hls": self._hls, "quality": self._quality,
                       "scenes": self._scenes, "highlights": self._highlights, "short": self._short}[task.kind]
            status = "completed" if handler(ctx) else "lost"
        except FFmpegCancelled:
            status = "cancelled"  # job was cancelled/failed; tasks were already closed by that action
        except (FFmpegError, VerificationError, ProbeError) as exc:
            retryable = isinstance(exc, FFmpegError) and exc.retryable
            with SessionLocal() as db:
                status = svc.fail_task(db, ctx.task, self.id, str(exc), retryable=retryable)
        except Exception as exc:  # infrastructure or programming error → retry with backoff
            log.exception("unexpected error in task %s", task_id)
            with SessionLocal() as db:
                status = svc.fail_task(db, ctx.task, self.id, f"Worker error: {exc}", retryable=True)
        finally:
            for p in ctx.scratch:
                if p.is_dir():  # e.g. an interrupted HLS render
                    __import__("shutil").rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            self.current_task, self.current_kind, self.current_job = None, "", ""
            if status == "completed":
                self.completed += 1
            elif status in ("dead", "queued"):
                self.failed += 1
            try:
                self.publish_state()
            except Exception:
                log.exception("could not publish state")
        if status == "lost":
            log.warning("task %s was reassigned or its job ended before completion; result discarded", task_id)
        return status

    def _run(self, ctx: "TaskContext", cmd: list[str], *, frames: int | None = None,
             duration: float | None = None) -> float:
        last = [0.0]

        def on_progress(p: float) -> None:
            if time.monotonic() - last[0] >= 1.0:
                last[0] = time.monotonic()
                with SessionLocal() as db:
                    svc.set_progress(db, ctx.task.id, self.id, round(p, 4))

        def should_cancel() -> bool:
            with SessionLocal() as db:
                return svc.job_should_stop(db, ctx.job_id)

        result = ffmpeg.run_ffmpeg(cmd, log_path=ctx.job_dir / "ffmpeg.log", total_frames=frames,
                                   duration_s=duration, on_progress=on_progress, should_cancel=should_cancel,
                                   timeout_s=self.settings.job_timeout_seconds)
        return result.elapsed_s

    def _still_owner(self, ctx: "TaskContext") -> bool:
        with SessionLocal() as db:
            return svc.extend_lease(db, ctx.task.id, self.id)

    def _transcode(self, ctx: "TaskContext") -> bool:
        partial = ctx.partial("output", ".mp4", self.id)
        final = ctx.job_dir / "output.mp4"
        cmd = ffmpeg.build_compress_cmd(ctx.src, partial, ctx.params, self.settings.ffmpeg_threads)
        elapsed = self._run(ctx, cmd, duration=ctx.src_duration)
        info = verify_video(partial, ctx.src_duration)
        if not self._still_owner(ctx):
            return False
        partial.replace(final)
        asset = output_asset(final, f"{ctx.job_dir_rel}/output.mp4", info)
        asset.video_frames = count_video_frames(final)  # measured, so single and segmented outputs compare
        with SessionLocal() as db:
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=asset.stored_path,
                                     output_bytes=asset.size_bytes, output_frames=asset.video_frames,
                                     output_asset=asset,
                                     message=f"Completed in {elapsed:.1f}s on {self.id}; output verified "
                                             f"({asset.video_frames} frames)")

    def _finish_single(self, ctx: "TaskContext", partial: Path, name: str, content_type: str, info,
                       elapsed: float, what: str) -> bool:
        """Common tail for one-task jobs: atomic rename, output asset, fenced completion."""
        if not self._still_owner(ctx):
            return False
        final = ctx.job_dir / name
        partial.replace(final)
        asset = output_asset(final, f"{ctx.job_dir_rel}/{name}", info)
        asset.content_type = content_type
        with SessionLocal() as db:
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=asset.stored_path,
                                     output_bytes=asset.size_bytes, output_asset=asset,
                                     message=f"{what} in {elapsed:.1f}s on {self.id}; output verified")

    def _trim(self, ctx: "TaskContext") -> bool:
        p: TrimParams = ctx.params
        partial = ctx.partial("output", ".mp4", self.id)
        cmd = ffmpeg.build_trim_cmd(ctx.src, partial, p.start_s, p.end_s, self.settings.ffmpeg_threads)
        want = min(p.end_s, ctx.src_duration or p.end_s) - p.start_s
        elapsed = self._run(ctx, cmd, duration=want)
        info = verify_video(partial, want)
        return self._finish_single(ctx, partial, "output.mp4", "video/mp4", info, elapsed,
                                   f"Trimmed {p.start_s:g}–{p.end_s:g}s")

    def _extract_audio(self, ctx: "TaskContext") -> bool:
        p: AudioParams = ctx.params
        partial = ctx.partial("output", f".{p.format}", self.id)
        cmd = ffmpeg.build_extract_audio_cmd(ctx.src, partial, p.format, p.bitrate_k, self.settings.ffmpeg_threads)
        elapsed = self._run(ctx, cmd, duration=ctx.src_duration)
        try:
            info = probe(partial)
        except ProbeError as exc:
            raise VerificationError(f"Audio output unreadable: {exc}") from exc
        if not info.audio_codec or not info.duration_s:
            raise VerificationError("Audio output has no audio stream")
        if ctx.src_duration and abs(info.duration_s - ctx.src_duration) > max(1.0, 0.02 * ctx.src_duration):
            raise VerificationError(f"Audio duration {info.duration_s:.2f}s differs from input {ctx.src_duration:.2f}s")
        ctype = {"m4a": "audio/mp4", "mp3": "audio/mpeg"}[p.format]
        return self._finish_single(ctx, partial, f"output.{p.format}", ctype, info, elapsed,
                                   f"Extracted audio ({p.format}, {p.bitrate_k} kb/s)")

    def _thumbnail(self, ctx: "TaskContext") -> bool:
        p: ThumbnailParams = ctx.params
        partial = ctx.partial("output", ".jpg", self.id)
        cmd = ffmpeg.build_thumbnail_cmd(ctx.src, partial, p.at_s, p.width, self.settings.ffmpeg_threads)
        elapsed = self._run(ctx, cmd)
        if not partial.exists() or partial.stat().st_size == 0:
            raise VerificationError("No thumbnail was produced (is the timestamp past the end?)")
        try:
            info = probe(partial)
        except ProbeError as exc:
            raise VerificationError(f"Thumbnail unreadable: {exc}") from exc
        if not info.width or info.width > p.width:
            raise VerificationError(f"Thumbnail width {info.width} is invalid for requested {p.width}")
        info.duration_s = None  # a still image has no duration
        return self._finish_single(ctx, partial, "output.jpg", "image/jpeg", info, elapsed,
                                   f"Thumbnail at {p.at_s:g}s ({info.width}×{info.height})")

    # ---- Phase 8: media operations ------------------------------------------------------------
    def _measure(self, ctx: "TaskContext", cmd: list[str], name: str) -> str:
        """Run an analysis command (output discarded) with progress and cancel; return its stderr."""
        log = ctx.job_dir / f"{name}.log"
        log.unlink(missing_ok=True)
        cmd = cmd[:-3] + ffmpeg.PROGRESS_ARGS + cmd[-3:] if cmd[-3:] == ["-f", "null", "-"] else cmd
        self._run_logged(ctx, cmd, log, duration=ctx.src_duration)
        return log.read_text(errors="replace")

    def _run_logged(self, ctx: "TaskContext", cmd: list[str], log: Path, *, duration: float | None) -> float:
        last = [0.0]

        def on_progress(p: float) -> None:
            if time.monotonic() - last[0] >= 1.0:
                last[0] = time.monotonic()
                with SessionLocal() as db:
                    svc.set_progress(db, ctx.task.id, self.id, round(p, 4))

        def should_cancel() -> bool:
            with SessionLocal() as db:
                return svc.job_should_stop(db, ctx.job_id)

        return ffmpeg.run_ffmpeg(cmd, log_path=log, duration_s=duration, on_progress=on_progress,
                                 should_cancel=should_cancel, timeout_s=self.settings.job_timeout_seconds).elapsed_s

    def _save_analysis(self, ctx: "TaskContext", kind: str, result: dict, message: str) -> bool:
        if not self._still_owner(ctx):
            return False
        (ctx.job_dir / f"{kind}.json").write_text(json.dumps(result, indent=1))
        with SessionLocal() as db:
            job = db.get(Job, ctx.job_id)
            db.add(Analysis(job_id=ctx.job_id, asset_id=job.input_asset_id, kind=kind, result=result))
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=None, output_bytes=None, message=message)

    def _convert(self, ctx: "TaskContext") -> bool:
        from rendergrid.media import ops
        p = ctx.params
        ext = ops.CONTAINER[p.format]
        partial = ctx.partial("output", ext, self.id)
        cmd = ops.build_convert_cmd(ctx.src, partial, p.format, p.max_height, p.quality, self.settings.ffmpeg_threads)
        want = min(ctx.src_duration or 0, ops.GIF_MAX_SECONDS) if p.format == "gif" else ctx.src_duration
        elapsed = self._run(ctx, cmd, duration=want)
        if p.format == "gif":
            try:
                info = probe(partial)
            except ProbeError as exc:
                raise VerificationError(f"GIF unreadable: {exc}") from exc
            if info.video_codec != "gif" or not info.width:
                raise VerificationError(f"Output is not an animated GIF (codec {info.video_codec})")
        else:
            info = verify_video(partial, ctx.src_duration)
            want_codec = {"webm": "vp9", "mkv": "h264", "mov": "h264", "mp4_hevc": "hevc"}[p.format]
            if info.video_codec != want_codec:
                raise VerificationError(f"Expected {want_codec} video, got {info.video_codec}")
        return self._finish_single(ctx, partial, f"output{ext}", ops.CONTENT_TYPE[p.format], info, elapsed,
                                   f"Converted to {p.format} ({info.video_codec}, {info.width}×{info.height})")

    def _watermark(self, ctx: "TaskContext") -> bool:
        from rendergrid.media import ops
        p = ctx.params
        textfile = ctx.job_dir / "watermark.txt"
        textfile.write_text(p.text, encoding="utf-8")
        partial = ctx.partial("output", ".mp4", self.id)
        cmd = ops.build_watermark_cmd(ctx.src, partial, textfile, p.position, p.font_size, p.opacity,
                                      self.settings.ffmpeg_threads)
        elapsed = self._run(ctx, cmd, duration=ctx.src_duration)
        info = verify_video(partial, ctx.src_duration)
        return self._finish_single(ctx, partial, "output.mp4", "video/mp4", info, elapsed,
                                   f"Watermarked ({p.position}, {p.font_size}px, opacity {p.opacity:g})")

    def _hls(self, ctx: "TaskContext") -> bool:
        import shutil
        from rendergrid.media import ops
        p = ctx.params
        with SessionLocal() as db:
            src_asset = db.get(MediaAsset, db.get(Job, ctx.job_id).input_asset_id)
            src_h, has_audio = src_asset.height, bool(src_asset.audio_codec)
        heights = ops.hls_heights(p.renditions, src_h)
        work = ctx.job_dir / f"hls.{self.id[-6:]}.partial"
        shutil.rmtree(work, ignore_errors=True)
        for i in range(len(heights)):
            (work / f"v{i}").mkdir(parents=True)
        ctx.scratch.append(work)
        cmd = ops.build_hls_cmd(ctx.src, work, heights, p.segment_seconds, has_audio, self.settings.ffmpeg_threads)
        elapsed = self._run(ctx, cmd, duration=ctx.src_duration)
        master = work / "master.m3u8"
        if not master.is_file():
            raise VerificationError("No HLS master playlist was written")
        renditions = []
        for i, h in enumerate(heights):
            idx = work / f"v{i}" / "index.m3u8"
            text = idx.read_text() if idx.is_file() else ""
            durs = [float(x) for x in __import__("re").findall(r"#EXTINF:([\d.]+)", text)]
            segs = sorted((work / f"v{i}").glob("seg_*.ts"))
            if not durs or len(segs) != len(durs) or "#EXT-X-ENDLIST" not in text:
                raise VerificationError(f"Rendition {h}p is incomplete ({len(segs)} segments, {len(durs)} listed)")
            if ctx.src_duration and abs(sum(durs) - ctx.src_duration) > max(1.0, 0.03 * ctx.src_duration):
                raise VerificationError(f"Rendition {h}p lasts {sum(durs):.2f}s, source {ctx.src_duration:.2f}s")
            renditions.append({"height": h, "segments": len(segs), "duration_s": round(sum(durs), 2),
                               "bytes": sum(f.stat().st_size for f in segs)})
        if not self._still_owner(ctx):
            return False
        final = ctx.job_dir / "hls"
        shutil.rmtree(final, ignore_errors=True)
        work.rename(final)
        ctx.scratch.remove(work)
        rel = f"{ctx.job_dir_rel}/hls/master.m3u8"
        asset = MediaAsset(id=uuid.uuid4(), kind="output", original_filename="", stored_path=rel,
                           content_type="application/vnd.apple.mpegurl",
                           size_bytes=sum(r["bytes"] for r in renditions), sha256=storage.sha256_file(final / "master.m3u8"),
                           duration_s=renditions[-1]["duration_s"], height=heights[-1],
                           probe={"hls": {"renditions": renditions, "segment_seconds": p.segment_seconds}},
                           sync_status="local_only")   # a multi-file stream: served from the volume
        with SessionLocal() as db:
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=rel, output_bytes=asset.size_bytes,
                                     output_asset=asset,
                                     message=f"HLS ready: {', '.join(f'{r['height']}p×{r['segments']}' for r in renditions)} "
                                             f"segments in {elapsed:.1f}s; every playlist verified")

    def _quality(self, ctx: "TaskContext") -> bool:
        from rendergrid.media import ops
        with SessionLocal() as db:
            ref = db.get(MediaAsset, uuid.UUID(db.get(Job, ctx.job_id).params["reference_asset_id"]))
            out = db.get(MediaAsset, db.get(Job, ctx.job_id).input_asset_id)
            ref_path, rw, rh, ref_size, ref_audio = storage.resolve(ref.stored_path), ref.width, ref.height, ref.size_bytes, ref.audio_codec
            out_size, out_br, out_audio = out.size_bytes, out.bit_rate, out.audio_codec
        stderr = self._measure(ctx, ops.build_quality_cmd(ctx.src, ref_path, rw, rh, self.settings.ffmpeg_threads), "quality")
        q = ops.parse_quality(stderr)
        if "ssim" not in q:
            raise VerificationError("FFmpeg did not report SSIM; the files could not be compared")
        loud = {}
        if out_audio:
            loud["output"] = ops.parse_loudness(self._measure(ctx, ops.build_loudness_cmd(ctx.src, self.settings.ffmpeg_threads), "loud_out"))
        if ref_audio:
            loud["source"] = ops.parse_loudness(self._measure(ctx, ops.build_loudness_cmd(ref_path, self.settings.ffmpeg_threads), "loud_src"))
        ssim = q["ssim"]
        rating = "excellent" if ssim >= 0.98 else "good" if ssim >= 0.95 else "fair" if ssim >= 0.90 else "poor"
        result = {**q, "rating": rating, "rating_basis": "SSIM ≥0.98 excellent, ≥0.95 good, ≥0.90 fair (common rule of thumb)",
                  "reference_asset_id": str(ref.id), "size_ratio": round(out_size / ref_size, 4) if ref_size else None,
                  "output_bitrate": out_br, "loudness": loud, "vmaf": None,
                  "vmaf_note": "VMAF is not compiled into this FFmpeg build; SSIM and PSNR are reported instead"}
        return self._save_analysis(ctx, "quality", result,
                                   f"Quality vs source: SSIM {ssim:.4f} ({rating}), PSNR {q.get('psnr') or '∞'} dB, "
                                   f"size {result['size_ratio']:.1%} of source" if result["size_ratio"] else f"SSIM {ssim:.4f}")

    def _detect_scenes(self, ctx: "TaskContext", threshold: float) -> list[dict]:
        from rendergrid.media import ops
        meta = ctx.job_dir / f"scenes.{self.id[-6:]}.txt"
        meta.unlink(missing_ok=True)
        ctx.scratch.append(meta)
        self._measure(ctx, ops.build_scenes_cmd(ctx.src, meta, threshold, self.settings.ffmpeg_threads), "scenes")
        return ops.parse_scenes(meta.read_text() if meta.exists() else "")

    def _audio_energy(self, ctx: "TaskContext") -> list[float]:
        from rendergrid.media import ops
        with SessionLocal() as db:
            has_audio = bool(db.get(MediaAsset, db.get(Job, ctx.job_id).input_asset_id).audio_codec)
        if not has_audio:
            return []
        meta = ctx.job_dir / f"energy.{self.id[-6:]}.txt"
        meta.unlink(missing_ok=True)
        ctx.scratch.append(meta)
        self._measure(ctx, ops.build_energy_cmd(ctx.src, meta, self.settings.ffmpeg_threads), "energy")
        return ops.parse_energy(meta.read_text() if meta.exists() else "")

    def _scenes(self, ctx: "TaskContext") -> bool:
        cuts = self._detect_scenes(ctx, ctx.params.threshold)
        dur = ctx.src_duration or 0
        bounds = [0.0, *[c["time_s"] for c in cuts], dur]
        scenes = [{"index": i, "start": round(a, 3), "end": round(b, 3), "duration": round(b - a, 3),
                   "cut_score": cuts[i - 1]["score"] if i else None} for i, (a, b) in enumerate(zip(bounds, bounds[1:])) if b > a]
        return self._save_analysis(ctx, "scenes", {"threshold": ctx.params.threshold, "cuts": cuts, "scenes": scenes,
                                                   "duration_s": dur},
                                   f"Detected {len(cuts)} scene cut(s) → {len(scenes)} scene(s) (threshold {ctx.params.threshold:g}%)")

    def _transcript_for_input(self, ctx: "TaskContext"):
        with SessionLocal() as db:
            aid = db.get(Job, ctx.job_id).input_asset_id
            t = db.scalars(select(Transcript).where(Transcript.asset_id == aid).order_by(Transcript.created_at.desc()).limit(1)).first()
            return t.segments if t else None

    def _pick_highlights(self, ctx: "TaskContext", count: int, clip_seconds: int) -> tuple[list[dict], dict]:
        from rendergrid.media.highlights import score_windows
        cuts = self._detect_scenes(ctx, 10.0)
        energy = self._audio_energy(ctx)
        segments = self._transcript_for_input(ctx)
        picks = score_windows(ctx.src_duration or 0, cuts, energy, segments, clip_seconds, count)
        signals = {"scene_cuts": len(cuts), "audio_seconds": len(energy), "transcript_segments": len(segments or [])}
        return picks, signals

    def _highlights(self, ctx: "TaskContext") -> bool:
        p = ctx.params
        picks, signals = self._pick_highlights(ctx, p.count, p.clip_seconds)
        return self._save_analysis(ctx, "highlights", {"highlights": picks, "signals": signals, "clip_seconds": p.clip_seconds,
                                                       "method": "z-scored audio energy, scene cuts and speech density"},
                                   f"Picked {len(picks)} highlight(s) from {signals['scene_cuts']} cuts, "
                                   f"{signals['audio_seconds']} s of audio and {signals['transcript_segments']} transcript segments")

    def _short(self, ctx: "TaskContext") -> bool:
        from rendergrid.media.highlights import retime
        from rendergrid.speech.transcribe import to_srt
        p = ctx.params
        picks, signals = self._pick_highlights(ctx, max(1, p.max_seconds // p.clip_seconds), p.clip_seconds)
        if not picks:
            raise VerificationError("No highlights could be selected from this video")
        with SessionLocal() as db:
            has_audio = bool(db.get(MediaAsset, db.get(Job, ctx.job_id).input_asset_id).audio_codec)
        parts, labels = [], []
        for i, w in enumerate(picks):
            parts.append(f"[0:v]trim=start={w['start']:.3f}:end={w['end']:.3f},setpts=PTS-STARTPTS[v{i}]")
            if has_audio:
                parts.append(f"[0:a]atrim=start={w['start']:.3f}:end={w['end']:.3f},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[v{i}]" + (f"[a{i}]" if has_audio else ""))
        graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(picks)}:v=1:a={1 if has_audio else 0}[cv]" + ("[ca]" if has_audio else "")
        post = []
        if p.vertical:
            post.append("crop='min(iw,ih*9/16)':ih,scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2")
        segments = self._transcript_for_input(ctx)
        cues = retime(segments, picks) if (p.subtitles and segments) else []
        if cues:
            srt = ctx.job_dir / "short.srt"
            srt.write_text(to_srt(cues))
            from rendergrid.media.ops import _safe
            post.append(f"subtitles=filename={_safe(srt)}:force_style='FontSize=14,Outline=2,MarginV=60'")
        graph += ";[cv]" + (",".join(post) if post else "null") + "[outv]"
        partial = ctx.partial("output", ".mp4", self.id)
        cmd = [*ffmpeg._base(self.settings.ffmpeg_threads), "-i", str(ctx.src), "-filter_complex", graph, "-map", "[outv]",
               *(["-map", "[ca]", "-c:a", "aac", "-b:a", "128k"] if has_audio else []),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
               *ffmpeg.PROGRESS_ARGS, str(partial)]
        total = sum(w["end"] - w["start"] for w in picks)
        elapsed = self._run(ctx, cmd, duration=total)
        info = verify_video(partial, total)
        if p.vertical and (info.width, info.height) != (720, 1280):
            raise VerificationError(f"Expected a 720×1280 vertical video, got {info.width}×{info.height}")
        (ctx.job_dir / "short.json").write_text(json.dumps({"clips": picks, "signals": signals, "subtitle_cues": len(cues)}, indent=1))
        return self._finish_single(ctx, partial, "output.mp4", "video/mp4", info, elapsed,
                                   f"Short video: {len(picks)} highlight(s), {total:.1f}s"
                                   f"{', vertical 9:16' if p.vertical else ''}{f', {len(cues)} subtitle cues' if cues else ''}")

    # ---- Phase 6: speech --------------------------------------------------------------------
    def _speech(self, ctx: "TaskContext", language: str, share: float = 1.0):
        """Run Whisper on the input, reporting progress (scaled to ``share``) and stopping
        between segments if the job is cancelled or this worker loses its lease."""
        from rendergrid.speech import transcribe as stt

        duration = ctx.src_duration or 0
        last = [0.0]

        def on_segment(done_s: float) -> bool:
            if time.monotonic() - last[0] < 2.0:
                return True
            last[0] = time.monotonic()
            with SessionLocal() as db:
                if svc.job_should_stop(db, ctx.job_id):
                    raise FFmpegCancelled("job was cancelled during transcription")
                if not svc.extend_lease(db, ctx.task.id, self.id):
                    return False
                if duration:
                    svc.set_progress(db, ctx.task.id, self.id, round(min(1.0, done_s / duration) * share, 4))
            return True

        try:
            return stt.transcribe(ctx.src, language=None if language == "auto" else language, on_segment=on_segment)
        except (stt.ModelMissing, stt.TooSlow) as exc:  # deterministic: retrying would do the same
            raise VerificationError(str(exc)) from exc

    def _save_transcript(self, db, ctx: "TaskContext", t, language: str) -> Transcript:
        from rendergrid.speech.transcribe import to_srt, to_vtt
        (ctx.job_dir / "transcript.json").write_text(json.dumps(
            {"language": t.language, "language_probability": t.language_probability, "duration_s": t.duration_s,
             "model": t.model, "segments": t.segments}, ensure_ascii=False, indent=1))
        (ctx.job_dir / "transcript.srt").write_text(to_srt(t.segments))
        (ctx.job_dir / "transcript.vtt").write_text(to_vtt(t.segments))
        job = db.get(Job, ctx.job_id)
        row = Transcript(job_id=ctx.job_id, asset_id=job.input_asset_id, owner_id=job.owner_id, language=t.language,
                         language_probability=t.language_probability, requested_language=language,
                         duration_s=t.duration_s, model=t.model, segments=t.segments, text=t.text,
                         word_count=len(t.text.split()), processing_s=t.processing_s, quality=t.quality,
                         files_rel=ctx.job_dir_rel)
        db.add(row)
        return row

    def _transcribe(self, ctx: "TaskContext") -> bool:
        from rendergrid.speech.transcribe import Stopped
        p: TranscribeParams = ctx.params
        try:
            t = self._speech(ctx, p.language)
        except Stopped:
            return False
        if not self._still_owner(ctx):
            return False
        rtf = t.processing_s / t.duration_s if t.duration_s else 0
        with SessionLocal() as db:
            self._save_transcript(db, ctx, t, p.language)  # committed together with the completion below
            return svc.complete_task(
                db, self.r, ctx.task, self.id, output_path=None, output_bytes=None,
                message=(f"Transcribed {t.duration_s:.1f}s of audio in {t.processing_s:.1f}s ({rtf:.2f}× real time) "
                         f"on {self.id}: {len(t.segments)} segments, language {t.language} "
                         f"(p={t.language_probability:.2f})" if t.segments else
                         f"No speech detected in {t.duration_s:.1f}s of audio (language guess {t.language})"))

    def _subtitles(self, ctx: "TaskContext") -> bool:
        from rendergrid.speech.transcribe import Stopped, to_srt
        p: SubtitleParams = ctx.params
        with SessionLocal() as db:
            job = db.get(Job, ctx.job_id)
            q = select(Transcript).where(Transcript.asset_id == job.input_asset_id).order_by(Transcript.created_at.desc())
            if p.language != "auto":
                q = q.where(Transcript.language == p.language)
            existing = db.scalars(q.limit(1)).first()
        new_t = None
        if existing is not None:
            segments, how = existing.segments, f"reused transcript {str(existing.id)[:8]}"
        else:
            try:
                new_t = self._speech(ctx, p.language, share=0.5)
            except Stopped:
                return False
            segments, how = new_t.segments, f"transcribed in {new_t.processing_s:.1f}s"
        if not segments:
            raise VerificationError("No speech was detected, so there is nothing to subtitle")
        srt = ctx.job_dir / "subtitles.srt"
        srt.write_text(to_srt(segments))
        partial = ctx.partial("output", ".mp4", self.id)
        cmd = ffmpeg.build_burn_subtitles_cmd(ctx.src, srt, partial, p.font_size, p.crf, self.settings.ffmpeg_threads)
        elapsed = self._run(ctx, cmd, duration=ctx.src_duration)
        info = verify_video(partial, ctx.src_duration)
        if not self._still_owner(ctx):
            return False
        final = ctx.job_dir / "output.mp4"
        partial.replace(final)
        asset = output_asset(final, f"{ctx.job_dir_rel}/output.mp4", info)
        asset.video_frames = count_video_frames(final)
        with SessionLocal() as db:
            if new_t is not None:
                self._save_transcript(db, ctx, new_t, p.language)
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=asset.stored_path,
                                     output_bytes=asset.size_bytes, output_frames=asset.video_frames, output_asset=asset,
                                     message=f"Burned {len(segments)} subtitle cues into the video ({how}; "
                                             f"encode {elapsed:.1f}s); output verified")

    def _segment(self, ctx: "TaskContext") -> bool:
        p = ctx.task.params
        name = f"seg_{ctx.task.seq:04d}.mp4"
        partial = ctx.partial(f"seg_{ctx.task.seq:04d}", ".mp4", self.id)
        cmd = ffmpeg.build_segment_cmd(ctx.src, partial, ctx.params, self.settings.ffmpeg_threads,
                                       start_frame=p["start_frame"], frame_count=p["frame_count"],
                                       rate=Fraction(p["rate"]))
        self._run(ctx, cmd, frames=p["frame_count"])
        frames = count_video_frames(partial)
        if frames != p["frame_count"]:
            raise VerificationError(f"Segment {ctx.task.seq} has {frames} frames, expected {p['frame_count']}")
        if not self._still_owner(ctx):
            return False
        final = ctx.job_dir / name
        partial.replace(final)  # atomic: a segment file is either complete or absent
        with SessionLocal() as db:
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=f"{ctx.job_dir_rel}/{name}",
                                     output_bytes=final.stat().st_size, output_frames=frames)

    def _audio(self, ctx: "TaskContext") -> bool:
        partial = ctx.partial("audio", ".m4a", self.id)
        cmd = ffmpeg.build_audio_cmd(ctx.src, partial, ctx.params, self.settings.ffmpeg_threads)
        self._run(ctx, cmd, duration=ctx.src_duration)
        try:
            info = probe(partial)
        except ProbeError as exc:
            raise VerificationError(f"Audio output unreadable: {exc}") from exc
        if not info.audio_codec or not info.duration_s:
            raise VerificationError("Audio output has no audio stream")
        if not self._still_owner(ctx):
            return False
        final = ctx.job_dir / "audio.m4a"
        partial.replace(final)
        with SessionLocal() as db:
            return svc.complete_task(db, self.r, ctx.task, self.id, output_path=f"{ctx.job_dir_rel}/audio.m4a",
                                     output_bytes=final.stat().st_size)

    def _assemble(self, ctx: "TaskContext") -> bool:
        with SessionLocal() as db:
            parts = list(db.scalars(select_segments(ctx.job_id)))
            audio = db.scalar(select_audio(ctx.job_id))
        expected_total = ctx.task.params["total_frames"]
        if len(parts) != ctx.task.params["segments"] or any(t.status != "completed" for t in parts):
            raise VerificationError("Not all segments are complete")
        names = []
        for t in parts:  # checkpoint integrity: every segment must still be on disk and complete
            path = storage.resolve(t.output_path)
            if not path.is_file() or path.stat().st_size != t.output_bytes:
                raise VerificationError(f"Segment {t.seq} is missing or changed on disk")
            names.append(path.name)
        if sum(t.output_frames or 0 for t in parts) != expected_total:
            raise VerificationError("Segment frame counts do not add up to the source frame count")

        list_path = ctx.job_dir / "segments.txt"
        ffmpeg.write_concat_list(list_path, names)
        audio_path = storage.resolve(audio.output_path) if audio is not None else None
        partial = ctx.partial("output", ".mp4", self.id)
        self._run(ctx, ffmpeg.build_assemble_cmd(list_path, audio_path, partial), duration=ctx.src_duration)

        info = verify_video(partial, ctx.src_duration)
        frames = count_video_frames(partial)
        if frames != expected_total:
            raise VerificationError(f"Assembled output has {frames} frames, source has {expected_total}")
        if ctx.task.params.get("has_audio") and not info.audio_codec:
            raise VerificationError("Assembled output is missing its audio track")
        if not self._still_owner(ctx):
            return False
        final = ctx.job_dir / "output.mp4"
        partial.replace(final)
        asset = output_asset(final, f"{ctx.job_dir_rel}/output.mp4", info)
        asset.video_frames = frames
        with SessionLocal() as db:
            ok = svc.complete_task(
                db, self.r, ctx.task, self.id, output_path=asset.stored_path, output_bytes=asset.size_bytes,
                output_frames=frames, output_asset=asset,
                message=f"Assembled {len(parts)} segments{' + audio' if audio_path else ''}: "
                        f"{frames}/{expected_total} frames, output verified")
        if ok:  # intermediate files are no longer needed once the verified output exists
            for name in names:
                (ctx.job_dir / name).unlink(missing_ok=True)
            list_path.unlink(missing_ok=True)
            if audio_path:
                audio_path.unlink(missing_ok=True)
        return ok

    # ---- main loop -----------------------------------------------------------------
    def run(self) -> None:
        hb = threading.Thread(target=self._heartbeat_loop, daemon=True)
        hb.start()
        sqs = None
        if self.settings.queue_mode == "sqs":
            sqs = self._connect_sqs()
        log.info("worker %s started (ffmpeg threads=%s, dispatch %s)", self.id, self.settings.ffmpeg_threads,
                 self.settings.queue_mode)
        try:
            while not self.stop.is_set():
                try:
                    if queue.drain_requested(self.r, self.id):
                        log.info("drain requested by controller; exiting after no task in progress")
                        self.stop.set()
                        break
                    self.maybe_reap()
                    if self.settings.queue_mode == "sqs":
                        if sqs is None:
                            sqs = self._connect_sqs()
                            continue
                        # Long poll for the full 20 s (SQS maximum): idle workers then cost ~3 requests/min.
                        try:
                            self.process_sqs(sqs)
                        except Exception as exc:
                            from rendergrid.cloud.credentials import CredentialsUnavailable
                            from rendergrid.cloud.queues import QueueError
                            if not isinstance(exc, (CredentialsUnavailable, QueueError)):
                                raise
                            log.warning("SQS unavailable (%s); retrying in 15 s", exc)
                            sqs = None
                            self.stop.wait(15)
                    elif self.process_next() is None:
                        queue.wait_for_bell(self.r, timeout=2)
                except Exception:
                    log.exception("worker loop error; backing off")
                    self.stop.wait(2)
        finally:
            self._hb_stop.set()
            hb.join(timeout=5)
            self.r.delete(queue.WORKER_KEY_PREFIX + self.id)
            log.info("worker %s stopped", self.id)

    def drain(self, max_tasks: int = 1000) -> int:
        """Run runnable tasks in-process until none are left (used by tests)."""
        n = 0
        while n < max_tasks:
            if self.process_next() is None:
                with SessionLocal() as db:
                    svc.reap(db, self.r)
                if self.process_next() is None:
                    return n
            n += 1
        return n


class TaskContext:
    def __init__(self, task: Task, job_id: uuid.UUID, src: Path, src_duration: float | None, src_name: str,
                 params, job_dir_rel: str):
        self.task, self.job_id, self.src, self.src_duration = task, job_id, src, src_duration
        self.src_name, self.params, self.job_dir_rel = src_name, params, job_dir_rel
        self.job_dir = storage.resolve(job_dir_rel)
        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.scratch: list[Path] = []

    def partial(self, stem: str, ext: str, worker_id: str) -> Path:
        # Unique per worker so a stale worker can never write into the new owner's file.
        p = self.job_dir / f"{stem}.{worker_id[-6:]}.partial{ext}"
        self.scratch.append(p)
        return p


def select_segments(job_id: uuid.UUID):
    return select(Task).where(Task.job_id == job_id, Task.kind == "video_segment").order_by(Task.seq)


def select_audio(job_id: uuid.UUID):
    return select(Task).where(Task.job_id == job_id, Task.kind == "audio", Task.status == "completed")


def verify_video(path: Path, src_duration: float | None):
    if not path.exists() or path.stat().st_size == 0:
        raise VerificationError("FFmpeg produced no output file")
    try:
        info = probe(path)
    except ProbeError as exc:
        raise VerificationError(f"Output is not readable: {exc}") from exc
    if not info.has_video or not info.duration_s:
        raise VerificationError("Output has no video stream")
    if src_duration:
        tolerance = max(1.0, 0.02 * src_duration)
        if abs(info.duration_s - src_duration) > tolerance:
            raise VerificationError(f"Output duration {info.duration_s:.2f}s differs from input {src_duration:.2f}s")
    return info


def output_asset(final: Path, rel: str, info) -> MediaAsset:
    asset = MediaAsset(id=uuid.uuid4(), kind="output", original_filename="", stored_path=rel,
                       content_type="video/mp4", size_bytes=final.stat().st_size,
                       sha256=storage.sha256_file(final))
    apply_probe(asset, info)
    return asset


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    worker = Worker()

    def handle(signum, _frame):
        log.info("signal %s received; finishing current task then stopping", signum)
        worker.stop.set()

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    worker.run()


if __name__ == "__main__":
    main()
