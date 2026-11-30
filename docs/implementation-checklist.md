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

## Phase 5A — Hybrid cloud storage (Amazon S3) — mandatory AWS integration
- [x] Read-only inspection: identity (`aws login` session as AccountFullAccessRole), bucket private + SSE-S3 + owner-enforced
- [x] Approved and applied (AWS CLI): IAM role `rendergrid-app` (S3 app/ prefix only), versioning, 4 lifecycle rules, TLS-only bucket policy
- [x] Least privilege verified live: 13/13 allow/deny checks (no outside listing, no version deletes, no IAM)
- [x] Credential broker container (owner session read-only, 1-hour role credentials, bearer token); no AWS secrets in files
- [x] Storage provider interface: LocalObjectStore / S3ObjectStore; `RG_STORAGE_MODE=local|s3`; local mode never touches AWS
- [x] storage-sync service: SHA-256-verified uploads (multipart ≥ 8 MB), retries, crash recovery
- [x] Presigned SigV4 downloads (5 min, version-pinned); private bucket (unsigned → 403)
- [x] Evict / restore local copies; jobs restore evicted inputs; outputs synced
- [x] Soft delete (delete markers) and version recovery with SHA-256 check
- [x] Diagnostics (identity, region, versioning, encryption, public access, policy, lifecycle) + live round-trip test
- [x] Storage Manager page; Terraform equivalent (`infrastructure/terraform/`, not applied); policy templates without account ID
- [x] 109 tests (moto S3/STS) + real-AWS lifecycle verified with a 56 KB file (docs/phase-5a-report.md)
- [ ] Presigned browser uploads (needs bucket CORS rule — approval required)
- [ ] Backups and reports to S3 (database dump, benchmark exports)

## Phase 5B — Cloud task distribution (Amazon SQS)
- [x] Approved and applied: queues rendergrid-tasks (60 s visibility, 1 d retention, 20 s long poll, SSE, DLQ after 3) and rendergrid-tasks-dlq (14 d), TLS-only queue policies
- [x] IAM: rendergrid-worker (consume task queue only) + SQS permissions on rendergrid-app; least privilege verified live (13/13)
- [x] Queue provider interface (`RG_QUEUE_MODE=local|sqs`) with the semantic differences documented, shown in the UI and tested
- [x] Dispatcher: next-in-line only (priority, deadline, caps), no backlog in SQS; stale re-dispatch
- [x] SQS workers: long polling, named atomic claims, visibility extension, ack after Postgres records the outcome
- [x] Duplicates, not-ready messages, crashes and poison messages handled; DLQ peek / redrive / delete
- [x] Broker issues per-token roles; workers get only the worker token; mode change rolls workers
- [x] Live on real SQS: segmented jobs, worker SIGKILL recovery, orphan redelivery as duplicate, poison → DLQ, round trip
- [x] Found and fixed live: SKIP LOCKED on named claims caused false re-sends (14 → 6 sends); login cache must be writable; status polling cost
- [x] Request counters per day; queue stats cached; Terraform for queues and roles (not applied)
- [x] 121 tests (moto SQS incl. redrive policy)
- [ ] AWS Budgets alert (skipped by the owner for now; needs an e-mail address)

## Phase 5 — Advanced platform
Security and governance (done, v0.7.0 — see docs/phase-5-security-report.md):
- [x] Local accounts; scrypt password hashing (N=2^15, r=8, p=3); NIST-style length policy; constant-time checks
- [x] Opaque session tokens (only SHA-256 stored), HttpOnly SameSite=Strict cookie, 2 h idle / 12 h absolute
- [x] Script tokens (Bearer, 90 days) kept in git-ignored `.api-token` as curl config; scripts updated
- [x] Roles viewer < operator < admin on every route; ownership on media, jobs, workflow runs, outputs
- [x] AI proposals need the permission of the change they make; approver recorded
- [x] CSRF guard (custom header + Origin check + CORS allowlist with credentials)
- [x] Rate limits: login per username and per address, writes per user, uploads, AI
- [x] Append-only audit log of every change, refusal and sign-in (no request bodies); Security & Audit page
- [x] First admin created at the terminal (`scripts/create-admin.sh`); never a default password
- [x] 135 tests (14 new); live check in the browser and smoke test with a script token
- [x] Storage Manager (delivered in Phase 5A)

Laboratory (done, v0.8.0 — see docs/phase-5-lab-report.md):
- [x] Benchmark Lab: strategy × pinned worker-count matrix, repeats interleaved, one trial at a time on an
      idle cluster; trial jobs planned up front and *held*, released by the controller; policy saved/restored
- [x] Measured only: wall time and queue wait from release, frames from the verified output (single-pass
      outputs are now frame-counted too), distinct workers, Docker VM CPU/memory; median, range, speed-up
- [x] CSV export (formula-injection safe) and self-contained HTML report (strict CSP, escaped)
- [x] Chaos Lab: worker crash (SIGKILL) and worker hang (pause); admin + explicit confirmation; one at a time;
      the controller picks a busy *managed* worker; pause/unpause added as label-checked fixed operations
