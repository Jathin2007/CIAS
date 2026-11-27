# Phase 2 report: distributed execution

Date: 2026-11-27 · Branch: `phase-2/distributed` · Version 0.2.0

## Summary

A video can now be split into frame-exact segments. Up to three worker containers encode those
segments in parallel, and the result is assembled without re-encoding. The assembled output was
verified to contain exactly the source's frame count, with audio.

Recovery was tested on real failures:
- **Docker Desktop shut down mid-job.** Recovery was automatic, and the segments that were
  already finished were reused.
- **A worker container was killed with SIGKILL.** Its segment was retried on another worker,
  and the job completed.

Speedups were measured on this MacBook Air M4 and are reported as measured. With 3 workers,
segmented encoding is about 1.5× faster than single-pass encoding. With 2 workers it is about
1.1× faster. With 1 worker it is about 10% slower.

## What was built

| Area | Delivered |
|---|---|
| Data model | `tasks` table. Each job is a set of tasks, and `(job_id, kind, seq)` is unique. Migration `0002` keeps the Phase 1 data. |
| Segmentation | Exact frame count (packet count) and rational frame rate. Boundaries are whole frames. Variable-frame-rate sources are rejected (HTTP 422). |
| Segment encoding | Seek half a frame before the first frame, encode exactly *n* frames, video only. Every segment uses identical encoder arguments. |
| Audio | One task encodes the whole track, so there are no AAC gaps at the joins. |
| Assembly | Concat demuxer with stream copy, plus an audio mux. Checks: per-segment frame counts, their sum, output frame count = source frame count, duration within max(1 s, 2%), and audio present when the source had audio. Intermediate files are deleted after a verified assembly. |
| Distribution | A Redis list carries task IDs. Workers claim tasks atomically in Postgres. Leases are 30 s, renewed every 5 s, and every write is fenced on lease ownership. |
| Retries | Exponential backoff (2ˢ, where s = attempts), up to 3 attempts. FFmpeg killed by a signal or an unexpected worker error is retried. An FFmpeg exit code > 0, a timeout or a failed verification is dead-lettered immediately. |
| Dead letter | `GET /tasks/dead`. A dead task fails its job. `POST /jobs/{id}/retry` resumes from the checkpoint: completed tasks are kept and only dead or cancelled tasks are reset. |
| Control | Pause and resume take effect at task boundaries. Cancel closes all tasks and stops running FFmpeg processes within about 1 s. |
| Progress | Each task reports progress from FFmpeg's frame counter. Job progress is weighted by frames. |
| UI | Execution-mode selector, segment map coloured by worker, per-worker timeline with measured concurrency, task table, dead-letter view, and pause/resume/retry/cancel buttons. |
| Scripts | `workers.sh` (1–3 workers), `compare-strategies.sh` (measured comparison), and `smoke-test.sh` (`SMOKE_STRATEGY=segmented`). |

## Tests

- **pytest: 37 passed.** These run against real Postgres, Redis and FFmpeg. New Phase 2 coverage:
  - the segment plan covers every frame exactly once
  - frame-exact segment encoding with lossless concat
  - a segmented flow on two workers, with and without audio
  - idempotent duplicate dispatch
  - lease expiry with fencing, and the checkpoint keeping finished segments
  - retries exhausted → dead letter → retry from checkpoint
  - a deterministic failure (no retry) versus a transient failure (retried with backoff)
  - pause and resume, cancel when queued, and cancel of a running FFmpeg process
  - rejection of variable-frame-rate sources, and the concat-list name check
- **Smoke test, live stack, 3 workers:** passed for both strategies. For the segmented strategy:
  - 6 tasks ran on 3 workers
  - 240 of 240 frames were preserved
  - audio was present
  - HTTP Range playback worked
- **Typecheck:** `tsc --noEmit` passes, and the production frontend build succeeds.
- **Browser check:** the job page for the crash test (`8960374a`) renders the segment map, the
  retry mark, the worker timeline, the task table and the output player from live data.

## Failure recovery, observed on the real stack

**1. Docker Desktop shut down mid-job (2026-11-26, job `8c47f62b`, 1080p, 7 segments).**
- Segments 0–2 had completed when Docker stopped, and 3 more were running.
- After restart, the reaper requeued the 3 running segments (attempt 2/3).
- New worker processes encoded them and the remaining segment.
- Assembly produced 1200 of 1200 frames with audio.
- Completed segments were not re-encoded.

**2. Worker killed with SIGKILL (2026-11-27, job `8960374a`, 3 workers).**
- `docker kill rendergrid-worker-1` ran at 09:19:36 while that worker was encoding segment 0.
- At 09:20:10 (34 s later) the reaper requeued the segment. That delay is the 30 s lease plus
  up to 5 s for the reaper's next tick.
- Another worker re-encoded the segment on attempt 2.
- The job completed 46 s after the kill, with 1200 of 1200 frames and audio.
- The killed container stayed down. Automatic replacement belongs to the Phase 3 controller.

## Measurements

Input: a 40 s synthetic 1080p30 clip with AAC audio, 100 MB, 1200 frames.
Settings: libx264 `medium`, CRF 26, AAC 96k, 6 s segments, 2 FFmpeg threads per worker, and up to
2 CPUs and 1 GiB per container.
Environment: MacBook Air M4 (4 performance + 6 efficiency cores, no fan); Docker Desktop VM with
10 CPUs and 8 GiB.
Wall time is measured from job creation to job completion. Task-time is the sum of all task
durations. Every job ID can be looked up in the database.

