# Phase 4 report: local AI integration

Date: 2026-11-28 · Branch: `phase-4/ai` · Version 0.4.0

## Summary

RenderGrid now has an AI Copilot, natural-language workflows and AI job diagnosis, all running on
`qwen2.5:3b` through the native macOS Ollama. Nothing is sent outside the machine. The model only
proposes: the backend validates every proposal, and nothing changes until the user approves. When
Ollama is unavailable, the AI features return a clear 503 and the rest of RenderGrid keeps working.

## Built

- **AI client.** One request at a time, a 4096-token context, a timeout and a 5-minute
  keep-alive. Every call is audited with its status, latency, model-load time and token count.
- **Model catalogue.**
  - `qwen2.5:3b` is enabled.
  - `gemma4` is disabled until a memory test shows it fits.
  - `qwen3.6` is excluded: at 23 GB it is larger than this machine's memory.
  - Models can be unloaded to free memory. RenderGrid never downloads, replaces or deletes them.
- **Copilot.**
  - Answers are streamed, and grounded in a bounded, factual snapshot of the system: cluster,
    policy, jobs, failures, events, measured throughput and storage.
  - Untrusted text (file names, errors, logs, event messages) is cleaned and isolated in `<data>`
    blocks.
  - The exact snapshot the model receives is viewable in the UI.
- **Proposed actions.** Five allowlisted kinds: set worker policy, and retry, cancel, pause or
  resume a job. Each proposal is validated against live state and may only change what the user's
  own words asked for. It is single-use, expires after 15 minutes, runs only on approval, and is
  audited in both the job timeline and the cluster events.
- **New media operations.**
  - **Trim:** frame-accurate, re-encoded.
  - **Extract audio:** M4A or MP3.
  - **Thumbnail:** a JPEG, never upscaled.

  Outputs can feed further jobs, and deleting a file removes its whole chain of derived jobs.
- **Workflows.** A natural-language request becomes a plan of up to 6 steps. The plan is validated:
  - references between steps, and cycles
  - parameter allowlists
  - media types and durations flowing through the steps
  - unsupported operations, reported with a reason rather than faked

  Then it is cross-checked against the request text, given an estimate from measured throughput,
  and shown to the user. After approval, each step runs as a chained job.
- **Diagnosis.** A schema-validated explanation of a failed job, built from its record, tasks,
  events and FFmpeg log. Every piece of evidence it quotes is checked against the data it was sent.

## Live results (qwen2.5:3b on the M4)

**Copilot.** First token at 9.1 s on a cold start; full answers took 13–19 s. Its claims were
compared against the live state:
- Correct: worker count, worker name, Docker VM memory, job counts and measured throughput.
- Wrong, before the fixes:
  - **An invented "60% CPU".** The data said 0.4%. Now caught by the number check.
  - **The current mode reported as "economy".** It had read the list of mode definitions as the
    current state; fixed in the context and prompt.
  - **The media-file count read as "46 GB".** Mitigated by renaming the field; the number check
    cannot catch this kind of misattribution.

**"Set the maximum number of workers to 2."** The model replied "has been set to 2", which was
untrue. Its proposal also turned autoscaling off, which the user had not asked for. After the fixes:
- The proposal changes only the maximum.
- The claim of having acted is flagged in the UI.
- The original proposal was rejected, and the policy never changed.

**Workflow drafts (10–18 s).**
- *"Convert this video to 720p, compress it and generate subtitles using minimum computing
  resources"* produced a compress step at 720p in economy mode, plus subtitles flagged as
  unsupported ("needs the Whisper module (planned for Phase 6)"). The plan was blocked as invalid.
- *"Cut the first 10 seconds, make it 480p, and save a thumbnail at 3 seconds"* produced a valid
  plan: trim, then compress the trimmed clip to 480p, then a thumbnail.

  After approval it ran in 8.1 s: a 10.0 s trimmed clip, an 854×480 version of 0.4 MB (from
  8.7 MB), and a 640×360 JPEG.

**Diagnosis (15 s).** It correctly summarised a real failure, a lease expiring on attempt 3/3. Its
suggested fix was generic, because the true cause (a stale worker image) is not in the job's data.

## Bugs found by live testing, and fixed

1. **Single-operation jobs never completed.** Only `transcode` and `assemble` tasks marked a job
   complete. Fixed with an explicit list of final task kinds.
2. **Workers kept running old code after a rebuild.** A worker still on the previous build failed
   new task kinds until the task was dead-lettered. The controller now compares each worker's image
   with its own and replaces outdated workers, draining idle ones first. Verified live.
3. **Healthy workers were killed after the Mac slept.** Heartbeats expired while the VM was frozen.
   A heartbeat must now be missing for at least 20 s across ticks, and a gap between controller
   ticks resets the timers.
4. **The evidence check was too strict.** It was defeated by JSON punctuation around quotes; it now
   compares letters and digits only.
5. **The trim estimate used the source's length** instead of the trimmed length.

## Tests

**98 pass.** The AI tests use a fake Ollama that checks request contents, and cover:
- grounding in real data
- untrusted text staying inside its data block, including an injected `</data>` and escape
  characters
- the propose → approve → audit flow
- rejection of out-of-range, unknown-job and wrong-state proposals
- proposals limited to the fields the user asked about
- claimed actions being flagged
- Ollama being unreachable (503) while media processing still completes
- the busy slot (429)
- malformed model output (502)
- the evidence check
- validation and cross-checking of workflow drafts

The workflow tests cover validation, chained execution, failure propagation, cancellation and
deletion of whole chains. The media tests cover the three new operations and their input checks.

## Known limitations

- A 3B model makes factual mistakes. The checks catch invented numbers and claimed actions, but not
  every misattribution of a real number. The UI says so.
- Latency is 5–20 s per call on this machine, and only one call runs at a time.
- Workflows are trees: each step has one input. Merging several inputs is not supported yet.
- Proposed actions and the AI endpoints are unauthenticated until Phase 5 adds authentication.
  They are reachable on localhost only.
