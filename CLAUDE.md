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
- **Docker socket is never mounted** into the API, worker or frontend. The Phase 3 controller
  will be a separate, allowlisted service. The LLM never gets infrastructure access.
- **Do not touch non-RenderGrid containers, volumes or Ollama models.** Other projects run on this
  Docker host (`steward-main`, `micro-service`). Ports 8000/8080 are theirs — our API is on 8100.
- Never `docker compose down -v` (deletes user data). `scripts/stop.sh` preserves volumes.
- Work phase by phase; ask the user before starting the next phase.
- If Docker Desktop quits on its own: another tool on this Mac (the Hermes agent's WhatsApp
  bridge) used to free its port by SIGTERM-ing whatever held it. Its default port was 3000, which
  is our frontend's port, and the holder of a published port is Docker Desktop's backend. It was
  moved to 3300 in `~/.hermes/config.yaml` on 2026-11-27. Never let other local tools take
  ports 3000/8100. Docker's VM is still 8 GB (spec target 6 GB): keep heavy tests bounded.

## Layout

```
backend/            FastAPI app + worker (one image: rendergrid/python:dev)
  rendergrid/
    api/            routes: system (health, overview), media, jobs
    services/       job lifecycle (claim/lease/reap/finish) and media ingest/delete
    media/          ffprobe + ffmpeg wrappers (progress, cancel, timeout)
    worker.py       queue consumer, heartbeat, reaper  → python -m rendergrid.worker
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
./scripts/smoke-test.sh               # live end-to-end (SMOKE_STRATEGY=segmented for parallel)
./scripts/workers.sh 3                # run 1–3 worker containers
./scripts/compare-strategies.sh video.mp4 6 medium   # measured single vs segmented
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
- Redis list `rg:queue:tasks` only carries task IDs (at-least-once). A worker must win
  `UPDATE tasks … WHERE status='queued' AND job active` to run a task, renews a 30 s lease every 5 s,
  and every write is fenced on `worker_id` + `status='running'`. `(job_id, kind, seq)` is unique.
- Dispatcher/reaper (one worker per 5 s, Redis lock): requeues expired leases with exponential
  backoff up to `max_attempts` (3), then dead-letters; promotes ready assemblies; re-sends due tasks.
- FFmpeg exit code > 0 is deterministic → dead immediately. Killed by signal (< 0) or unexpected
  worker errors → retried. A dead task fails its job; `POST /jobs/{id}/retry` resumes from the
  checkpoint (completed tasks and their files are reused).
- Pause takes effect at task boundaries; cancel stops running FFmpeg processes within ~1 s.
- Workers: `./scripts/workers.sh N` (1–3) until the Phase 3 controller scales automatically.

## Style

Python: typed, small modules, no global mutable state beyond the Redis client. Frontend: palette
and fonts are tokens in `frontend/src/app/globals.css` (`bg`, `surface`, `espresso`, `terracotta`,
`sage`, `sand`, `ink`, `muted`, `line`). Serif (Newsreader) for headings, Plex Sans for UI, Plex
Mono for technical values. Hairline borders, no rounded cards, no gradients, no emoji.
