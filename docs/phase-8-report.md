# Phase 8 report: completion audit

Date: 2026-11-30 · Branch: `phase-8/completion` · Version 1.2.0 · Mac M4, 16 GB · Ollama `qwen2.5:3b`

Every feature below was implemented, run, and checked against **real outputs**: probed codecs and
dimensions, measured pixels, served and played playlists, re-hashed S3 objects, restored tables.
A successful API response alone was never treated as proof.

**Legend:**
- **Works**: verified on real output in the stated modes.
- **Partial**: works, with a measured limitation.
- **Unverified**: implemented, but not exercised live.
- **Not done**: not built.

## 1. Media processing

| Feature | Status | Evidence (actual results) |
|---|---|---|
| Format conversion: WebM (VP9/Opus), MKV, MOV, HEVC MP4, GIF | **Works** (both modes) | Tests probe every output's codec and size. Hybrid live: WebM `vp9 854×480 31.87 s opus`, MKV `h264 1280×720`, GIF `426×240, 15.0 s` |
| Batch processing | **Works** (both modes) | One operation over up to 20 files; unknown files are refused with a reason. Hybrid: 3/3 thumbnails via API, then 2/2 via the **Job Manager UI** |
| Text watermark | **Works** (both modes) | Pixel check: SSIM of the watermarked corner below 0.9, the untouched corner above 0.9. Text with `%{pts} ' : , [x]` is drawn literally. Hybrid: `h264 1280×720` with audio kept |
| HLS streaming | **Works** (both modes) | Renditions never upscaled (720p dropped on a 360p source); playlists and segments served; `../` paths refused. **Played in the app:** 640×360 rendition, 3.9 s into 31.9 s. Hybrid job: `360p×8, 720p×8` segments in 24 s |
| HLS in browsers without native HLS (hls.js) | **Unverified** | Implemented with hls.js 1.7.4 (pinned, 0 vulnerabilities), but the app's browser plays HLS natively, so the hls.js path never ran |
| Video quality analysis | **Partial** (both modes) | SSIM, PSNR and loudness measured against the **true source** of each output. A better encode scores higher (test). Hybrid, MKV at 64% of the source: SSIM 0.9408 ("fair"), PSNR 23.8 dB, −16.3 LUFS. **VMAF is not compiled into this FFmpeg**, so it is not claimed. Clicked live with the job-page button |

## 2. Intelligent scheduling

| Feature | Status | Evidence |
|---|---|---|
| Processing-time prediction | **Works** | A line fitted per operation on this machine's completed jobs; **no prediction with fewer than 3 similar jobs**. Leave-one-out error is reported. Test: 3 jobs → prediction → stored on the next job → scored by `/predictions/accuracy`. The UI shows "No prediction yet" honestly on first runs |
| Deadline-aware scheduling | **Works** (existing) | Earliest-deadline-first ordering and at-risk escalation from Phase 3; its tests still pass |
| Predictive autoscaling | **Partial** | The controller computes a Little's-law forecast (tasks arrived × median task time) and can pre-warm workers up to the policy maximum; pinned pools ignore it. Unit-tested and published in cluster state and CloudWatch. **No pre-warm was observed live:** this session's load never arrived in bursts |
| Anomaly detection | **Partial** | Rules for slow jobs (vs prediction), straggler segments, failure bursts, memory pressure and stuck queues. Each opens once and closes when it clears (tested). **None fired live:** there were no real faults while it ran |

## 3. AI media

| Feature | Status | Evidence |
|---|---|---|
| Scene detection | **Works** | Cuts found at 2.0 s and 4.0 s in a test video with known cuts. The live demo video (one continuous shot) correctly shows 0 cuts |
| Highlight extraction | **Partial** | An explainable score from audio energy, scene cuts and speech density, recording why each pick stands out. Live: 3 picks using 31 s of audio and 9 transcript segments. **Not compared with human judgement** |
| AI short-video generation | **Works** | The best highlights are concatenated, optionally vertical 9:16, with subtitles re-timed to the new timeline. Live: `h264 720×1280, 14.97 s, aac`, 7 subtitle cues |
| Subtitle translation | **Partial** | Local model; keyed lines, a per-line fallback, a writing-system check, and removal of invented commentary (found live and fixed). Spanish, French and German are understandable; German mistranslated "unprivileged" as "untrustworthy". Hindi took 127 s for 9 lines and is often wrong in meaning, so **Hindi, Telugu and Tamil are flagged low-confidence**. Clicked live in the AI Workspace (German, 29.5 s) |
| Semantic video search | **Partial** | **No embedding model is available:** qwen2.5:3b returns HTTP 501 for embeddings, and you asked not to add models. Built instead from keyword ranking, local-model query expansion and a per-passage yes/no relevance check. Live probes: "RAM" and "crashes" found; "pizza recipe" correctly returns nothing; "files in the cloud" **missed** the S3 sentence. About 10–20 s per search. Clicked live in the UI |

## 4. AWS (hybrid mode; every resource approved by the owner first)