| Workers | Strategy | Wall time (runs) | Task-time | Output | Jobs |
|---|---|---|---|---|---|
| 3 | single | 35.74 s, 28.53 s | 35.7, 28.5 s | 19.09 MB | `f7fccbc0`, `c493d01d` |
| 3 | segmented | **19.42 s, 20.99 s** | 52.8, 54.5 s | 19.06 MB | `1057aa1b`, `6cc151b7` |
| 2 | single | 28.31 s, 41.80 s | 28.3, 41.8 s | 19.09 MB | `46762c89`, `61833f94` |
| 2 | segmented | **26.90 s, 27.12 s** | 51.1, 51.2 s | 19.06 MB | `d99d1483`, `4081e895` |
| 1 | single | 30.06 s | 30.1 s | 19.09 MB | `71eb0b57` |
| 1 | segmented | 33.08 s | 32.9 s | 19.06 MB | `6c370459` |

All five single runs encode the same file on one worker, so the number of workers doesn't change
them. Their spread (28.3–41.8 s, median 30.1 s) comes from the laptop's thermal and background
state, not from the setup. Against that median:

| Workers | Segmented, mean | Speedup vs median single (30.1 s) |
|---|---|---|
| 1 | 33.1 s | 0.91× (10% slower) |
| 2 | 27.0 s | 1.11× |
| 3 | 20.2 s | 1.49× |

**Why the speedup is far below the number of workers.**
- **Splitting itself has a cost.** With one worker, segmented took 32.9 s of encoding against
  about 30 s for single (+10%). Each segment decodes from the keyframe before its start; this
  source has a keyframe every 250 frames, and segments are 180 frames. The separate audio and
  assembly steps add about 2 s more.
- **Containers compete for the same chip.** A segment takes about 4.4 s when it runs alone, but
  6.5–8.4 s when 2 or 3 run at once. That is why task-time rises from 33 s to 51–55 s. The
  M4 Air has only 4 performance cores, and extra parallel threads land on slower efficiency
  cores. The Air has no fan, so sustained multi-core load also lowers clock speeds.
- **Workers wait at the end.** With 7 segments on 2 workers, the last round has one idle worker,
  and assembly can only start after the slowest segment finishes.

**Conclusion.** On one fanless laptop, parallelism across containers helps only when enough
segments run at once to outweigh the contention and splitting overhead. That is the case here
with 3 workers and not with 2. These numbers come from one physical machine. They say nothing
about multi-machine scaling, where each worker would have its own CPU.

Reproduce:

```bash
./scripts/workers.sh 3
./scripts/compare-strategies.sh path/to/video.mp4 6 medium
```

## Incident: Docker Desktop terminated repeatedly (root cause found)

Between 2026-11-26 14:42 and 2026-11-27 09:09, Docker Desktop shut down 8 times. Each time its
backend logged `shutdown requested (cancel cause: terminated signal received)`.

**What it wasn't.**
- **Memory.** One shutdown happened with 55% of memory free.
- **RenderGrid.** One happened with Docker idle and no RenderGrid commands running.

**How it was found.** A process watcher was left running while Docker sat idle. It recorded the
Hermes agent gateway (a separate AI tool on this Mac) starting its WhatsApp bridge on port
**3000**, 1.6 s before Docker died.

**The mechanism.**
- Hermes's WhatsApp adapter frees its port by sending SIGTERM to every process that `lsof -ti :3000`
  returns.
- Port 3000 is RenderGrid's frontend, and on macOS the process holding a published container port
  is Docker Desktop's backend.
- The bridge fails to connect and retries on a loop, so every retry killed Docker.

**Fix (approved by the user).** In `~/.hermes/config.yaml`, set
`platforms → whatsapp → extra → bridge_port: 3300`, then restart the Hermes gateway. A backup of
the original config is at `~/.hermes/config.yaml.bak-before-port-3300`.

**Verification.** Docker then stayed up for the rest of the session, including the benchmarks and
the SIGKILL test. The watcher saw Hermes retry 3 times on port 3300 during that time without any
effect on Docker.

## Known limitations

- Workers are scaled by hand with `workers.sh`. Autoscaling, replacing failed workers, and a
  graceful drain on scale-down come with the Phase 3 controller. Today, a scale-down in the middle
  of a task relies on the lease expiring.
- Recovery takes up to about 35 s (30 s lease + 5 s reaper tick). A shorter lease would detect
  failures faster but cost more database writes.
- FFmpeg logs from parallel tasks are appended to one per-job file, so lines from different tasks
  can interleave. Each command is marked with a `$ ffmpeg …` header line.
- The worker timeline shows only each task's final attempt.
- Segmented output is about 0.2% smaller here, but x264 rate control restarts at every segment,
  so the difference can go either way on other content.
- Variable-frame-rate sources can only use the single strategy.
- Measurements use a synthetic test pattern. Real footage encodes differently; the method stays
  the same.

## Remaining before Phase 3

- None of the Phase 2 checklist is outstanding.
- The CI workflow has not run on GitHub yet. It runs on the next push.
