# Implementation checklist

`[x]` done and verified · `[~]` partly done (see note) · `[ ]` not started

## Phase 0 — Environment verification
- [x] Inspect repository (empty, `main`, no commits)
- [x] Docker 29.8.2 / Compose 5.5.1 reachable, arm64; VM 8 GiB, 10 CPUs
- [x] Disk ~61 GiB free; other projects' containers identified and left untouched
- [x] Ollama 0.40.17, qwen2.5:3b inference from host (2.3 s cold) and container → host connectivity
- [x] Base images available locally (python:3.12-slim, node:24-bookworm-slim, postgres:16, redis:7)
- [x] Port conflicts found (8000, 8080 in use) → API moved to 8100
- [x] Architecture document, CLAUDE.md, this checklist

## Phase 1 — Working foundation
- [x] Docker Compose stack, localhost-only ports, internal data network, memory/CPU limits, health checks
- [x] FastAPI backend, Pydantic settings (`RG_*`), SQLAlchemy 2, Alembic migration `0001`
- [x] PostgreSQL + Redis (AOF) with persistent volumes
- [x] Upload: streaming, size limit, extension allowlist, ffprobe validation, SHA-256
- [x] Real FFmpeg compression (libx264/AAC, CRF/preset/max-height/audio bitrate), bounded threads
- [x] Progress from `-progress pipe:1`, cancellation, timeout, output verification
- [x] Persistent job tracking + per-job event timeline; FFmpeg log retained and viewable
- [x] Lease-based recovery and reaper (verified live after a mid-job Docker Desktop shutdown)
- [x] Download (attachment) and in-browser playback (HTTP Range)
- [x] Frontend: Command Center, Media Studio, Job Manager, job detail; planned modules labelled
- [x] Automated tests: 25 pytest tests (real Postgres/Redis/FFmpeg), live smoke-test script
- [x] Scripts: preflight, start, stop, healthcheck, smoke-test, demo-prep
- [~] GitHub Actions workflow written; pushed to GitHub but not yet observed running
- [ ] Playwright UI tests — deferred (browser download needed); UI verified manually in Phase 1
- [ ] Authentication / RBAC — scheduled for Phase 5 (all ports are localhost-only meanwhile)

## Phase 2 — Distributed execution
- [x] `tasks` table with `(job_id, kind, seq)` idempotency key; migration `0002` (Phase 1 data kept)
- [x] Frame-exact segmentation by seeking (no pre-split); identical encoder params per segment
- [x] Audio encoded once as its own task (no AAC gaps at joins)
- [x] Parallel execution across real worker containers (`scripts/workers.sh 1–3`)
- [x] Ordered lossless concat + mux; verification of per-segment and total frame counts, duration and audio
- [x] Progress weighted by frames across tasks; per-task progress from FFmpeg's frame counter
- [x] Retries with exponential backoff; transient vs deterministic failure classification
- [x] Dead-letter list (`GET /tasks/dead`) and retry-from-checkpoint (`POST /jobs/{id}/retry`)
- [x] Pause/resume at task boundaries; cancel kills running FFmpeg within ~1 s
- [x] UI: execution mode selector, segment map, per-worker timeline with measured concurrency, task table, dead-letter view
- [x] 37 pytest tests incl. two-worker segmented flow, lease expiry, dead-letter → retry, pause, cancel, VFR rejection
- [x] Live: smoke test passes for both strategies on 3 worker containers
- [x] Measured single vs segmented on 1/2/3 workers: 0.91× / 1.11× / 1.49× (docs/phase-2-report.md)
- [x] Live recovery: Docker shutdown mid-job and a SIGKILLed worker both recovered; finished segments reused
- [x] Browser check of segment map, worker timeline, task table and output player

## Phase 3 — Intelligent infrastructure
- [x] `controller` service; Docker only via `docker-proxy` (tecnativa v0.5.0) on an internal network
- [x] Allowlisted Docker client: fixed operations, hardened worker template, label ownership check, compose labels neutralised
- [x] Autoscaling 1–3 workers from measured demand; one step per tick; VM memory/CPU guards
- [x] Hysteresis (30 s surplus) and cooldowns; scale-down drains idle workers only, never busy ones
- [x] Worker registration via heartbeats; missed-heartbeat kill + replace; failed container → replace + immediate task release
- [x] Economy / Balanced / Turbo as per-job parallelism caps enforced in the scheduler
- [x] Priority and earliest-deadline-first ordering; deadline-at-risk escalation from measured throughput
- [x] Operator policy (autoscale, min, max) with validation and audit events
- [x] Live metrics: Docker VM CPU/memory, per-container CPU/memory, pool vs demand series (2 h retention)
- [x] UI: Worker Cluster and Smart Scheduler pages; Command Center resource summary; job page shows mode/priority/deadline
- [x] 67 pytest tests (policy rules, scheduler ordering/caps, Docker client guards, release of dead workers, metrics)
- [x] Live: scale 1→3 under a turbo job, drain back to 1, SIGKILL of a busy worker healed in one tick (5 s)
- [ ] macOS host metrics (needs a native agent; shown as unavailable)
- [ ] Priority aging (strict priority can starve low-priority jobs)

## Phase 4 — AI integration
- [x] Ollama client: 1 concurrent request, 4096 ctx, timeout, keep-alive, audit of every call; 503 when offline
- [x] Model catalogue: qwen2.5:3b enabled, gemma4 disabled, qwen3.6 excluded; unload; never download/delete
- [x] Copilot: streamed answers grounded in real data; untrusted text isolated; invented figures and claimed actions flagged
- [x] Proposed actions (policy, retry/cancel/pause/resume): schema + live-state validation, request-scoped fields, approval, audit
- [x] Media operations for workflows: trim, extract audio (m4a/mp3), thumbnail, chained on outputs
- [x] Natural-language → workflow DAG: schema, references, cycles, type/duration flow, params, request cross-check, estimate, approval, execution
- [x] Job diagnosis with schema validation and evidence verification
- [x] UI: AI Copilot, Workflows, diagnosis panel, manual operations, typed output previews
- [x] Found and fixed live: stale worker images (rolling update), false heartbeat kills after host sleep
- [x] 98 tests (fake Ollama for AI paths); live runs with qwen2.5:3b

## Phase 5 — Advanced platform
- [ ] Workflow Builder (React Flow) · Chaos Lab · Benchmark Lab (CSV/HTML export)
- [ ] Cost estimator (user-configured prices; clearly hypothetical) · Reports
- [ ] Local auth, password hashing, RBAC, ownership, audit log, rate limits · Storage Manager · Settings

## Phase 6 — Optional AI media
- [ ] Whisper transcription, subtitles, summaries, chapters, transcript Q&A, highlights, scene detection

## Phase 7 — Evaluation preparation
- [ ] Full integration run, measured experiments, offline rehearsal, CO mapping, limitations, demo guide
