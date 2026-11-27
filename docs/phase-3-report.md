# Phase 3 report: intelligent infrastructure

Date: 2026-11-27 · Branch: `phase-3/controller` · Version 0.3.0

## Summary

A controller service now manages RenderGrid's media workers on its own. Every 5 seconds it:
- reads demand from the scheduler, and scales between 1 and 3 worker containers to match
- holds off on scaling up when the Docker VM is short of memory or saturated on CPU
- replaces workers that crash or stop sending heartbeats
- drains idle workers after a 30-second surplus, never busy ones

Work is scheduled by priority, then deadline, then age. Each job is capped at the parallelism of
its mode: Economy 1 task, Balanced 2, Turbo 3. A job predicted to miss its deadline is escalated
to Turbo.

The controller is the only part of RenderGrid with Docker access. It reaches Docker through a
restricted socket proxy, using an allowlisted client and a hardened worker template.

All results below come from the live stack on the MacBook Air M4.

## What was built

| Area | Delivered |
|---|---|
| Controller | `python -m rendergrid.orchestration.controller` runs a 5 s loop: observe, escalate deadlines, decide, act, publish. It has no ports and accepts no commands. It adopts running workers after a restart. |
| Docker access | `docker-proxy` (tecnativa/docker-socket-proxy v0.5.0) allows containers, `/info`, `/_ping` and `/version`, and denies everything else. `docker_api.py` offers 10 fixed operations, and checks a container's labels before every stop, kill or remove. |
| Worker template | Unprivileged, all capabilities dropped, `no-new-privileges`, read-only root with `noexec` `/tmp`, UID 10001, 1 GiB with no swap, 2 CPUs, 256 PIDs, media volume only, internal network only, environment from an allowlist, Compose labels blanked. |
| Scaling rules | `policy.decide` is a pure function. demand = Σ_jobs min(cap, running + runnable). Scale up one worker per tick with a 5 s cooldown. Guards: ≥ 1.5 GiB VM memory must remain free after adding a worker, and VM CPU must be below 90%. Replacing workers below the minimum is never blocked. Scale down after a 30 s surplus and 30 s cooldown, draining the newest idle worker. |
| Self-healing | Exited container → failure event, removal, replacement, and immediate release of its tasks. No heartbeat 45 s after start → kill and replace. Drain stuck longer than 120 s while idle → stop. |
| Scheduler | `claim_next`: one locked SQL selection ordered by priority, then EDF, then oldest job. It enforces each job's `max_parallel`, re-checked after taking the lock. Redis is reduced to a wake-up doorbell. |
| Modes, priority, deadlines | Per job: mode (economy/balanced/turbo), priority (low/normal/high), and an optional deadline of 1–1440 min. A deadline at risk is escalated to turbo, based on measured throughput. |
| Policy | `PUT /api/v1/cluster/policy` sets autoscale, min (0–3) and max (1–3). It is validated, and every change is recorded as an event. `scripts/workers.sh N` pins the pool; `workers.sh auto` restores autoscaling. |
| Metrics | Docker VM CPU and memory (`/proc`), per-container CPU and memory (Docker stats), and pool versus demand. Stored in `metric_samples` with 2 h retention, served by `GET /api/v1/metrics`. macOS host metrics are shown as unavailable. |
| UI | Worker Cluster page: stats, policy editor, workers, charts, containers, decision log. Smart Scheduler page: ranked queue with caps, estimates and risk. The Command Center shows a resource summary, and the job page shows mode, priority and deadline. |

## Tests

**pytest: 67 passed**, against real Postgres, Redis and FFmpeg; Docker is simulated in-process
for the client tests. New in Phase 3:

- **Policy rules (13):**
  - scaling up one worker per tick, with cooldown
  - the hard cap of 3
  - the memory and CPU guards
  - replacing workers below the minimum, even with no headroom
  - hysteresis and cooldown on scale-down
  - never draining a busy worker
  - autoscale off keeps the pool fixed
  - exited worker → removed and replaced in the same tick
  - a drained worker's exit is not counted as a failure
  - no heartbeat → killed only after the grace period
  - a stuck drain is stopped
- **Scheduler (11):**
  - high priority first
  - earliest deadline first, then jobs with no deadline
  - an Economy job is held to 1 task, so a free worker takes another job
  - a Turbo job gets 3 tasks at once
  - the demand formula
  - deadline escalation from measured throughput
  - the scheduler queue endpoint
  - policy validation and its audit event
  - invalid mode, priority or deadline values rejected
  - the metrics endpoint serialises samples
