# RenderGrid AI — Architecture

Status: Phases 1–2 implemented. Later phases are described as plans and labelled as such.

## 1. Context and constraints

Everything runs on one MacBook Air M4 (16 GB unified memory, 10 cores, arm64) under Docker Desktop.
Measured on 2026-11-26:

| Resource | Value | Note |
|---|---|---|
| Docker VM memory | 8 GiB (7.75 GiB usable) | spec target is 6 GiB; heavy tests are kept bounded |
| Docker VM CPUs | 10 | |
| Free host disk | ~61–65 GiB | |
| Ollama | 0.40.17, `qwen2.5:3b` installed | reachable from containers at `host.docker.internal:11434` |
| Cold-load inference | 2.3 s for a 2-token reply | measured from the host |
| RenderGrid idle footprint | ~205 MiB across 5 containers | `docker stats`, Phase 1 stack |

"Distributed" in this project means **container-level** distribution on a single physical host.
Workers are isolated processes with their own resource limits and failure domains, but they share
one CPU, one memory pool and one disk. Results do not prove multi-machine scalability, and the
documentation says so wherever it matters.

## 2. Topology

```
 Browser ──► frontend (Next.js, :3000) ─┐            rg-edge network
     │                                   │
     └──── XHR/fetch ──► api (FastAPI, 127.0.0.1:8100) ──► Ollama on macOS host (probe only)
                            │        │
                 rg-data (internal, no published ports)
                            │        │
                       postgres   redis  ◄── worker (python -m rendergrid.worker)
                            └── rg-media volume (/data) shared by api + worker ──┘
```

| Service | Image | Limits | Published |
|---|---|---|---|
| postgres | postgres:16 | 512 MiB, 1 CPU | no |
| redis | redis:7 (AOF, noeviction, 96 MiB) | 160 MiB, 0.5 CPU | no |
| api | rendergrid/python:dev | 768 MiB, 1 CPU | 127.0.0.1:8100 |
| worker × 1–3 | rendergrid/python:dev | 1 GiB, 2 CPU, FFmpeg threads = 2 each | no |
| frontend | rendergrid/frontend:dev (Next standalone) | 384 MiB, 1 CPU | 127.0.0.1:3000 |

The worker sits only on the internal network: it can reach Postgres and Redis and nothing else.
No container mounts the Docker socket.

## 3. Key decisions

### ADR-1: Modular monolith with a custom queue, not Celery

**Decision.** One Python package serves both the API and the worker. Dispatch uses a Redis list
plus Postgres row state; Celery is not used.

**Why.** Phases 2–5 need things Celery hides or makes awkward: explicit leases, worker heartbeats
the UI can display, fencing tokens, a visible dead-letter state, and controller-driven scaling
decisions based on queue depth. The custom design is about 150 lines, fully testable, and its
behaviour can be explained in a viva. Celery would add a broker protocol, a result backend and
prefetch semantics that would then need to be disabled or worked around.

**Trade-off.** We own the correctness of retries and recovery. Tests cover the risky paths
(duplicate delivery, cancellation, lease expiry, fencing, max attempts).

### ADR-2: Postgres is the source of truth; Redis is a wake-up channel

*(Phase 2 moved leases, attempts and claims from jobs to tasks; the mechanics below apply per task.)*

- `POST /jobs` commits the row, then `RPUSH`es the ID. A worker never sees an uncommitted job.
- A worker `BLPOP`s an ID, then must win
  `UPDATE jobs SET status='running', worker_id=…, attempts=attempts+1, lease_expires_at=now()+30s WHERE id=… AND status='queued' AND NOT cancel_requested`.
  Losing that race, or receiving a duplicate ID, is a harmless no-op. This makes dispatch idempotent.
- While running, the heartbeat thread renews the lease every 5 s and publishes
  `rg:worker:<id>` (hash, TTL 15 s) for the UI.
