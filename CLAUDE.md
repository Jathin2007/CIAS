# RenderGrid AI — notes for Claude Code

Solo university project (Cloud Infrastructure and Services, 25CS2206E). A local-first media
processing and workload orchestration platform that must run entirely on one MacBook Air M4
(16 GB, arm64) and be demonstrable offline. Read `docs/architecture.md` before changing structure,
and `docs/implementation-checklist.md` for what is done vs planned.

## Non-negotiables

- **No mock data.** Every number in the UI comes from Postgres, Redis, the filesystem or a real
  probe. Unbuilt modules are shown as "planned (Phase N)", never as fake screens.
- **Never interpolate user input into commands.** FFmpeg/FFprobe are called with argument lists
  built from validated Pydantic fields (`schemas.CompressParams` is an allowlist). No `shell=True`.
- **Paths come from server-generated UUIDs** and go through `storage.resolve()`, which rejects
  anything outside the media root. Uploaded filenames are display-only.
- **Docker access is host-equivalent.** Only `docker-proxy` mounts the socket; only `controller`
  talks to the proxy (internal `rg-control` network). `orchestration/docker_api.py` is the only
  Docker client: fixed operations, a hardened worker template, and a label check before every
  mutating call. Never add a generic request method, never expose it via the API, never let an
  LLM reach it.
- **Do not touch non-RenderGrid containers, volumes or Ollama models.** Other projects run on this
  Docker host (`steward-main`, `micro-service`). Ports 8000/8080 are theirs — our API is on 8100.
- Never `docker compose down -v` (deletes user data). `scripts/stop.sh` preserves volumes.
- Work phase by phase; ask the user before starting the next phase.
- If Docker Desktop quits on its own: another tool on this Mac (the Hermes agent's WhatsApp
  bridge) used to free its port by SIGTERM-ing whatever held it. Its default port was 3000, which
  is our frontend's port, and the holder of a published port is Docker Desktop's backend. It was
  moved to 3300 in `~/.hermes/config.yaml` on 2026-11-27. Never let other local tools take
  ports 3000/8100. Docker's VM is still 8 GB (spec target 6 GB): keep heavy tests bounded.

## AWS (hybrid cloud mode, Phase 5A+) — non-negotiables

- Two independent switches in `.env`, both defaulting to local/offline:
  `RG_STORAGE_MODE=local|s3` (volume only | volume + private versioned S3) and
  `RG_QUEUE_MODE=local|sqs` (Postgres + Redis doorbell | Amazon SQS task queue + DLQ).
  `scripts/start.sh` adds `--profile aws` (aws-broker, cloud-agent) when either is on.
- **Credentials:** never hardcode, never put AWS keys or session tokens in `.env`, files, logs, the
  frontend or prompts. Only the `aws-broker` container sees the owner's `aws login` session: `~/.aws`
  is mounted read-only, except `~/.aws/login` (the session cache), which must be writable because the
  session refreshes its 15-minute tokens by rewriting it (read-only broke hybrid mode at the first
  refresh). The broker hands out 1-hour role credentials by bearer token: `RG_AWS_BROKER_TOKEN` →
  `rendergrid-app` (api, cloud-agent); `RG_AWS_WORKER_BROKER_TOKEN` → `rendergrid-worker` (SQS-mode
  workers only; consume the task queue, nothing else). In local queue mode workers have no AWS
  settings and no internet.
- **The app role** may only read/write objects under `app/`, read bucket settings, send to the task
  queue and inspect/redrive the DLQ (verified live). **The worker role** may only receive, extend and
  delete task-queue messages (verified live: no send, no DLQ, no purge, no S3).
- **SQS mode:** Postgres still schedules. `cloud/dispatch.py` sends only next-in-line tasks (priority →
  EDF → age, within caps, up to free worker slots + 1) — never a backlog, because SQS has no priority.
  Workers long-poll 20 s, claim the *named* task (`_NAMED_SQL`: waits for locks, never SKIP LOCKED —
  skipping caused false "not ready" re-sends), extend visibility every ~20 s, delete after Postgres
  records the outcome. Duplicates and stale messages are acknowledged without work; invalid bodies are
  released until SQS dead-letters them (3 receives). Queue stats are cached 15 s; SQS calls are counted
  per day in Redis (`rg:sqs:calls:*`) — keep idle request rates well under the 1M/month free tier.
