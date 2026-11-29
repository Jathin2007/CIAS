# Phase 6 report: speech (transcription, subtitles, transcript Q&A)

Date: 2026-11-29 · Branch: `phase-6/speech` · Version 1.1.0

## Summary

RenderGrid now transcribes speech locally with Whisper, writes SRT, VTT, TXT and JSON subtitle
files, burns subtitles into a copy of a video, and answers questions or writes summaries from a
transcript with the local model. Every answer's citations are checked against the transcript
before it is shown.

- **Where it runs:**
  - transcription and burn-in: ordinary jobs on the existing workers
  - Q&A and summaries: the same local Ollama model (`qwen2.5:3b`)
  - all of it in **the AI Workspace** page
- **Workflows:** `transcribe` and `subtitles` are now workflow steps. "Generate subtitles" is no
  longer refused by the Copilot.
- **Approved by the owner before anything was downloaded:**
  - the Whisper **base** multilingual model, 147.9 MB
  - the Python packages it needs
- **Offline:** after the one-time download, everything works with no internet.

Highlight extraction and predictive scheduling from the original Phase 6 list were deliberately
left out. Neither could be made accurate enough to present honestly with the tools available.

## Design

- **Model supply chain.**
  - `scripts/fetch-model.sh` downloads `Systran/faster-whisper-base` at a **pinned revision**
    (`ebe41f70d5b6`).
  - The weights file (145,217,532 bytes) is checked against the **SHA-256 Hugging Face
    publishes**. Every file's size and hash is recorded in a manifest, and a partial download is
    never left behind.
  - Models live in a dedicated `rg-models` volume, **mounted read-only** into the API and workers.
    Workers never download anything; in local mode they have no internet route at all.
- **Packages.** These are pinned exactly, and each pin had been public for at least two weeks:
  - `faster-whisper` 1.2.1
  - `ctranslate2` 4.9.0. The resolver chose 4.9.1, which was only 7 days old.
  - `onnxruntime` 1.32.0, `av` 19.0.2, `tokenizers` 0.23.3, `numpy` 2.5.5
  - `huggingface-hub` 2.4.0. The resolver chose 2.5.0, which was 3 days old.

  `pip-audit` found no known vulnerabilities.
- **Jobs.**
  - `transcribe` produces a transcript record plus files.
  - `subtitles` produces a re-encoded video with the subtitles rendered by libass, keeping the
    original audio. It **reuses an existing transcript** of the same file, so Whisper doesn't run
    twice.
  - Workers report progress and check for cancellation or lease loss between segments.
  - A transcript is committed in the same transaction as the task's completion, so a worker that
    lost its lease leaves nothing behind.
- **Audio decoding.** The system FFmpeg decodes audio to 16 kHz mono with a fixed argument list.
  `faster-whisper` 1.2.1 calls PyAV 19 with an argument PyAV 19 removed, which was found
  immediately, and this also keeps one decoder for the whole platform.
- **Subtitle safety.**
  - Characters that players interpret as markup (`< > { } -->`) are neutralised in SRT and VTT.
  - Burn-in accepts only server-generated job paths in the FFmpeg filter expression, checked
    against a strict pattern.
- **Grounded Q&A.**
  - The transcript is cleaned and fenced in a `<data>` block that the system prompt declares to be
    data. A test injects "Ignore previous instructions" as speech and confirms it is passed as data.
  - Answers must cite `[mm:ss]` moments. Each citation is **verified**: the time must fall within
    speech, and the quoted words must occur at that point (across adjacent segments).
  - Summary chapters outside the recording or out of order are dropped and reported.
  - Transcripts too long for the 4096-token context are cut down: for a question, to the segments
    most relevant to it; for a summary, to an even sample. The answer says so.
- **Honest quality signals.** Each transcript records the language confidence, the mean
  log-probability and how many segments were dropped as likely hallucinations (runs of one
  character, very repetitive text, or very low model confidence). Low-confidence results are
  flagged in the UI.