- **Docker client (6):**
  - the worker template is hardened, and unrelated environment variables don't leak into it
  - only RenderGrid containers are listed
  - it refuses to stop, kill or remove another project's container, and sends nothing to Docker
    when it refuses
  - it manages its own workers normally
  - malformed IDs are rejected
  - there is no generic request method
- **Recovery (1):** a dead container's tasks are released immediately, and a different, live
  worker's tasks are left alone.

The frontend typechecks (`tsc --noEmit`) and the production build succeeds.

## Live verification (real containers)

**1. Autoscale up and drain down.** A Turbo segmented job (1080p, 40 s, 10 segments) ran on a
1-worker pool:

| Time | Pool | What happened |
|---|---|---|
| +4 s | 1 | Demand rose to 3 |
| +7 s | 2 | A second worker started |
| +13 s | 3 | A third worker started |
| ≈ +22 s | 3 | Job completed: 1200/1200 frames, with audio |
| about 30 s after the job finished | 2 | The surplus was confirmed for 30 s and the newest idle worker was drained. It exited with code 0 and was recorded as `worker_removed`, not a failure. |
| one drain per surplus window | 1 | The pool returned to 1 |

**2. Self-healing with a task in flight.** An Economy job ran with one worker, and that worker
was SIGKILLed while encoding segment 1.

| Version | Failure detected | Task requeued | Replacement started | Job total |
|---|---|---|---|---|
| Before the immediate-release fix | +2 s | **+27 s** (when the lease expired) | +2 s | 67 s |
| After the fix | ≤ 5 s | **≤ 5 s** (same tick, `tasks_recovered`) | ≤ 5 s | 45 s |

Both runs ended with 1200/1200 frames and audio.

**3. Priority and parallelism caps.** A low-priority Economy job was submitted first, then a
high-priority Balanced job with a 5-minute deadline. The scheduler ranked the high-priority job
first and gave it 2 tasks at once, while the low-priority job ran 1. Demand was 3, so the pool
scaled to 3 workers. The high-priority job finished first (04:17:04 against 04:17:21), even though
it was submitted second. The throughput used for estimates was 32.3 frames/s per worker, measured.

**4. Ownership and labels.** Workers created by the controller initially inherited the image's
`com.docker.compose.service=api` label. Compose could therefore have treated them as `api`
replicas or orphans. Fixed by blanking those labels in the template, and covered by a test.

## Bugs found and fixed during live testing

- **Inherited Compose labels:** described in point 4 above.
- **The metrics endpoint returned HTTP 500.** A SQL column alias `t` collided with SQLAlchemy 2's
  built-in `Row.t` attribute, so the "timestamp" was actually the whole row. Fixed by renaming
  the alias, and covered by a regression test.
- **Recovery waited out the full 30 s lease** even when Docker had already confirmed the
  container was dead. Fixed with `release_dead_worker`, which is safe because a dead process
  cannot write anything back.

## Known limitations

- **The proxy cannot inspect a container-create request body.** A compromised controller could
  create a privileged container through it. The allowlisted client and fixed template are the
  real guard. (ADR-8)
- **Priority is strict, with no aging.** A steady stream of high-priority work can starve
  low-priority jobs.
- **Deadline estimates** use recent throughput on this machine and apply to segmented jobs only.
  They are estimates, not guarantees, and nothing is estimated without history.
- **macOS host CPU and memory are not collected.** That would need a native agent, so the UI
  labels these figures unavailable. VM and container figures are real.
- **There is one controller.** If it stops, workers keep running but nothing is scaled or
  healed; the UI shows "controller offline". It adopts running workers after a restart.
- **Recovery timing depends on how the worker died:**
  - container exits: within one tick (≤ 5 s)
  - worker hangs but its container stays up: up to 45 s (heartbeat grace) or 30 s (lease)
- **The policy endpoint has no authentication.** It is bound to localhost; authentication and
  roles come in Phase 5.
- **The VM memory guard uses `/proc/meminfo` from inside the VM.** It cannot see memory pressure
  on macOS itself.
- **All workers share one physical machine.** Scaling adds isolation and concurrency, not new
  hardware (see the Phase 2 measurements).

## Remaining before Phase 4

None of the Phase 3 checklist items are outstanding. The two open items (host metrics and
priority aging) are listed above as limitations.
