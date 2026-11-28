# Phase 5 report (part 3): Workflow Builder, Settings, Cost Estimator, Reports

Date: 2026-11-28 · Branch: `phase-5/platform` · Version 0.9.0

## Summary

This part completes Phase 5:

- **Workflow Builder:** draw a workflow as a graph of steps and inputs. It is checked by the same
  backend validator as Copilot drafts, and can be run only after that exact graph has been checked.
- **Settings:** admins enter cost-model prices. The page also shows the effective runtime
  configuration, read-only.
- **Cost Estimator:** measured usage multiplied by the prices entered in Settings, always labelled
  hypothetical.
- **Reports:** a 1-, 7- or 30-day account of what happened, built from recorded rows, with a
  self-contained HTML export.

## Workflow Builder

- **Graph rules.**
  - Each step has exactly one input, so a new connection replaces the old one.
  - Cycles are refused when you connect, and again by the backend.
  - Only video-producing steps (compress, trim) have an output handle; audio and images cannot
    feed another step.
- **Parameters.** Each step's parameters are edited with controls limited to the backend's
  allowlists: presets, heights, bitrates, widths, and numeric ranges.
- **Check, then run.**
  - "Check" sends the graph to `POST /workflows/validate`, which reports per-step errors on the
    nodes, warnings such as "max_height 720 does not reduce a 720p input", and an estimate.
  - "Approve and run" stays disabled until the backend has checked this exact graph and source
    file. Any edit makes the check stale.
- **AI drafts.** A Copilot draft on the Workflows page can be opened in the builder ("Edit in
  builder") and adjusted by hand.
- **Library.** React Flow `@xyflow/react` **12.12.1**, pinned exactly. It is the newest 12.x
  release, about four weeks old; the 13.0 major line is under two weeks old. npm audit reports
  0 vulnerabilities.

**Live check:**
- Drew trim (0–10 s) → compress → thumbnail on the 24 s 720p sample.
- The backend checked it: outputs 720p 10.0 s → 720p 10.0 s → image, a ≈ 20 s estimate, and one
  honest warning (compressing to 720p does not reduce a 720p input).
- Approved it. The run `My workflow` completed all three steps.

**Bug found while checking it in the browser.** On a 1024-px-wide window the canvas was only 334 px
wide. React Flow's default minimum zoom (0.5) then cut off the first and last steps, and its
fit-to-view also ran before the nodes had been measured.
- **Fix:** the side panel now sits below the canvas until extra-large screens, the view can zoom
  out to 0.25, and it refits only after the nodes are measured.
- **Result:** all four nodes fit in a 678 px canvas, measured in the browser.

## Settings

- **Cost model.** An admin enters prices. **RenderGrid ships with none**, because prices change
  and depend on region and plan.
  - Values are validated: non-negative, bounded, ISO currency code, unknown fields refused.
  - Each change is written to the audit log with the old and new values. Prices are not secret.
- **Runtime configuration.** Read-only, from `.env`, built from an explicit allowlist: modes,
  media limits, worker limits, AI settings and security settings. A test asserts that no tokens,
  database or Redis URLs, ARNs, or `http` URLs appear.

## Cost Estimator (hypothetical)

**Measured usage:**
- busy worker time: the sum of task run times in the window
- S3: bytes of the current object versions RenderGrid synced
- SQS: RenderGrid's own request counters. Counter retention went from 8 to 35 days, so a whole
  month can be measured rather than extrapolated from a week.

**How lines are priced:**
- A money figure appears only for lines with a price entered.
- The "same work on cloud vCPUs" line is a comparison and is never added to the total.
- Flows (requests, compute) are scaled from the window to a 30-day month. Storage is what is held
  now.

**Live, no prices entered:**
- 0.33 busy worker-hours and 237 task runs over 30 days
- 129 MB in S3
- 851 SQS requests over the one day counted so far
- no money figures, and a pointer to Settings

**Limitation:** only each task's last attempt has timestamps, so time spent on earlier failed
attempts is not counted.

## Reports

`GET /reports/summary?days=1|7|30` returns, and the HTML export prints:
- **Jobs:** status and type counts, compress wall-time median and p90 per strategy, bytes in and
  out, median size reduction.
- **Reliability:** retried and dead-lettered tasks, failed or unhealthy workers, task-recovery
  events, controller errors.
- **Cluster:** scale events, rolling replacements, peak workers, VM CPU average and maximum, peak
  memory.
- **Local AI:** calls by kind and status, with median latency.
- **Storage:** sync states.
- **Security:** audit outcomes and sign-ins.
- **Laboratory:** benchmark summaries and chaos verdicts.
- **Costs:** the hypothetical estimate.

The HTML export loads nothing external, escapes all text, is served with
`Content-Security-Policy: default-src 'none'`, and includes the raw JSON.

**Live, last 7 days:**
- 50 jobs: 49 completed, 1 failed
- 3.1 GB compressed to 467 MB, median −80.9%
- 10 retried tasks, 1 dead-lettered
- peak of 3 workers; 78 scale-ups and 15 scale-downs
- AI medians of 10–15 s
- both benchmark runs and all three chaos experiments, including the failed first attempt

## Tests

**148 pass, 4 of them new.** They cover:
- settings: empty prices by default, admin-only changes, validation, audit of changed fields
- cost arithmetic against seeded SQS counters: 3M requests in one day → 90M a month, minus 1M free
  → 89M × 0.4 = 35.6
- unpriced lines having no money figure
- report counts from real jobs run by a worker
- safe HTML export
- runtime settings never exposing secrets or URLs

## Known limitations

- The builder supports the four operations the backend can run. Unsupported Copilot steps are
  dropped when a draft is opened in the builder.
- The local draft is kept in this browser only.
- Cost figures are only as good as the prices entered, and are never a bill.
- Report percentiles over very few jobs are not meaningful; the counts are shown next to them.