- **Bounded time.** Whisper's fallback is limited to two temperatures, and a transcription that
  takes more than 8× the audio length stops with a clear error instead of hogging a worker.

## Measured on this Mac

| Input | Where | Audio | Time | Real-time factor | Result |
|---|---|---|---|---|---|
| 31.9 s English (macOS voice "Samantha") | worker, local mode | 30.8 s | 4.3 s | **0.14×** | 9 segments, `en` p=1.00, word-perfect |
| 12.9 s English | one-off API container, competing for CPU | 12.9 s | 7.5–17 s | 0.6–1.3× | "Subtitles" heard as "Cell titles", "Whisper" as "Wister" |
| 6.1 s Hindi (macOS voice "Lekha") | one-off container | 6.1 s | 25–158 s before the guards; 34 s after | 4–26× | `hi` detected (p=0.98), but **written in Urdu script** with invented characters; now flagged low-confidence |

| Step | Time |
|---|---|
| Burn 9 subtitle cues into the 31.9 s video, reusing the transcript | 8.6 s encode |
| Q&A: "How much memory does each worker have, and what happens when one crashes?" | 7.4 s, correct, 2/2 citations verified |
| Summary and 6 chapters | 17.3 s, chapters in order |

The summary contained one small overstatement: "Videos **are** stored in a private S3 bucket",
where the recording says they **can be**. Citation checks catch invented quotes, not every shade
of meaning.

**What this means:**
- The base model is **reliable for English** and fast enough to demonstrate live.
- **It is not usable for Hindi or Telugu.** A larger model, such as `small` at 486 MB or `medium`,
  would be needed. It would use more of a worker's 1 GiB and is not installed. RenderGrid says
  this in the UI rather than presenting bad text as a transcript.

## Bugs found by running it live, and fixed

1. **PyAV 19 incompatibility.** `faster-whisper` 1.2.1 passed an argument PyAV 19 no longer
   accepts. Fixed by decoding with the system FFmpeg.
2. **Whisper's fallback turned a struggling transcription into a slow one.** Hindi took 158 s for
   6 s of audio. Fixed with limited fallback, hallucination filters, quality flags and a time cap.
3. **Citations that span a segment boundary were wrongly rejected.** Whisper split "…another worker
   finishes | it.", and the checker looked inside single segments only. It now searches the
   matching segments and their neighbours, joined in order. A regression test covers it.
4. **Hybrid mode waited because the owner's AWS login session had expired overnight**
   (`LoginRefreshRequired`). This is working as designed: workers wait with a clear message. The
   live check ran in local mode; the owner runs `aws login --profile rendergrid` to resume hybrid
   mode.

## Tests

**159 pass, 9 of them new speech tests.** The real-model test is skipped if the model isn't
installed. The new tests cover:
- well-formed SRT/VTT with neutralised markup, and timestamp formatting
- the hallucination filters
- the fetch rejecting a tampered file and leaving no partial download
- workflow typing: text outputs can't feed video steps; a subtitle *file* request maps to
  `transcribe`
- citation verification, including prompt injection in speech and a quote across a segment boundary
- chapter validation
- relevance-based selection within the context budget
- jobs rejected without audio or without a model
- the real model end to end: transcribe, then burn subtitles reusing the transcript

The existing tests that expected subtitles to be "unsupported until Phase 6" were updated to
check operations that are still unsupported (watermark, translation).

## Known limitations

- **Languages.** The base model is measured as reliable for English only. Other languages are
  allowed but flagged low-confidence, and Indian languages need a larger model.
- **Synthetic voices.** Test audio is macOS text-to-speech: clear speech with no noise. Real
  recordings with noise, accents or several speakers will be less accurate.
- **One model in memory per worker** (about 0.3 GB for base, int8), held after first use. With 3
  workers that is about 0.9 GB of the 8 GB Docker VM.
- **The local LLM can overstate.** Citation checks verify quotes and times, not every nuance of the
  answer.
- **No translation or speaker labels.** Translation is still reported as unsupported.