- [x] Recovery timeline rebuilt from Postgres (detection, release, replacement, restart, finish, frames)
- [x] Live: 8-trial benchmark, crash recovered (detected 4.5 s, job +37.5 s), hang recovered (reaper 37 s,
      controller kill 39.4 s), 1200/1200 frames each
- [x] 144 tests (9 new)

Platform (done, v0.9.0 — see docs/phase-5-platform-report.md):
- [x] Workflow Builder (React Flow 12.12.1, pinned): one input per step, cycles refused, video-only outputs can
      feed steps; checked by the same backend validator as Copilot drafts; run only after checking this exact graph;
      AI drafts open in the builder; local draft saved in the browser
- [x] Settings: admin-edited cost model (no prices shipped; validated; changes audited) + read-only runtime
      configuration from an explicit allowlist (no URLs, tokens, ARNs or bucket names)
- [x] Cost Estimator: measured usage (busy worker time, S3 current bytes, SQS counters kept 35 days) × entered
      prices; money only for priced lines; always labelled hypothetical; cloud vCPU line is comparison only
- [x] Reports: 1/7/30-day summary of jobs, reliability, cluster, AI, storage, security, lab and costs; HTML export
- [x] 148 tests (4 new); live: drawn workflow checked and run to completion; pages verified in the browser

Phase 5 is complete.

## Phase 6 — Optional AI media (done, v1.1.0 — see docs/phase-6-report.md)
- [x] Local Whisper transcription (faster-whisper, base multilingual, CPU int8) as `transcribe` jobs on workers
- [x] Model fetched once with owner approval: pinned revision, published SHA-256 verified, read-only volume, offline after
- [x] Subtitle files (SRT, VTT, TXT, JSON) with markup neutralised; burned-in subtitles as `subtitles` jobs (reuses transcripts)
- [x] Summaries and chapters; transcript Q&A with every citation verified against the transcript
- [x] Quality signals and guards: hallucination filters, low-confidence flag, bounded fallback and time cap
- [x] AI Workspace page; `transcribe` and `subtitles` in workflows, the builder and Copilot drafting
- [x] Measured: English 30.8 s in 4.3 s (0.14× real time); Hindi detected but wrong script → flagged (base model limit)
- [ ] Highlight extraction, scene detection, predictive scheduling — deliberately not built (could not be made accurate enough)

## Phase 7 — Evaluation preparation (done, v1.0.0)
- [x] Complete integration testing: `scripts/acceptance.sh` checks the 15 acceptance criteria live and writes
      `docs/evidence/`; final runs 15/15 in local (offline) mode and 15/15 in hybrid mode
- [x] Performance experiments: heavy encode 1.59× on 3 workers, fast encode no gain (docs/evaluation/experiments.md)
- [x] Failure recovery experiments: crashes, hangs, Docker shutdown, poison messages, and an unplanned network outage
- [x] Offline demonstration preparation: `scripts/mode.sh local`, workers verified to have no internet route
- [x] Technical documentation: README evaluation index, architecture ADRs, phase reports
- [x] Course outcome mapping by subject area (official CO wording still to be pasted in: docs/evaluation/co-mapping.md)
- [x] Known limitations consolidated (docs/evaluation/limitations.md)
- [x] Classroom demonstration guide (docs/evaluation/demo-guide.md)
- [x] Fixed live: controller replacing current workers after a partial rebuild; start.sh failing in local mode on
      macOS bash 3.2; credential broker refusing callers while its cached credentials were still valid

## Phase 8 — Completion audit (v1.2.0 — see docs/phase-8-report.md)
- [x] Format conversion (WebM/VP9, MKV, MOV, HEVC, GIF), text watermarks, multi-rendition HLS with in-app player
- [x] Quality analysis: SSIM, PSNR, loudness (EBU R128) against the true source (VMAF not available in this FFmpeg)
- [x] Batch processing (one operation over up to 20 files, per-file refusals)
- [x] Scene detection, explainable highlight extraction, vertical short videos with re-timed subtitles
- [x] Subtitle translation (local model; keyed lines, per-line fallback, script check, weak languages flagged)
- [x] Transcript search: BM25 + local-model expansion + yes/no relevance (no embedding model is installed)
- [x] Processing-time prediction from this machine's history; predictive (Little's law) pre-warming; anomaly detection
- [x] New operations in workflows, the builder and Copilot drafting
- [x] PostgreSQL backup to S3 (checksum-verified) and restore-verification into a scratch database
- [x] Lambda object verifier, CloudWatch metrics (7/10 free) and 3 alarms, USD 1 budget with e-mail alerts
- [x] Terraform 1.17.2 validate + read-only plan: 28 imports, 0 add, 0 destroy (tag-only differences)
- [ ] Live restore into the production database — implemented, deliberately not exercised
