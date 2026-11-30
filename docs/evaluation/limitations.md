# Known limitations

This consolidates the limitations recorded in each phase report, as they stand at v0.9.0. Each
item says what is true now, why, and what would remove it. Items fixed in a later phase are listed
at the end.

## Scope and scale

- **One machine.** Every worker shares one MacBook Air (Docker VM: 10 CPUs, 8 GB). Adding workers
  adds isolation and concurrency, not hardware, and speed-ups are capped by the M4's cores.
  Measured results describe *this* machine.
  - *Would need:* more hosts, or cloud workers. ECS and EC2 were excluded to avoid charges.
- **At most 3 workers,** by design (`HARD_MAX_WORKERS`), to keep heavy work within the 8 GB Docker
  VM next to other projects.
- **Segmentation pays off only for heavy encodes.** For short, fast encodes, per-segment start-up,
  the separate audio task, assembly and dispatch latency cancel out the parallel gain. Measured
  results are in [experiments.md](experiments.md).
- **Variable-frame-rate sources** can only use single-pass encoding, because frame-exact
  segmentation needs a constant rate.
- **Supported operations:** compress/resize, trim, extract audio, thumbnail, transcribe and
  burned-in subtitles. Merging, watermarking, translation and streaming formats are reported as
  unsupported, not faked.
- **Speech recognition is reliable for English only.** The installed Whisper *base* model detected
  Hindi correctly but wrote it in the wrong script. Non-English transcripts are flagged as low
  confidence; Indian languages need a larger model (not installed). Test audio is synthetic
  (macOS text-to-speech), so noisy real recordings will be less accurate.
- **Workflows are trees.** Each step has exactly one input, so there is no multi-input merge.

## Reliability and operations

- **A hung worker takes longer to recover than a crash.** Measured: a crash is detected in about
  4.5 s; a freeze in about 37–40 s, through the 30 s lease plus back-off or the ≥ 20 s heartbeat
  grace. Shorter timers would cost more database writes and risk false kills.
- **There is one controller.** If it stops, workers keep running but nothing scales or heals, and
  the UI shows "controller offline". It adopts the running workers when it restarts.
- **Priority is strict, with no aging.** A steady stream of high-priority jobs can starve
  low-priority ones.
- **Deadline estimates** use recent throughput on this machine and apply to segmented jobs only.
- **macOS host CPU and memory are not collected,** because that needs a native agent. Docker VM
  and per-container figures are real, and the UI labels host figures unavailable.
- **The VM memory guard sees the Docker VM only,** not memory pressure on macOS itself.
- **Shared Docker host.** Other projects (`steward-main`, `micro-service`) run on the same Docker
  host. RenderGrid never touches them; its Docker client refuses any container without its labels.
- **Docker Desktop was killed by another tool.** The Hermes agent's WhatsApp bridge used to free
  port 3000 by killing whatever held it, which was Docker Desktop's backend. It was moved to port
  3300 on 2026-11-27. If Docker Desktop quits unexpectedly, check that nothing else claims ports
  3000 or 8100.
- **Interleaved FFmpeg logs.** Parallel tasks append to one per-job log, so lines from different
  tasks can interleave. Each command has a header line.
- **Only each task's last attempt has timestamps,** so time spent on earlier failed attempts is
  missing from timelines and cost figures.

## Cloud (hybrid mode)

- **Hybrid mode needs the internet and the owner's `aws login` session.** When the session
  expires, after up to 12 h, the owner runs `aws login --profile rendergrid`. Local mode needs
  neither and is the offline default.
- **SQS adds dispatch latency.** The dispatcher runs on a 2 s tick, which is visible in benchmark
  wall times in hybrid mode.
- **Duplicate SQS deliveries are harmless but cost requests:** each one is an extra receive and
  delete.
- **Older files are not uploaded to S3 automatically,** to save credits. They can be synced one by
  one.
- **The Terraform files have never been applied or validated.** Terraform is not installed, and
  `apply` needs explicit approval. The live resources were created with the AWS CLI.
- **Not built (each needs approval):**
  - presigned browser uploads, which need a bucket CORS rule
  - database and report backups to S3
  - an AWS Budgets alert, which the owner skipped for now

## Phase 8 features

- **No VMAF.** This FFmpeg build has no libvmaf, so quality is SSIM, PSNR and loudness.
- **Search is not embedding-based.** The only enabled model (qwen2.5:3b) cannot produce embeddings
  (Ollama returns 501). Search uses keywords, query expansion and a yes/no relevance check: about
  10–20 s per AI search, and it can miss relevant passages (it missed "files in the cloud" →
  "S3 bucket").
- **Translation quality.** Spanish and French are good; Hindi was slow (127 s for 9 lines) and
  often wrong in meaning, so Hindi, Telugu and Tamil translations are flagged as low confidence.
- **Highlights are a heuristic** (audio energy, cuts, speech density). They have not been compared
  with human picks.
- **Predictive pre-warming and anomaly rules are unit-tested,** but no pre-warm or anomaly fired
  live this session; that needs bursty load or real faults.
- **HLS streams stay local** (multi-file outputs are not synced to S3).
- **Live database restore** (`restore.sh --into-live`) is implemented but was not run against the
  real database. Restore was verified into a scratch database.

## Security

- **Plain HTTP on localhost.** The session cookie is therefore not `Secure`. Serving over a network
  would need TLS first (`RG_COOKIE_SECURE=true`).
- **All signed-in users can see all jobs and files.** Ownership limits changes, not reads, because
  the dashboards are cluster-wide.
- **The audit log is not tamper-evident.** There is no API to delete entries, but anyone with
  database access can edit them. Hash-chaining or shipping entries off the machine would fix this.
- **Fixed-window rate limits** can allow up to twice the limit across a window boundary.
- **The Docker socket proxy cannot inspect create-request bodies.** The fixed, hardened worker
  template and the label checks are the real guard (ADR-8).
- **No self-service password recovery.** An admin resets passwords, in the UI or with
  `python -m rendergrid.manage reset-password`.

## AI

- **A 3B local model makes factual mistakes.** Guards catch invented numbers, claimed actions,
  invalid workflows and wrong evidence, but not every misattribution of a real number; the UI
  says so.
- **One AI call at a time,** taking 5–20 s on this machine. AI features return 503 when Ollama is
  down; media processing is unaffected (acceptance criterion 12).

## Measurement

- **Synthetic test videos.** Benchmarks and acceptance runs use FFmpeg test patterns, which encode
  differently from real footage. The method is the same for any input.
- **VM CPU averages** come from 5 s controller samples, so very short trials have few samples.
- **Costs are hypothetical.** They are measured usage times prices the user enters. RenderGrid
  ships no prices, and the estimate is never a bill.

## Resolved in later phases

- **No authentication** on the cluster policy, AI actions and other endpoints (Phases 3–4).
  Resolved in Phase 5: sign-in, roles, ownership and an audit log.
- **Workers were scaled by hand** (Phase 2). Resolved in Phase 3: the autoscaling controller with
  self-healing and draining.
- **Hybrid mode broke at the first `aws login` token refresh** (found in Phase 5B). Resolved: the
  broker's session cache is writable and was verified across a real token expiry.
- **Segmented benchmark trials needed media access in the controller** (found in Phase 5).
  Resolved: their jobs are planned by the API and held until the controller releases them.
