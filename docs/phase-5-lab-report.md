# Phase 5 report (part 2): Benchmark Lab and Chaos Lab

Date: 2026-11-28 · Branch: `phase-5/lab` · Version 0.8.0 · Stack in hybrid mode (S3 storage, SQS dispatch)

## Summary

Two pages for producing evidence instead of claims.

- **Benchmark Lab:** runs one video through a matrix of strategy × pinned worker count, one trial
  at a time on an idle cluster. It records only measured values and exports CSV and a
  self-contained HTML report.
- **Chaos Lab:** deliberately crashes or freezes one of RenderGrid's own busy workers, then rebuilds
  the recovery timeline from Postgres.

Both are admin-only to start, and both are carried out by the controller, the only component with
Docker access (ADR-14).

## Measured results (this Mac, live)

### Benchmark: 40 s 1080p → 720p, `veryfast`, CRF 28, 6 s segments, 2 repeats

The environment was recorded by the run:
- Docker VM: 10 CPUs and 8.3 GB
- each worker: 2 CPUs, 1 GiB and 2 FFmpeg threads
- dispatch: SQS mode

| Configuration | Median wall | Range | Frames/s | Speed-up | Workers used |
|---|---|---|---|---|---|
| single × 1 (baseline) | 12.51 s | 12.04–12.98 | 95.9 | 1.00× | 1 |
| segmented × 1 | 23.29 s | 20.91–25.67 | 51.5 | 0.54× | 1 |
| segmented × 2 | 12.61 s | 12.52–12.69 | 95.2 | 0.99× | 2 |
| segmented × 3 | 13.55 s | 12.84–14.26 | 88.6 | 0.92× | 3 |

All 8 trials completed with 1200/1200 frames.

**Reading it honestly.** For a short, fast encode, segmenting does not pay off here:
- **One worker:** segmenting costs almost twice the time. That is per-segment process start-up,
  the separate audio task and assembly, with no parallelism to offset them.
- **Two or three workers:** parallelism only wins back that overhead. A third worker adds nothing.
- **Dispatch latency:** SQS dispatch adds up to about 2 s per wave of tasks (the dispatcher's tick),
  and a segmented job has several waves.

Longer, slower encodes give parallel workers more to share. The lab exists so that question is
answered by a measurement, not assumed.

The first benchmark run on this branch failed: three of its four trials were rejected, as described
below. It is kept in the history as it happened.

### Chaos: crash a worker (SIGKILL), 40 s 1080p test job, `slow`, 10 s segments

| Time after injection | What happened (from Postgres) |
|---|---|
| 0 s | Worker `a40e5ad46360` killed mid `video_segment` |
| 4.5 s | Controller saw exit code 137 (`worker_failed`) and released its task without waiting for the lease |
| 4.9 s | Replacement worker started |
| 14.3 s | The task restarted on another worker (attempt 2) |
| 37.5 s | Job completed, 1200/1200 frames, no dead tasks |

### Chaos: hang a worker (container paused)

| Time after injection | What happened |
|---|---|
| 0 s | Worker `19ca0f78512e` frozen mid `video_segment` |
| 37.0 s | The task restarted on another worker (attempt 2): the reaper recovered it when its 30 s lease expired, plus back-off |
| 39.4 s | Controller declared the worker unhealthy (no heartbeat for ≥ 20 s), then unpaused, killed and removed it |
| 54.1 s | Job completed, 1200/1200 frames, no dead tasks |

A hang is detected about 8 times more slowly than a crash. A crash is visible to Docker at once;
a hang is only visible as missing heartbeats. Here the lease-based reaper beat the controller by
2.4 s.

## Bugs found by running it live, and fixed

1. **Segmented benchmark trials were rejected.**
   - **Cause:** planning a segmented job reads the source's frame timing, and the controller
     (which drove the trials) deliberately has no access to the media volume.
   - **Fix:** the API now plans every trial's job when the benchmark is created, *held* (paused and
     unclaimable). The controller only releases it, and times are measured from the release.
   - **Side effect:** an unusable input is now rejected up front instead of failing mid-run.
2. **Single-pass outputs had no frame count,** so benchmarks could not compare frames or
   throughput. The worker now counts the output's frames after a single-pass encode, as assembly
   already did for segmented jobs.
3. **The first chaos experiment never found a target.**
   - **Cause:** the test job's 4 s segments at 720p each finished in under 2 s. The controller's
     5 s tick and the workers' 5 s heartbeats never saw a task old enough to target.
   - **Fix:** chaos test jobs now encode at source resolution in 10 s segments. An experiment fails
     at once, with a clear reason, if its test job ends before anything could be targeted.
4. **Test isolation.** `cluster_policy` was not reset between tests, so one failing test could
   leave the policy pinned for the next. It is now truncated with the other tables.

## Safety

- Starting a benchmark or a chaos experiment needs the admin role. Chaos also needs `confirm: true`
  and a confirmation in the UI. Both are recorded in the audit log.
- The API only writes rows; the controller acts.
- Targets are restricted to running, non-draining, busy containers labelled
  `com.rendergrid.managed-by=controller`. The label is re-checked by the Docker client before every
  kill, pause or unpause; a test confirms another project's container is refused.
- The only new Docker operations are pause and unpause, both fixed and label-checked. The socket
  proxy's permissions are unchanged.
- One chaos experiment and one benchmark trial run at a time. Inputs are limited to 120 s and
  benchmarks to 12 trials.
- The saved worker policy is restored when a benchmark completes, fails or is cancelled.
- Exports are safe to open:
  - CSV cells that start with `= + - @` are prefixed, against spreadsheet formula injection.
  - The HTML report escapes all text, loads nothing external and is served with
    `Content-Security-Policy: default-src 'none'`.

## Tests

**144 pass, 9 of them new: 8 for the laboratory and 1 Docker client test.** They cover:
- the full benchmark driver with real FFmpeg jobs: held jobs unclaimable, pool pinning, waiting for
  an idle pool, measurements, policy restore
- fairness and pool timeouts
- cancellation and input limits
- safe exports
- chaos permissions, confirmation and the one-at-a-time rule
- narrow target selection
- fail-fast when the test job ends first
- a full crash → release → restart → verified-completion timeline built from real records
- pause and unpause refusing non-RenderGrid containers

## Known limitations

- Speed-ups are measured on this Mac only, so they show how this setup behaves, not how it scales
  in general.
- Benchmark wall time includes the dispatch latency of the active queue mode, which is recorded in
  each run's environment.
- The Chaos Lab covers worker failures only. Database, Redis or network failures are deliberately
  out of scope, because they would touch shared services. SQS poison messages are on the Smart
  Scheduler page.
- VM CPU averages come from the controller's 5 s samples, so very short trials have few samples.
