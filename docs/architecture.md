# RenderGrid AI — Architecture

Status: Phase 1 implemented. Later phases are described as plans and labelled as such.

## 1. Context and constraints

Everything runs on one MacBook Air M4 (16 GB unified memory, 10 cores, arm64) under Docker Desktop.
Measured on 2026-11-26:

| Resource | Value | Note |
|---|---|---|
| Docker VM memory | 8 GiB (7.75 GiB usable) | shared with other projects already running on this host |
| Docker VM CPUs | 10 | |
| Free host disk | ~61–65 GiB | |
| Ollama | 0.40.17, `qwen2.5:3b` installed | reachable from containers at `host.docker.internal:11434` |
| Cold-load inference | 2.3 s for a 2-token reply | measured from the host |
| RenderGrid idle footprint | ~205 MiB across 5 containers | `docker stats`, Phase 1 stack |

"Distributed" in this project means **container-level** distribution on a single physical host.
Workers are isolated processes with their own resource limits and failure domains, but they share
one CPU, one memory pool and one disk. Results do not prove multi-machine scalability, and the
documentation says so wherever it matters.

## 2. Phase 1 topology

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
| worker | rendergrid/python:dev | 1 GiB, 2 CPU, FFmpeg threads = 2 | no |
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

## 4. Data model (Phase 1)

- `media_assets`: id, kind (`upload` | `output`), display name, stored_path (relative, unique),
  size, sha256, probe summary (duration, dimensions, fps, codecs, bitrate, container), and a
  bounded raw probe as JSONB.
- `jobs`: id, type, status, params (JSONB), input and output asset FKs, progress, attempts and
  max_attempts, cancel_requested, worker_id, lease_expires_at, error, and timestamps.
- `job_events`: append-only timeline per job (created, claimed, ffmpeg_started, completed, failed,
  cancelled, requeued, …). Phases 3 and 5 build the audit log and recovery metrics on top of it.

## 5. Planned evolution (not implemented)

| Phase | Architectural change |
|---|---|
| 2 | `tasks` table (segment-level work items under a job). Split with `-f segment` at keyframes, encode segments in parallel, concat with the demuxer using identical encoder params, verify, then assemble. The dead-letter state becomes visible. Checkpointing keeps completed segments. |
| 3 | `controller` service, the only component with Docker access. It sits behind a socket proxy restricted to container list/create/start/stop on resources labelled `com.rendergrid.role=media-worker`. Scaling uses queue depth plus CPU and memory, with hysteresis and cooldown, between 1 and 3 workers. Docker stats feed the Command Center. |
| 4 | Ollama client with one concurrent request, a 4096-token context, a timeout and keep-alive. Context builders pass structured, size-bounded facts from the DB. LLM output must validate against strict schemas (workflow DAG) before any user-approved execution. |
| 5 | Visual DAG builder (React Flow), Chaos Lab (stops only labelled test workers, with user confirmation), Benchmark Lab (stored, timestamped runs with CSV and HTML export), cost model with user-entered prices (always labelled hypothetical), authentication and RBAC, and audit log. |
| 6 | Optional local Whisper transcription and transcript-grounded Q&A, one heavy AI task at a time. |
