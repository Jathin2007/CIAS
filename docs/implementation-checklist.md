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
- [~] GitHub Actions workflow written; not yet run (no remote configured)
- [ ] Playwright UI tests — deferred (browser download needed); UI verified manually in Phase 1
- [ ] Authentication / RBAC — scheduled for Phase 5 (all ports are localhost-only meanwhile)

## Phase 2 — Distributed execution
- [ ] `tasks` table: segment work items with idempotency keys
- [ ] Keyframe-aligned segmentation; per-segment encode with identical params
- [ ] Parallel processing across worker containers (manual `--scale worker=N` before controller)
- [ ] Ordered concat assembly + integrity check (duration, stream params, A/V sync)
- [ ] Aggregate progress from segment completion
- [ ] Retry with backoff, dead-letter state, checkpoint resume, cancel/pause/resume

## Phase 3 — Intelligent infrastructure
- [ ] Controller service behind an allowlisting Docker socket proxy (RenderGrid-labelled resources only)
- [ ] Autoscaling 1–3 workers from backlog + CPU/memory, hysteresis and cooldown
- [ ] Health checks, missed-heartbeat detection, worker replacement, graceful drain
- [ ] Economy / Balanced / Turbo modes; priority and deadline scheduling
- [ ] Docker stats in Command Center; scaling/recovery event log; Worker Cluster page

## Phase 4 — AI integration
- [ ] Ollama client (1 concurrent, 4096 ctx, timeout, keep-alive), availability fallback
- [ ] Copilot with structured context from real data; explicit "unknown" when data is missing
- [ ] Natural-language → validated workflow DAG (schema, dependency and cycle checks, estimate, approval)
- [ ] Error diagnosis from job events and FFmpeg logs (logs treated as untrusted data)

## Phase 5 — Advanced platform
- [ ] Workflow Builder (React Flow) · Chaos Lab · Benchmark Lab (CSV/HTML export)
- [ ] Cost estimator (user-configured prices; clearly hypothetical) · Reports
- [ ] Local auth, password hashing, RBAC, ownership, audit log, rate limits · Storage Manager · Settings

## Phase 6 — Optional AI media
- [ ] Whisper transcription, subtitles, summaries, chapters, transcript Q&A, highlights, scene detection

## Phase 7 — Evaluation preparation
- [ ] Full integration run, measured experiments, offline rehearsal, CO mapping, limitations, demo guide