- **No billable infrastructure without explicit approval.** No EC2, ECS/Fargate, RDS, NAT gateways or
  load balancers. IAM changes, bucket settings and `terraform apply` need the user's explicit OK first.
  Use tiny test files. Do not upgrade the AWS Free plan.
- Policy files in `infrastructure/aws/*.json.tmpl` and `infrastructure/terraform/` contain no account ID;
  `infrastructure/aws/render.sh` renders them into git-ignored `rendered/`.
- Integrity: S3 verifies a SHA-256 per upload (per part for multipart); we also store the whole-file
  SHA-256 as metadata and re-hash downloads. Presigned URLs are SigV4, 5 minutes, version-pinned.
- If Docker credentials fail: the owner re-runs `aws login --profile rendergrid` on the Mac.

## Layout

```
backend/            FastAPI app + worker (one image: rendergrid/python:dev)
  rendergrid/
    api/            routes: system (health, overview), media, jobs
    services/       job lifecycle (claim/lease/reap/finish) and media ingest/delete
    media/          ffprobe + ffmpeg wrappers (progress, cancel, timeout)
    worker.py       claims tasks from the scheduler, heartbeat, reaper, drain → python -m rendergrid.worker
    orchestration/  controller (autoscale, health, metrics, rolling updates), policy.py (pure decisions), docker_api.py
    ai/             Ollama client (1 slot, audit), context (facts + untrusted data), copilot, diagnose, workflow_gen
    services/workflows.py   workflow DAG schema, validator, request cross-check, estimator, runner
    cloud/          object_store (local | S3), sync, queues (local | SQS), dispatch, agent, broker
infrastructure/     aws/ policy templates · terraform/ equivalent IaC (not yet applied by Terraform)
    models.py       SQLAlchemy models; migrations in backend/alembic/versions
  tests/            pytest — runs against real Postgres/Redis/FFmpeg in the api container
frontend/           Next.js 16 (App Router), Tailwind 4, Recharts; all data pages are client components
scripts/            preflight, start, stop, healthcheck, smoke-test, demo-prep
docs/               architecture, checklist, phase reports
workers/ orchestration/ ai/ monitoring/ infrastructure/ benchmarks/  — reserved for later phases (see each README)
```

## Commands

```bash
./scripts/start.sh                    # build + start, creates .env on first run
./scripts/stop.sh                     # stop, keep data
./scripts/create-admin.sh [user] [role]   # create an account (prompted password); admin also gets .api-token
./scripts/smoke-test.sh               # live end-to-end (SMOKE_STRATEGY=segmented for parallel)
./scripts/workers.sh 2                # pin the pool at 1–3 workers; `auto` restores autoscaling
aws login --profile rendergrid        # (on the Mac) refresh the owner's session for hybrid mode
./scripts/compare-strategies.sh video.mp4 6 medium   # measured single vs segmented
./scripts/acceptance.sh               # live check of the 15 acceptance criteria → docs/evidence/
./scripts/fetch-model.sh              # once, with internet: the Whisper model into rg-models (verified)
./scripts/backup.sh [list]            # pg_dump → ./backups (+ S3 in hybrid mode)
./scripts/restore.sh <name> [--from-s3] [--into-live]   # default: verify into a scratch DB
./scripts/mode.sh local|hybrid        # switch offline/hybrid (edits only the two mode lines), restarts
docker compose run --rm --no-deps -v "$PWD/backend:/app" api python -m pytest -p no:cacheprovider -q
```

New migration (Postgres must be running):

```bash
docker compose run --rm --no-deps -v "$PWD/backend/alembic/versions:/app/alembic/versions" \
  api alembic revision --autogenerate -m "describe change" --rev-id 000N
```

## Jobs and tasks (Postgres is the source of truth)

