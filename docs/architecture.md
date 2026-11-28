# RenderGrid AI — Architecture

Status: Phases 1–4, 5A (hybrid S3 storage) and 5B (SQS dispatch) implemented. Later phases are described as plans and labelled as such.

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
 Browser ──► frontend (Next.js, :3000) ─┐                              rg-edge network
     │                                   │
     └──── XHR/fetch ──► api (FastAPI, 127.0.0.1:8100) ──► Ollama on macOS host (probe only)
                            │        │
                 rg-data (internal, no published ports)
                            │        │
                       postgres   redis  ◄── rendergrid-mw-* workers (1–3, created by the controller)
                            │        │
                            └─ controller ──► docker-proxy ──► /var/run/docker.sock
                                         rg-control (internal: controller ↔ proxy only)
   rg-media volume (/data) is shared by api and workers.
```

| Service | Image | Limits | Published |
|---|---|---|---|
| postgres | postgres:16 | 512 MiB, 1 CPU | no |
| redis | redis:7 (AOF, noeviction, 96 MiB) | 160 MiB, 0.5 CPU | no |
| api | rendergrid/python:dev | 768 MiB, 1 CPU | 127.0.0.1:8100 |
| worker × 1–3 (rendergrid-mw-*) | rendergrid/python:dev, created by the controller | 1 GiB, 2 CPU, PIDs 256, read-only root, no capabilities | no |
| controller | rendergrid/python:dev | 192 MiB, 0.5 CPU, read-only root | no |
| docker-proxy | tecnativa/docker-socket-proxy:v0.5.0 | 64 MiB, 0.25 CPU, read-only root | no |
| frontend | rendergrid/frontend:dev (Next standalone) | 384 MiB, 1 CPU | 127.0.0.1:3000 |

Workers sit only on the internal network: they can reach Postgres and Redis and nothing else.
Only `docker-proxy` mounts the Docker socket, and only the controller can reach the proxy.

## 3. Key decisions

### ADR-1: Modular monolith with a custom queue, not Celery

**Decision.** One Python package serves the API, the workers and the controller. Dispatch uses
Postgres row state; Celery is not used. In Phase 3 the Redis list became a doorbell only (see
ADR-9).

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

The Command Center shows only measured values:
- job and task counts from Postgres
- workers from heartbeat keys
- storage from `statvfs` on the media volume
- AI status from a real `GET /api/tags` probe with its measured latency
- since Phase 3, CPU and memory for the Docker VM (`/proc`) and for each container (Docker stats
  API), sampled by the controller

Every figure names its scope. Storage and CPU/memory describe the **Docker VM**, not macOS. macOS
host metrics are shown as unavailable because a container cannot observe them. If the controller
stops publishing, the UI says "controller offline" rather than showing stale numbers.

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

### ADR-8: The controller is the only component with Docker access (Phase 3)

Docker Engine access is equivalent to root on the host. RenderGrid restricts it in four layers:

1. **Socket.** Only `docker-proxy` mounts it. The proxy allows container endpoints, `/info`,
   `/_ping` and `/version`. It denies images, volumes, networks, `exec` start, build, system,
   swarm, secrets, plugins and events. It is on the internal `rg-control` network, which only
   the controller joins.
2. **Code.** `orchestration/docker_api.py` is the only Docker client. It offers list, inspect,
   stats, create-worker, stop, kill and remove, and nothing generic. Workers come from one
   hard-coded template:
   - unprivileged, all capabilities dropped, `no-new-privileges`
   - read-only root with a `noexec` `/tmp`, run as UID 10001
   - 1 GiB memory with no swap, 2 CPUs, 256 PIDs
   - only the media volume mounted, internal network only, no restart policy
   - environment copied from an allowlist
3. **Ownership.** Every stop, kill or remove first inspects the target. It refuses any container
   without the three `com.rendergrid.*` controller labels. Inherited `com.docker.compose.*`
   labels are blanked, so Compose never adopts or removes a worker.
4. **Reachability.** The controller has no ports and accepts no commands. It reads one validated
   policy row from Postgres. The API, the frontend and (in Phase 4) the language model can change
   only that row (autoscale, min 0–3, max 1–3).

**Limitation, stated plainly.** The proxy cannot inspect a create request's body. A compromised
controller could therefore still create a privileged container through it. Layer 2 is the real
guard against that.

### ADR-9: Scheduling lives in Postgres; autoscaling follows measured demand (Phase 3)

**Scheduler.** `claim_next` is one SQL statement:
- It orders tasks by job priority, then earliest deadline (EDF), then oldest job. Within a job it
  takes assembly first, then segments in order, then audio.
- It skips jobs already running `max_parallel` tasks. The mode sets the cap: economy 1,
  balanced 2, turbo 3.
- It locks the task and the job row with `FOR UPDATE … SKIP LOCKED`, then re-counts the job's
  running tasks. So concurrent workers cannot exceed a job's cap.

Redis is now only a doorbell that wakes idle workers; they also poll every 2 s.

**Demand.** demand = Σ over active jobs of min(max_parallel, running + runnable). The pool size
follows from the demand, the policy and resource guards. The rules are in `policy.py`:
- **Scale up:** one worker per tick, but not if the Docker VM would have less than 1.5 GiB free
  after adding one, or if VM CPU is at or above 90%. Replacements below the minimum are never
  blocked.
- **Scale down:** only after 30 s of surplus and a 30 s cooldown, and only by draining an idle
  worker. The worker exits after finishing; busy workers are never chosen.
- **Health:** a worker with no heartbeat 45 s after it started is killed and replaced. When a
  container exits unexpectedly, its tasks are released at once instead of waiting for the lease.

**Deadlines.** A segmented job is escalated to turbo when its remaining frames, divided by
(measured frames per second per worker × its cap), plus 5 s for assembly, times a 1.2 safety
factor, would end after its deadline. The frames-per-second figure comes from recently completed
segments. With no history, nothing is estimated and nothing is escalated.

**Limitation.** Priority is strict, so a steady stream of high-priority work can starve
low-priority jobs. Aging is not implemented.

### ADR-10: The language model proposes; the backend validates; the user approves (Phase 4)

A 3-billion-parameter local model is useful but unreliable. Live testing showed it inventing a CPU
figure, claiming to have changed a setting it cannot change, adding a policy change nobody asked
for, and mapping "720p" to a thumbnail. The design therefore never trusts its output:

| Layer | Mechanism |
|---|---|
| Input | Only facts from Postgres/Redis/the controller. Untrusted text is cleaned and placed inside `<data>` blocks declared to be data. Prompts and history are bounded for a 4096-token context. |
| Shape | Structured calls use Ollama's JSON-schema `format`, then strict Pydantic models. Malformed output → 502, recorded. |
| Meaning | Numbers in answers are checked against the facts; claims of having acted are flagged; diagnosis evidence is checked against the data sent; workflow plans are cross-checked against the request text. |
| Authority | Actions are an allowlist (worker policy, retry/cancel/pause/resume a job), validated against live state, limited to fields the user's words named, single-use and time-limited, executed only on approval, and audited. The model has no path to Docker, the controller, files or a shell. |
| Availability | One request at a time; 429 when busy, 503 when Ollama is down. Nothing else depends on it. |

### ADR-11: Hybrid cloud storage with a credential broker (Phase 5A)

**Modes.** `local`: everything on the Docker volume, no AWS involved, works offline. `s3`: FFmpeg still
reads and writes the volume (it needs local files), and every upload and output is also stored in a
private, versioned S3 bucket in ap-southeast-2. The provider interface (`cloud/object_store.py`:
`LocalObjectStore` / `S3ObjectStore`) lets the same application code run in both modes.

```
 Mac: ~/.aws (owner's `aws login` session, full access)
        │ read-only mount
   aws-broker ──AssumeRole──► rendergrid-app (S3 app/ prefix only, 1 h credentials)
        │ rg-cloud (internal) + bearer token
   api ─────────────► presigned URLs, diagnostics, version restore, evict/restore
   storage-sync ────► upload + verify new uploads/outputs (retries, crash recovery)
   workers / controller: no AWS settings, no internet (unchanged)
```

**Why a broker.** The owner's session has full account access and must not reach the application.
Long-lived access keys for an IAM user would have to sit in a file. The broker keeps the powerful
session in one small, read-only container with no published port. It hands out short-lived
credentials for a role whose permissions were verified live: 13 allowed/denied checks, including
no listing outside `app/` and no permanent version deletion. botocore refreshes the credentials
automatically.

**Integrity and recovery.**
- **Uploads:** S3 validates a SHA-256 checksum on upload, per part for multipart uploads above
  8 MB. Our whole-file SHA-256 is stored as metadata, and a HEAD request after upload compares size,
  metadata and (for single-part uploads) S3's own checksum.
- **Downloads** are re-hashed before use.
- **Versioning:** with versioning on, deletes are soft (delete markers). Old versions expire after
  7 days.
- **Restore:** "make version current" copies the chosen version over the key, then checks the
  recorded SHA-256.

**Local copies.** A synced file's volume copy can be evicted to free disk space. A job on an evicted
file restores it first, with the hash verified. Inline playback uses the local copy (HTTP Range, no
S3 egress). Downloads use version-pinned SigV4 presigned URLs that expire after 5 minutes. The
bucket stays private: an unsigned URL returns 403.

**Not yet (planned):**
- presigned *uploads* from the browser (needs a bucket CORS rule, which requires approval)
- SQS task distribution (Phase 5B)
- AWS Budgets alerts

### ADR-12: SQS carries tickets; Postgres keeps the schedule (Phase 5B)

**Problem.** SQS Standard queues deliver at least once, in no particular order, and have no
priority. The scheduler needs priority, earliest-deadline-first ordering and per-job parallelism
caps. If the whole backlog were pushed into SQS, those guarantees would be lost.

**Decision.** Postgres remains the scheduler. The `cloud-agent` dispatcher sends a message only for
tasks that are next in line, in scheduler order and within each job's cap. It sends only as many as
there are free worker slots, plus one. SQS therefore never holds a backlog; it holds work tickets,
which is what it guarantees well.

Workers (SQS mode, with the consume-only role):
1. Long-poll for 20 s.
2. Atomically claim the named task. The claim waits for row locks.
3. Extend the message's visibility every ~20 s while working.
4. Delete the message once Postgres has recorded the outcome.

| Situation | What happens |
|---|---|
| Duplicate or stale message | Claim fails because the task is running, done or gone → acknowledge, do no work |
| Task not runnable (paused, in backoff, job at its cap) | Acknowledge and clear `dispatched_at`; the dispatcher re-sends when it becomes runnable |
| Worker dies | The controller releases the task immediately → the dispatcher re-sends; the orphaned message reappears after visibility and is acknowledged as a duplicate |
| Invalid message body | Released, not deleted → SQS moves it to the DLQ after 3 receives; the UI can redrive or delete it |
| Message lost or deleted while its task is still queued | Re-dispatched after 5 minutes (`sqs_redispatch_after_seconds`) |

**Measured on real SQS:**
- An 8-second segmented job used exactly 6 send and 6 delete calls for its 6 tasks. Before the
  named-claim fix it used 14 sends.
- A worker killed mid-segment: the job still completed with 720/720 frames, and the orphaned message
  reappeared 54 s later and was acknowledged as a duplicate.
- A poison message reached the DLQ in 19 s.

**Cost guard.** Every SQS call is counted per day (shown in the UI):
- An idle worker makes about 3 requests a minute.
- Queue statistics are cached for 15 s.

Both are well under the free tier of 1M requests a month.

### ADR-13: Local accounts, roles and an audit log (Phase 5)

**Problem.** Until now every port was bound to 127.0.0.1 and anyone at the keyboard could do
anything. A demo with several people, and any process on this Mac, could change the worker
policy, delete files or approve AI proposals, and nothing recorded who did.

**Decision.**
- **Accounts are local.** Rows in Postgres, scrypt hashes from the standard library (no new
  dependency, works offline). There is no default password: the first admin is created at the
  terminal with `scripts/create-admin.sh`.
- **Sessions are opaque random tokens, not JWTs.** Postgres stores only their SHA-256, so they
  can be revoked instantly, and changing a password or disabling an account ends every session.
  - Browsers carry the token in an HttpOnly, SameSite=Strict cookie.
  - Scripts send a separate 90-day Bearer token, kept in a curl config file so it never appears
    in `ps`.
- **CSRF guard.** Other ports on localhost count as the same *site*, so SameSite alone does not
  stop them. Cookie-authenticated writes therefore also need the `X-RenderGrid-Request` header,
  which forces a CORS preflight against an explicit allowlist, and an allowlisted Origin.
- **Three ordered roles, checked by the API on every route.** The UI only hides controls that
  would be refused.
  - Viewers read.
  - Operators create, and change only what they own.
  - Admins hold the cluster, storage, queue and account controls.
- **Ownership.** Rows created before Phase 5 have no owner and are admin-managed.
- **AI proposals.** Approving one executes it as the approver, so it needs the permission of the
  change itself.
- **Audit log.** A pure-ASGI middleware records every state-changing or refused request after the
  response: user, route *template*, path parameters, outcome and status, never bodies. It writes
  in its own transaction, so a failed request is still recorded. Sign-ins are recorded by the
  login route.

**Consequences.**
- Every API call except `/health` and sign-in needs a session, so scripts need a token.
- Sign-in costs about 0.1 s of hashing by design.
- Rate limits are fixed Redis windows, which is approximate at window edges.
- The audit log is append-only by API (there is no delete route), but anyone with database access
  can still edit it. Tamper evidence (hash chaining or external shipping) is not implemented.

### ADR-14: Laboratory experiments are requests the controller carries out (Phase 5)

**Problem.** Benchmarks need a fixed worker count and an idle cluster, and chaos experiments need
to break a container. Both touch Docker or the cluster policy, but only the controller may talk
to Docker, and the controller has no access to the media volume.

**Decision.**
- **The API only writes rows.** It writes `benchmark_runs`/`benchmark_trials` and
  `chaos_experiments`, both admin-only, and chaos also needs an explicit `confirm`.
- **The controller drives both on every tick,** after scaling and publishing, inside try/except,
  so a lab error never stops recovery.
- **Benchmarks.** The API plans every trial's job up front and creates it *held* (paused). Planning
  a segmented job reads the source file, so the controller couldn't do it. The controller:
  - pins the policy to the trial's worker count
  - waits for exactly that many idle healthy workers and no other active jobs
  - *resumes* the trial's job
  - records only measured values, then restores the saved policy at the end, including after a
    failure or cancellation
- **Chaos.** The controller targets only a running, non-draining, *busy* managed worker. It injects
  through the label-checked Docker client: kill for a crash, pause for a hang. It then rebuilds
  the recovery timeline from Postgres (cluster events, the task's attempts and the job's verified
  output).
- **Paused workers.** A paused container counts as "running but unresponsive", so the normal
  heartbeat rule kills and replaces it. The kill path unpauses first.

**Consequences.**
- One benchmark trial and one chaos experiment run at a time.
- Benchmark wall time includes the dispatch latency of the active queue mode (the 2 s SQS dispatch
  tick in SQS mode), recorded in the run's environment.
- Chaos inputs must keep tasks busy for longer than the controller's 5 s tick.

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
- Phase 3 adds `jobs.mode`, `priority`, `deadline_at` and `max_parallel`, and three tables:
  - `cluster_policy`: a single row holding autoscale, min and max.
  - `cluster_events`: scaling, health and lifecycle decisions.
  - `metric_samples`: VM, container and cluster series, kept for 2 h.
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
| 5 | Visual DAG builder (React Flow), cost model with user-entered prices (always labelled hypothetical). Done: authentication, RBAC and audit (ADR-13); Benchmark and Chaos Labs (ADR-14). |
| 6 | Optional local Whisper transcription and transcript-grounded Q&A, one heavy AI task at a time. |