- Every progress or terminal write is fenced: `WHERE id=… AND worker_id=<me> AND status='running'`.
  A worker whose lease expired cannot overwrite the result of the worker that took over.
- **Reaper** (whichever worker holds `rg:lock:reaper`, every 15 s):
  - It requeues expired leases while `attempts < max_attempts` (default 3), and marks them failed after that.
  - It re-dispatches queued jobs older than 60 s that are missing from Redis, which covers a Redis data loss.
- FFmpeg non-zero exits and output-verification failures are **not retried**: the input is
  deterministic, so a retry would fail the same way. Only infrastructure failures (worker death,
  lost lease) are retried.

Verified live on 2026-11-26. Docker Desktop was shut down mid-encode (a SIGTERM to Docker Desktop
from outside RenderGrid). After restart the job was requeued by the reaper, reclaimed and
completed on attempt 2, and its timeline recorded each step.

### ADR-3: Safe media handling

- Upload: stream to `/data/uploads/<uuid>/source<ext>` with a byte limit (default 500 MB), computing
  SHA-256 on the way. The extension must be on an allowlist, and the file must contain a
  decodable video stream with a positive duration according to ffprobe. Anything else is deleted
  and rejected (413, 415 or 422).
- Multipart spooling uses `TMPDIR=/data/tmp`, so big uploads never fill the container layer.
- FFmpeg is invoked with an argument list. Every option comes from an allowlisted Pydantic model.
  The only computed filter string is built from an integer.
- Output goes to `output.partial.mp4`. Before it is atomically renamed and recorded, it is probed
  to confirm a video stream exists and its duration is within max(1 s, 2%) of the input. A
  checksum is stored for the output too.
- Downloads use Starlette's `FileResponse`, which supports HTTP Range for in-browser seeking.

### ADR-4: Frontend talks to the API directly

The browser calls `http://localhost:8100` with CORS restricted to the app's origin. We do not proxy
through Next.js rewrites, which buffer or limit large multipart bodies. The API is still bound to
127.0.0.1 only.

### ADR-5: Honest monitoring

The Command Center shows only measured values: job counts from Postgres, the queue length from
Redis, workers from heartbeat keys, and storage from `statvfs` on the media volume. The storage
figure is labelled as the **Docker VM** volume, not the macOS disk. The AI status comes from a real
`GET /api/tags` probe with a measured latency. Container CPU and memory are shown as
*not available* until the Phase 3 controller reads Docker stats.

### ADR-6: Frame-exact segmentation by seeking, not by pre-splitting (Phase 2)

**Decision.** A segmented job never cuts the source into files. Each `video_segment` task seeks
into the shared source to half a frame before its first frame, and encodes exactly
`frame_count` frames (`-ss … -i src -frames:v n -an`). Segment boundaries are whole frames,
computed from the exact packet count and the rational frame rate. Audio is a separate task that
encodes the whole track once. An `assemble` task joins the segments with the concat demuxer
(stream copy, no re-encode) and muxes the audio.

**Why.**
- Stream-copy splitting (`-f segment`) can only cut at the source's keyframes. Those are
  unknown and often 8–10 s apart, so segment sizes would be uneven and sometimes there would be
  just one segment.
- Pre-splitting with re-encoding would add a full serial pass before any parallel work starts.
- Seeking keeps every segment independent, and lets any worker start any segment immediately.
- Splitting AAC per segment would leave encoder-priming gaps (audible clicks, A/V drift) at
  every join. Encoding audio once avoids that.

**Integrity.**
- Each segment's packet count must equal its planned frame count.
- Segment frame counts must add up to the source's frame count before assembly runs.
- The assembled file must contain exactly the source's frame count, its duration must be within
  max(1 s, 2%) of the source, and it must have audio if the source did.
- Variable-frame-rate sources are rejected for segmentation (HTTP 422) because frame-exact
  boundaries are not well defined for them.