| Feature | Status | Evidence |
|---|---|---|
| PostgreSQL backup to S3 | **Works** | `pg_dump` → 193,677 bytes, 175 entries → S3 with checksum verified (version-pinned) |
| Restore from S3 | **Works** (verification path) | Downloaded and SHA-256 re-checked → restored into a scratch database → **all 23 tables restored**, row counts equal to live except the two always-growing tables → scratch database dropped |
| Restore into the live database | **Unverified** | `restore.sh --into-live` (typed confirmation) is implemented but deliberately not run against your real data |
| AWS Lambda | **Works** | `rendergrid-object-verifier` (Python 3.12, arm64, 128 MB) is triggered on every `app/` object. It **independently re-hashed the backup and matched** `3ce68d50…`. 0 errors |
| CloudWatch | **Works** | 7 custom metrics (the free tier allows 10); the app's metrics publish once a minute (points seen); 3 alarms (DLQ not empty, verifier errors, object mismatch), all **OK**. Read only with free-tier calls |
| AWS Budgets | **Works** | `rendergrid-monthly`: USD 1.00, e-mail at 50% actual and 100% forecast. Actual spend USD 0.00 |
| Terraform validation | **Works** | Terraform 1.17.2 (checksum-verified, project-local): `validate` ✓, `fmt` ✓. Read-only `plan`: **28 to import, 0 to add, 0 to destroy**; 10 updates that are tags or cosmetic only. **Not applied** |

## 5. Workflows, chaos, benchmarks

| Feature | Status | Evidence |
|---|---|---|
| Workflow execution with the new operations | **Works** | Convert, watermark, HLS, short, scenes and highlights in workflows, the builder and Copilot drafting, with typed media flow (reports and streams cannot feed video steps). End-to-end test: watermark → WebM plus scenes, completed, output probed `vp9` |
| Chaos experiments | **Works** | Acceptance criterion 8 in both modes: a worker SIGKILLed mid-segment, detected in 1.3 s (hybrid), and the job finished with every frame |
| Benchmarking | **Works** | Acceptance criterion 13: CSV and HTML export of the measured heavy-encode run (1.59× on 3 workers) |

## 6. Every page, button and API

- **Pages:** all **17 pages load with no crash and no error text**, clicked through in hybrid mode.
- **Clicked in the real browser (hybrid mode):**
  - the Media Studio operations form (HLS run, prediction note)
  - the HLS player
  - the job page's quality button and analysis report
  - the Job Manager's batch panel
  - AI Workspace search and translation
  - AWS Monitor and its refresh
- **APIs:** every new endpoint is covered by tests. New operations were also run live through the API in hybrid mode, and live in local mode (section 7).

## 7. Test results

| Run | Result |
|---|---|
| pytest (backend, real Postgres/Redis/FFmpeg/Whisper) | **176 passed** in 123 s; 26 of them new in Phase 8 |
| Frontend typecheck | clean |
| Acceptance, hybrid mode (`acceptance-20261130-1248-hybrid`) | **15/15** |
| Acceptance, local mode (`acceptance-20261130-1301-local`) | **15/15** |
| Live new-operations run, hybrid | all 8 operations completed, outputs probed (section 1) |
| Live new-operations run, local | all 8 operations, batch, translation and search completed; outputs probed (section 8) |

## 8. Local (offline) mode

Switched with `./scripts/mode.sh local`, so no AWS connection was made.

**Acceptance:** 15/15.

**Every new operation run live, with outputs probed:**
- watermark: `h264 1280×720 31.87 s aac`, 17.4 s
- WebM: `vp9 854×480 opus`, 32.7 s
- GIF: `426×240, 15.0 s`, 4.1 s
- scenes: 0 cuts on a continuous shot, which is correct
- highlights: 3 picks
- short: `720×1280, 15.0 s`, 5 subtitle cues
- MKV: `h264 1280×720`, 10.1 s
- quality: SSIM 0.9408, PSNR 23.8 dB, identical to hybrid mode, as expected for deterministic encodes

**Batch, translation and search:**
- a 3-file batch completed
- French translation in 27 s
- search in 16.8 s, with both relevant passages confirmed

**Predictions, now that history exists:**

| Operation | Predicted | Actual | Note |
|---|---|---|---|
| GIF | 4.0 s | 4.1 s | |
| WebM | 25.9 s | 32.7 s | |
| MKV | 27.8 s | 10.1 s | The first MKV ever: with no MKV history, the model fell back to all conversions, dominated by slow WebM encodes. Predictions sharpen as each format gains 3+ samples |

## 9. Bugs found and fixed in this phase

1. **qwen2.5:3b cannot produce embeddings** (Ollama returns 501). Search was redesigned without
   embeddings.
2. **Rating a list of passages 0–3 was meaningless:** the 3B model gave "pizza recipe" 3/3 on an
   unrelated passage. Replaced with one yes/no question per passage.
3. **Hindi translations were cut off mid-JSON.** Fixed with smaller chunks, one named field per
   line, and a per-line fallback.
4. **The model added its own commentary to translations** ("Note: the terms … are used
   interchangeably"). It is now removed, and padded lines are redone with a stricter prompt.
5. **The writing-system ratio could exceed 1** (Devanagari vowel marks weren't counted as letters).
   Corrected.
6. **CloudWatch cost risk:** per-area metric dimensions could have created 16 billable metrics, and
   `GetMetricData` is not free. Now 7 metrics with no dimensions, read with `GetMetricStatistics`.
7. **Terraform would have re-created 9 live resources** (missing import blocks from Phase 5). Added
   in `imports.tf`.
8. **Interrupted HLS jobs left a directory** that the cleanup couldn't remove. Fixed.
9. **The test suite was slow** (107 s spent rendering a Mandelbrot test video). Replaced with a
   cheap pattern.
10. **Display defects found in the browser:**
    - a blank source name on jobs that start from an output
    - "transcribed in 0.0 s" shown on translated transcripts
    - true peak missing from the loudness report

## 10. Not done, or deliberately left out

- **VMAF** isn't available in this FFmpeg build.
- **An embedding model** would be needed for true semantic search, and would mean a new model
  download, which you ruled out.
- **Live database restore** was implemented but not exercised on your real data.
- **Predictive pre-warming and anomaly detection** need real bursts and faults to be seen live.