A job is a set of tasks; workers only execute tasks (`services/jobs.py` documents the state machine).
- `single` → one `transcode` task. `segmented` → N `video_segment` tasks (frame-exact: seek half a
  frame before the first frame, encode exactly `frame_count` frames, video only) + one `audio` task
  (whole track, encoded once) + one `assemble` task (`pending` until all others complete; lossless
  concat + mux; verifies output frame count == source frame count).
- Task states: `pending → queued → running → completed`, or `dead` (dead-letter). Job states:
  `queued → running ⇄ paused → completed | failed | cancelled`.
- Scheduling (Phase 3): workers call `claim_next`, one SQL statement that picks the next task by
  priority → earliest deadline → oldest job, respects the job's `max_parallel` (mode: economy 1,
  balanced 2, turbo 3), and locks task + job row (`FOR UPDATE … SKIP LOCKED`). Redis `rg:doorbell`
  only wakes idle workers. Leases are 30 s, renewed every 5 s; every write is fenced on
  `worker_id` + `status='running'`. `(job_id, kind, seq)` is unique.
- Dispatcher/reaper (one worker per 5 s, Redis lock): requeues expired leases with exponential
  backoff up to `max_attempts` (3), then dead-letters; promotes ready assemblies; re-sends due tasks.
- FFmpeg exit code > 0 is deterministic → dead immediately. Killed by signal (< 0) or unexpected
  worker errors → retried. A dead task fails its job; `POST /jobs/{id}/retry` resumes from the
  checkpoint (completed tasks and their files are reused).
- Pause takes effect at task boundaries; cancel stops running FFmpeg processes within ~1 s.
- Controller (every 5 s): demand = Σ_jobs min(max_parallel, running + runnable). Scale up one
  worker per tick if VM memory/CPU allow; scale down after 30 s of surplus by draining an idle
  worker (never a busy one); kill + replace workers without a heartbeat; on a container exit,
  release its tasks immediately (`release_dead_worker`). Deadline at risk → max_parallel 3.
  Policy (autoscale, min, max ≤ 3) lives in `cluster_policy`; decisions in `cluster_events`.
- Worker IDs are `<container short id>-<suffix>`; managed containers are `rendergrid-mw-*`, labelled
  `com.rendergrid.managed-by=controller`, with inherited compose labels blanked.
- Rolling update: workers whose image differs from the controller's own are drained (idle first) and
  replaced, so a rebuild reaches workers without manual steps. A heartbeat must be missing ≥ 20 s
  across ticks before a kill; a long gap between controller ticks (host sleep) resets the timers.

## Local AI (Phase 4): the model proposes, the backend validates, the user approves

- Ollama on the macOS host (`qwen2.5:3b`, `num_ctx` 4096, one request at a time, keep-alive 5m). Every call
  is recorded in `ai_interactions` (status, latency, model load time, tokens). gemma4 is disabled, qwen3.6
  excluded; RenderGrid never downloads or deletes models.
- Context = real data only (`ai/context.py`). Untrusted text (filenames, errors, logs, events) is cleaned
  and wrapped in `<data>` blocks that the system prompts declare to be data, not instructions.
- Output guards: JSON-schema `format` + Pydantic; numbers in answers checked against the facts
  (`unverified_numbers`); wording that claims a change is flagged (`claims_action`); diagnosis evidence
  checked against the data sent.
- Actions: allowlisted types only, validated against live state, scoped to fields the user's words
  asked for, stored as `ai_actions` (proposed) and executed only by `POST /ai/actions/{id}/approve`
  (15 min TTL, single use, audited). The model never reaches Docker, the controller or the shell.
- Workflows: ≤ 6 single-input steps (compress, trim, extract_audio, thumbnail; anything else is
  `unsupported` with a reason). Validation covers references, cycles, params, media type/duration flow;
  `cross_check` compares the plan with the request text. Steps run as ordinary jobs.
- Everything AI-related returns 503 when Ollama is down; media processing is unaffected.

## Accounts and audit (Phase 5)

- Every route except `/health`, `/auth/status` and `/auth/login` needs a session (`security/deps.py`).
  New routes that change state must take `require("operator")` or `require("admin")`, and call
  `ensure_owner` for objects with an `owner_id`. Pass `owner_id=caller.user_id` when creating rows.