**Trade-offs.**
- Each segment decodes from the keyframe before its start, so some decode work is repeated.
- The x264 rate control restarts at every segment, so segmented output can be slightly larger
  than single-pass output at the same CRF.
- Both effects are measured, not assumed (see §5 and `docs/phase-2-report.md`).

### ADR-7: Failure semantics (Phase 2)

| Failure | Classification | Handling |
|---|---|---|
| Worker container dies / stops renewing lease | transient | reaper requeues with backoff 2ˢ (s = attempts), ≤ 3 attempts |
| FFmpeg killed by a signal (e.g. cgroup OOM) | transient | retry with backoff |
| Unexpected worker exception (DB/disk hiccup) | transient | retry with backoff |
| FFmpeg exit code > 0, timeout, verification failure | deterministic | task → `dead` immediately |
| Retries exhausted | — | task → `dead` |

A dead task fails its job and closes its unfinished tasks. Completed tasks and their files are
kept. `POST /jobs/{id}/retry` resets only dead and cancelled tasks, so the job resumes from that
checkpoint. Pause stops new claims while letting running tasks finish (a task-boundary checkpoint).
Cancel ends the job immediately, and every running FFmpeg process notices within about 1 s and is
terminated. Every write by a worker whose lease was taken over is rejected (fencing), and partial
files are named per worker, so a stale worker can never corrupt the new owner's output.

## 4. Data model

- `media_assets`: id, kind (`upload` | `output`), display name, stored_path (relative, unique),
  size, sha256, probe summary (duration, dimensions, fps, codecs, bitrate, container), and a
  bounded raw probe as JSONB.
- `jobs`: id, type, status, params (JSONB), input and output asset FKs, progress, attempts and
  max_attempts, cancel_requested, worker_id, lease_expires_at, error, and timestamps.
- `tasks` (Phase 2): id, job_id, kind (`transcode` | `video_segment` | `audio` | `assemble`), seq,
  status, params (frame range and rate), weight (share of job progress), progress, attempts and
  max_attempts, worker_id, lease_expires_at, available_at (retry backoff), error, and output path,
  bytes and frames. `(job_id, kind, seq)` is unique, which makes the task set idempotent.
- `job_events`: append-only timeline per job (created, claimed, ffmpeg_started, completed, failed,
  cancelled, requeued, …). Phases 3 and 5 build the audit log and recovery metrics on top of it.

## 5. Measured behaviour (Phase 2)

On this MacBook Air M4, encoding a 40 s 1080p clip with the `medium` preset:
- Splitting the job into segments costs about 10% more total work than encoding it in one pass.
- 2 workers give only about a 1.1× speedup.
- 3 workers give about a 1.5× speedup.

The reason is that containers on one machine share the same CPU. The M4 Air has 4 performance and
6 efficiency cores and no fan, so the more FFmpeg processes run at once, the slower each one goes.
Full numbers and method are in `docs/phase-2-report.md`. They are measurements from this machine,
not a claim about multi-machine scaling.

## 6. Planned evolution (not implemented)

| Phase | Architectural change |
|---|---|
| 3 | `controller` service, the only component with Docker access. It sits behind a socket proxy restricted to container list/create/start/stop on resources labelled `com.rendergrid.role=media-worker`. Scaling uses queue depth plus CPU and memory, with hysteresis and cooldown, between 1 and 3 workers. Docker stats feed the Command Center. |
| 4 | Ollama client with one concurrent request, a 4096-token context, a timeout and keep-alive. Context builders pass structured, size-bounded facts from the DB. LLM output must validate against strict schemas (workflow DAG) before any user-approved execution. |
| 5 | Visual DAG builder (React Flow), Chaos Lab (stops only labelled test workers, with user confirmation), Benchmark Lab (stored, timestamped runs with CSV and HTML export), cost model with user-entered prices (always labelled hypothetical), authentication and RBAC, and audit log. |
| 6 | Optional local Whisper transcription and transcript-grounded Q&A, one heavy AI task at a time. |
