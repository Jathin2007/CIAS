# Experiments: every measured result

All results were measured on one MacBook Air M4 (16 GB). The Docker VM has 10 CPUs and 8 GB.
Each worker gets 2 CPUs, 1 GiB and 2 FFmpeg threads.

Inputs are FFmpeg test patterns with audio, so real footage encodes differently; the method is the
same. Raw data:
- benchmark runs: Benchmark Lab, exported as CSV and HTML
- chaos runs: Chaos Lab
- acceptance runs: `docs/evidence/`

## 1. Does splitting a video across workers make it faster?

**It depends on how heavy the encode is.** Each segment adds a fixed cost: process start-up,
seeking, a separate audio task, assembly, and dispatch latency. Parallelism pays only when the
encoding work is large compared with that cost.

### Heavy encode: 40 s 1080p, `medium` preset, CRF 23, full resolution, 6 s segments

Local mode (no SQS latency), 2026-11-28:

| Configuration | Wall time | Frames/s | Speed-up | Workers used | VM CPU |
|---|---|---|---|---|---|
| single × 1 (baseline) | 33.9 s | 35.4 | 1.00× | 1 | 18% |
| segmented × 1 | 37.5 s | 32.0 | 0.90× | 1 | 17% |
| segmented × 2 | 24.7 s | 48.6 | **1.37×** | 2 | 31% |
| segmented × 3 | 21.4 s | 56.1 | **1.59×** | 3 | 44% |

### Fast encode: 40 s 1080p → 720p, `veryfast`, CRF 28, 6 s segments, 2 repeats

Hybrid mode (SQS dispatch), 2026-11-28; median of 2 repeats:

| Configuration | Median wall | Range | Speed-up |
|---|---|---|---|
| single × 1 (baseline) | 12.5 s | 12.0–13.0 | 1.00× |
| segmented × 1 | 23.3 s | 20.9–25.7 | 0.54× |
| segmented × 2 | 12.6 s | 12.5–12.7 | 0.99× |
| segmented × 3 | 13.6 s | 12.8–14.3 | 0.92× |

**Phase 2 (2026-11-27, `scripts/compare-strategies.sh`):** about 1.5× with 3 workers, 1.1× with 2,
and 0.9× with 1, in line with the heavy encode above.

**Conclusion.** For heavy encodes, three workers on this machine give about 1.6×, not 3×:
- the workers share one M4
- the audio task and assembly run serially
- every segment pays a start-up cost

For light encodes, segmenting is no faster, and on one worker it is slower. RenderGrid therefore
defaults to single-pass encoding and offers segmented encoding as a choice.

All outputs kept 1200/1200 frames.

## 2. Recovering from failures

| Failure (how it was caused) | Detected | Work resumed | Job finished | Frames |
|---|---|---|---|---|
| Worker crash, SIGKILL via Chaos Lab (hybrid, 5B build) | 4.5 s, container exit | task restarted +14.3 s (attempt 2) | +37.5 s | 1200/1200 |
| Worker crash, acceptance run (hybrid) | 4.4 s | +14.2 s | +42.4 s | 1200/1200 |
| Worker crash, acceptance run (local) | 4.5 s | +8.2 s | +39.0 s | 1200/1200 |
| Worker hang, container paused via Chaos Lab | 39.4 s, missing heartbeat | +37.0 s via lease expiry (the reaper beat the controller) | +54.1 s | 1200/1200 |
| Worker SIGKILL by hand mid-segment (Phase 5B, SQS) | ≤ 5 s | re-dispatched as a new message; the orphaned message reappeared 54 s later and was acknowledged as a duplicate | completed | 720/720 |
| Docker Desktop shut down mid-job (Phase 2) | on restart | finished segments reused from the checkpoint | completed | all |
| SQS poison message (Phase 5B) | — | moved to the dead-letter queue by SQS after 3 receives, in 19 s | — | — |
| **Unplanned:** the containers lost internet in hybrid mode for about 13 minutes; AWS login refreshes then failed until 11:22 (2026-11-28) | dispatch errors logged every 2 s | dispatch resumed by itself when the connection returned | the stuck job completed at 11:23, one minute after recovery | 1200/1200 |