- Never add a default account or password; accounts come from `rendergrid.manage` (password via
  getpass or `RG_NEW_PASSWORD`, never argv) or an admin in the UI. Never log or audit request bodies.
- Browser writes need the `X-RenderGrid-Request: 1` header (the frontend `request()` adds it); scripts use
  `rgcurl` from `scripts/lib-auth.sh`, which reads the git-ignored `.api-token`. Never commit it.
- The audit middleware records every non-GET and every 403; do not add a route that deletes audit rows.
- Tests: the `client` fixture is a signed-in admin, `anon` is signed out, `new_client(name, role)` makes
  others. Hashing is cheap in tests only (`conftest.py`); production parameters are asserted.

## Laboratory (Phase 5)

- Benchmarks and chaos are rows the controller acts on (`services/benchmarks.py`, `services/chaos.py`,
  `Controller.laboratory`). The API never calls Docker for them, and the controller never reads media.
- Benchmark trial jobs are created *held* (`create_job(..., held=True)`, status paused) by the API and
  released with `resume` by the controller; measure from the release. Always restore `saved_policy`.
- Chaos targets only running, non-draining, busy *managed* workers via `DockerAPI.kill/pause` (label
  checked). One experiment at a time, admin + `confirm: true`. Never add other failure kinds that touch
  compose services, volumes, networks or non-RenderGrid containers.
- Keep lab inputs ≤ 120 s; a benchmark is at most 12 trials.

## Speech (Phase 6)

- Whisper (faster-whisper, base, CPU int8) runs only in workers as `transcribe` / `subtitles` tasks. Models live in the
  `rg-models` volume, read-only everywhere; only `scripts/fetch-model.sh` writes it (pinned revision + published
  SHA-256). Never download models from a worker or at request time; never add a model without the owner's approval.
- Decode audio with the system FFmpeg (`speech/transcribe.decode`), not PyAV (faster-whisper 1.2.1 ↔ PyAV 19 mismatch).
- Transcripts are untrusted data: always `clean()` + `data_block()`; verify citations/chapters (`speech/qa.py`).
- Base is measured as reliable for English only; keep the low-confidence flag honest — never present garbage as text.
- Burn-in puts a path inside an FFmpeg filter: only server-generated job paths (`_FILTER_SAFE_PATH`).

## Phase 8 (media ops, prediction, AWS monitoring)

- New job types: convert, watermark, hls, quality, scenes, highlights, short (worker handlers in `worker.py`, FFmpeg
  builders in `media/ops.py`). Watermark text goes through a file with `expansion=none`; paths inside filter
  expressions must pass `_safe()`. Reports go to `analyses`; batches group ordinary jobs.
- Prediction (`services/prediction.py`) never guesses without ≥3 similar jobs; forecast feeds `policy.decide(forecast=)`.
- AWS cost rules: ≤10 custom CloudWatch metrics (now 7, no dimensions), never GetMetricData (not free), cache reads.
  New AWS resources need the owner's approval; `infrastructure/aws/create-monitoring.sh` is idempotent.
- Terraform: `tools/terraform` (git-ignored); `plan` only — never `apply` without approval.
- Backups: `scripts/backup.sh` / `scripts/restore.sh` (verify into a scratch DB by default).

## Settings, costs, reports (Phase 5)

- `app_settings` keys each have a Pydantic schema in `services/settings.py`; never store secrets there.
  The runtime view (`GET /settings/runtime`) is an explicit allowlist — never add URLs, tokens, ARNs, bucket names.
- Never ship or hardcode prices. Costs are measured usage × the user's prices, labelled hypothetical; a line
  without a price has no money figure. Reports only count, sum or take percentiles of recorded rows.
- Query periods are validated ints (1/7/30): this FastAPI version does not coerce query strings to Literal ints.

## Style

Python: typed, small modules, no global mutable state beyond the Redis client. Frontend: palette
and fonts are tokens in `frontend/src/app/globals.css` (`bg`, `surface`, `espresso`, `terracotta`,
`sage`, `sand`, `ink`, `muted`, `line`). Serif (Newsreader) for headings, Plex Sans for UI, Plex
Mono for technical values. Hairline borders, no rounded cards, no gradients, no emoji.
