# RenderGrid AI

**AI-Driven Cloud-Native Media Processing, Autonomous Workload Orchestration and Infrastructure Optimization Platform**

P Jathin Reddy · 2510030254 · KL University, Aziz Nagar Campus
Cloud Infrastructure and Services — 25CS2206E

A local-first platform that runs entirely on one Apple Silicon laptop with Docker. It needs no paid
services and no internet connection after setup.

> **Status: v1.2.0.** Phase 8 completion audit: format conversion, watermarks, HLS, quality analysis, batches,
> scenes/highlights/shorts, translation, transcript search, prediction and anomaly detection, S3 backups, Lambda +
> CloudWatch + Budgets, validated Terraform — see docs/phase-8-report.md.
> v1.1.0: Phase 6 adds local speech: Whisper transcription, burned-in subtitles and transcript Q&A with
> verified citations (AI Workspace; `./scripts/fetch-model.sh` once). v1.0.0 was evaluation-ready: The specification's 15 acceptance criteria pass live in offline and
> hybrid mode (`./scripts/acceptance.sh`, evidence in `docs/evidence/`). Phase 6 (optional AI media) is not built.
> Phase 5: Visual Workflow Builder, Reports (HTML export), a hypothetical Cost
> Estimator using prices you enter, and Settings. Benchmark Lab (measured strategy × worker-count runs with CSV/HTML
> export) and Chaos Lab (deliberate worker crash/hang with a measured recovery timeline).
> Phase 5 security: Local accounts with viewer, operator and admin
> roles, per-user ownership, rate limits and an audit log of every change and sign-in; create the
> first admin with `./scripts/create-admin.sh`.
> Phase 5B (hybrid cloud): optional hybrid mode keeps every upload and output in a
> private, versioned Amazon S3 bucket and can dispatch tasks through Amazon SQS with a dead-letter
> queue, using least-privilege roles and an isolated credential broker; local mode still works fully
> offline.
> Phase 4 added a local AI Copilot (Ollama), natural-language workflows and AI job diagnosis.
> Phase 3: A controller now scales 1–3 worker containers
> to measured demand, replaces crashed or silent workers, drains idle ones, and schedules work by
> priority, deadline and per-job mode (Economy/Balanced/Turbo), with live VM and container metrics.
> Earlier phases: You can upload a real video, compress it in one pass
> or as frame-exact segments encoded in parallel by up to 3 worker containers, and play or download
> the verified output. Failed or killed workers are recovered automatically, finished segments are
> reused, and tasks that keep failing go to a dead-letter list. Measured results are in
> [docs/phase-2-report.md](docs/phase-2-report.md). Later modules appear in the navigation marked
> with the phase that delivers them. See [docs/implementation-checklist.md](docs/implementation-checklist.md).

## Quick start

Requirements: Docker Desktop (8 GiB VM recommended), and FFmpeg on the host if you want to use
the demo and smoke scripts.

```bash
./scripts/preflight.sh      # read-only environment checks
./scripts/start.sh          # build and start; creates .env with a random DB password
```

- App: http://localhost:3000
- API docs (OpenAPI): http://localhost:8100/docs

```bash
./scripts/create-admin.sh   # first run: create your admin account + a token for the scripts
./scripts/fetch-model.sh    # once, with internet: the speech model (148 MB, SHA-256 verified)
./scripts/smoke-test.sh     # end-to-end: upload → compress → download → verify
SMOKE_STRATEGY=segmented ./scripts/smoke-test.sh   # same, using parallel segments
./scripts/workers.sh 2      # pin the pool at N workers; `./scripts/workers.sh auto` to autoscale
./scripts/healthcheck.sh    # container, worker, queue and Ollama status
./scripts/demo-prep.sh      # preflight + start + sample videos + smoke test
./scripts/acceptance.sh     # verify the 15 acceptance criteria live; writes docs/evidence/
./scripts/mode.sh local     # offline mode (or `hybrid` for S3 + SQS); data is kept
./scripts/stop.sh           # stop; database, queue and media volumes are kept
```

Ports, limits and the Ollama URL are set in `.env` (see [.env.example](.env.example)). Only
127.0.0.1 is bound. Postgres and Redis are not published.

## Tests

```bash
docker compose run --rm --no-deps -v "$PWD/backend:/app" api python -m pytest -p no:cacheprovider -q
```

The tests run against real Postgres, Redis and FFmpeg inside the API container, using a separate
`_test` database. They cover:

- ffprobe and FFmpeg wrappers: progress, cancellation and failure handling.
- Path traversal protection.
- Upload validation: size, type and content.
- The full upload → compress → download flow, including Range requests.
- Idempotent dispatch, cancellation, lease expiry and requeue, fencing, max-attempt failure, and cascading deletes.

## Evaluation

- [Acceptance evidence](docs/evidence/): live runs of the specification's 15 acceptance criteria
- [Experiments](docs/evaluation/experiments.md): every measured result in one place
- [Course outcome mapping](docs/evaluation/co-mapping.md)
- [Known limitations](docs/evaluation/limitations.md)
- [Classroom demonstration guide](docs/evaluation/demo-guide.md)

## Architecture

See [docs/architecture.md](docs/architecture.md). In short:

- FastAPI and a Python worker share one image.
- Postgres is the source of truth for job state, and Redis carries job IDs.
- Workers claim jobs atomically and hold a renewable lease. A reaper recovers jobs whose worker died.
- FFmpeg runs with validated arguments and bounded threads, and every output is verified before it is recorded.
- The frontend is Next.js with Tailwind and Recharts.

All "distributed" behaviour is between containers on one machine, not across multiple machines.

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | API, worker, models, migrations, tests |
| `frontend/` | Next.js application |
| `scripts/` | preflight, start/stop, health, smoke test, demo prep |
| `docs/` | architecture, checklist, phase reports, `evaluation/` (experiments, CO mapping, limitations, demo guide), `evidence/` (acceptance runs) |
| `workers/`, `orchestration/`, `ai/`, `monitoring/`, `infrastructure/`, `benchmarks/`, `tests/` | reserved for later phases (each has a README) |