**What the unplanned outage taught us:**
- Hybrid mode depends on the network, as documented; local mode does not, and passed 15/15 offline.
- The credential broker used to refuse callers when a refresh failed, even though its cached
  credentials were still valid. It now serves them until they are about to expire (regression
  test `test_broker_serves_valid_cached_credentials_when_a_refresh_fails`).

## 3. Elasticity

**Phase 3 live trace:**
- Demand rose to 3 at +4 s.
- A second worker started at +7 s and a third at +13 s.
- The job completed at about +22 s.
- About 30 s later the newest idle worker was drained; it exited with code 0. The pool returned
  to 1, one drain per surplus window.

**Acceptance runs:**
- scale-up events within seconds of demand
- a scale-down drained a worker 20 s after the work finished (idle 34 s)

**Bug found by acceptance testing and fixed.** After the API image alone was rebuilt, a controller
still on the old build treated every new worker as outdated and replaced it in a loop, so capacity
fell through replacements rather than scale-down. The controller now follows the image its newest
worker runs.

## 4. Cloud services (hybrid mode)

- **S3, Phase 5A:**
  - SHA-256 is verified per upload (per part for multipart) and downloads are re-hashed
  - presigned downloads are version-pinned and expire after 5 minutes
  - a version was recovered after a delete marker
- **SQS, Phase 5B:**
  - exactly 6 sends and 6 deletes for a 6-task job, after fixing false re-sends caused by
    SKIP LOCKED
  - round trip on the DLQ: send 433 ms, receive 435 ms, delete 520 ms
  - an idle worker makes about 3 `ReceiveMessage` calls a minute
- **Least privilege:** 13 of 13 IAM permission checks behaved as intended for the app and worker
  roles.
- **Credential refresh:** survived a real `aws login` token expiry once the session cache was
  writable.

## 5. Local AI

| Call | Median latency (7 days) |
|---|---|
| Copilot chat | 13.2 s |
| Workflow draft | 14.1 s |
| Job diagnosis | 15.0 s |
| Action proposal | 10.1 s |

- **Acceptance runs:** answers in 10.0 and 13.5 s, with no unverified numbers.
- **Workflow drafts:** valid on the first attempt in both runs (8.2 and 11.9 s).
- **AI down:** with the model unreachable, AI endpoints answered `unavailable` while a job was
  still accepted and completed by the workers.

## 6. Speech (Phase 6)

| Input | Audio | Time | Real-time factor | Result |
|---|---|---|---|---|
| English, worker (local mode) | 30.8 s | 4.3 s | 0.14× | 9 segments, `en` p=1.00, word-perfect |
| English, one-off container with CPU contention | 12.9 s | 7.5–17 s | 0.6–1.3× | two words misheard |
| Hindi | 6.1 s | 34 s (was up to 158 s before the guards) | 5.6× | `hi` detected, but written in Urdu script; flagged low-confidence |

- Burning 9 subtitle cues into a 31.9 s video, reusing the transcript: an 8.6 s encode.
- Transcript Q&A: correct answer in 7.4 s, 2/2 citations verified.
- Summary with 6 chapters: 17.3 s, with one small overstatement ("are stored" for "can be stored").

## 7. Acceptance runs (the specification's 15 criteria)

| Run | Mode | Result | Notes |
|---|---|---|---|
| `acceptance-20261128-0944-hybrid` | S3 + SQS | 14/15 | Criterion 7 failed and exposed the controller image bug (fixed) |
| `acceptance-20261128-0953-local` | local, offline-capable | **15/15** | Workers verified to have no internet route |
| `acceptance-20261128-1000-hybrid` | S3 + SQS | 11/15 | Run during the unplanned network outage (section 2); not a code failure, kept as evidence |
| `acceptance-20261128-1125-hybrid` | S3 + SQS | **15/15** | After the controller and broker fixes: crash detected at 4.4 s, 1200/1200 frames, scale-down 15 s after work finished |

| `acceptance-20261129-0825-local` | local | **15/15** | v1.1.0 with Phase 6 speech (no regressions) |

The specification's 15 acceptance criteria pass in both modes on the v1.0.0 build; v1.1.0 was rechecked in local mode because the owner's AWS session had expired.
