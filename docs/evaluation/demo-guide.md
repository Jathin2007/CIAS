# Classroom demonstration guide

A 15-minute live demonstration that runs entirely on the MacBook Air, with Wi-Fi off. Every step
uses real data. If anything fails live, the fallbacks at the end use recorded evidence from
`docs/evidence/`.

## The day before (about 30 minutes)

1. **Free memory.** Quit heavy apps. Docker Desktop should show 8 GB for its VM.
2. **Start in offline mode:**

   ```bash
   ./scripts/mode.sh local
   ```
3. **Create your admin account** if you haven't yet. It also writes `.api-token` for the scripts:

   ```bash
   ./scripts/create-admin.sh
   ```

   For the role demo, also create a viewer account:

   ```bash
   ./scripts/create-admin.sh viewer1 viewer
   ```

   Fetch the speech model once, with internet (about 148 MB, verified):

   ```bash
   ./scripts/fetch-model.sh
   ```

   Then prepare the sample videos, including the spoken `demo-speech-en.mp4`. This runs preflight, starts the stack, generates the samples in
   `./samples` and runs the smoke test:

   ```bash
   ./scripts/demo-prep.sh
   ```
4. **Run the acceptance check** (about 10 minutes). Keep the evidence file it writes; it is your
   backup proof.

   ```bash
   ./scripts/acceptance.sh
   ```
5. **Warm the AI model** so the first Copilot answer isn't slowed by loading. Open the AI Copilot
   page and ask any question.
6. **Rehearse offline.** Turn Wi-Fi off and repeat steps 2–5 of the script below. Everything must
   work. In local mode nothing leaves the machine. Fonts are bundled at build time, and Ollama is
   local.

## On the day

- Wi-Fi **off**. Check that local mode is active: `./scripts/mode.sh` should print `local`.
- Run `./scripts/healthcheck.sh`. Every container should be healthy, and Ollama reachable.
- Open http://localhost:3000 and sign in as your admin. Open a second browser profile signed in as
  `viewer1`.
- Set the browser zoom to about 90% so the side-by-side panels fit the projector.

## Script (about 15 minutes)

| Time | Show | Say (the measured facts) |
|---|---|---|
| 0:00 | **Command Center** | "Everything here runs on this laptop: 10 containers, Postgres, Redis, FFmpeg and a local AI model. No paid services, and Wi-Fi is off." |
| 1:00 | **Media Studio** → upload `samples/demo-1080p-30s.mp4` → compress, *segmented*, turbo | "It's split into frame-exact segments. Each one is a task in Postgres, claimed atomically by a worker with a 30-second lease." |
| 2:00 | **Worker Cluster** while it runs | "Demand rose, so the controller started workers one per tick, after checking VM memory. Each worker is an unprivileged container with 1 GiB and 2 CPUs." Point at the decision log and the pool-vs-demand chart. |
| 3:30 | **Job page** → segment map, worker timeline, play the output | "Three workers in parallel. Assembly is lossless, and output frames equal source frames: verified, not assumed." |
| 5:00 | **Chaos Lab** → *Crash a worker* on the 1080p sample (confirm the dialog) | "This kills a worker with SIGKILL mid-task. Watch: the controller sees the exit within one 5-second tick, releases the task without waiting for the lease, and another worker redoes only that segment." Wait for the verdict: every frame present. |
| 7:00 | **Benchmark Lab** → open the latest run | "Measured on this machine: with a fast preset, splitting doesn't pay; with a heavy encode it does." Quote the numbers from [experiments.md](experiments.md). Export the HTML report. |
| 8:30 | **AI Copilot** → "How many workers are active and what is queued?" | "A local 3-billion-parameter model sees the real cluster state. Numbers it states are checked against the data, and it can only *propose* changes. I approve them, and the backend validates them first." |
| 10:00 | **Workflows** → "Cut the first 5 seconds, make it 480p, save a thumbnail at 2 seconds" → *Edit in builder* | "The model drafts it, the backend validates every step, and here I can change it by hand. It is checked again before it can run." Run it. |
| 11:00 | **AI Workspace** → `samples/demo-speech-en.mp4` → *Transcribe*, then ask "How much memory does each worker have?", then *Burn subtitles into a copy* | "Whisper runs on a worker, offline: about 31 seconds of speech in about 4. The answer cites the moments it used, and each citation is checked against the transcript; then the subtitles are burned into a copy." |
| 11:30 | **Viewer profile** → try to cancel a job | "Roles: a viewer is refused." Then on the **Security & Audit** page: "and the refusal is in the audit log, with who, what and when." |
| 12:30 | **Reports** → 7 days | "Everything is counted from records: jobs, retries, scale events, AI latency, lab results." Download the HTML. |
| 13:30 | **Settings / Cost Estimator** | "Costs are hypothetical: measured usage times prices I enter. RenderGrid ships with no prices." |
| 14:00 | (optional, needs internet) **Storage Manager** and the **Smart Scheduler** dispatch panel | "In hybrid mode the same app uses a private S3 bucket and SQS with a dead-letter queue, through least-privilege roles, all within the free tier." Show the recorded evidence instead if offline. |
| 15:00 | Questions | Keep `docs/evaluation/limitations.md` open for honest answers. |

## If something goes wrong

| Symptom | Do this |
|---|---|
| A page says "The API is not reachable" | Run `./scripts/healthcheck.sh`, then `./scripts/start.sh`. Data is kept. |
| Docker Desktop has quit | Restart it. Check nothing else holds port 3000 or 8100 (`lsof -i :3000`). Then run `./scripts/start.sh`. |
| The Copilot is slow or returns 503 | Ollama isn't running, or is loading the model: run `ollama list` and ask once more. Media processing is unaffected; that is acceptance criterion 12. |
| No worker scales up | Check the **Worker Cluster** policy is autoscale 1–3. A benchmark may have pinned it; it's restored when the benchmark ends. |
| A chaos experiment says "no busy worker" | Start it with the 1080p sample. Short inputs finish before a task can be targeted. |
| You need proof quickly | Open the latest `docs/evidence/acceptance-*.md` and the [experiments](experiments.md). |

## Shut down (keeps all data)

```bash
./scripts/stop.sh
```

Never run `docker compose down -v`: it deletes the database and media volumes.
