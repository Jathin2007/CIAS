"use client";

import { ArrowLeft, Pause, Play, RotateCcw, Sparkles, Square } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { SegmentMap, TaskTable, WorkerTimeline, shortWorker } from "@/components/task-views";
import { Button, Empty, ErrorNote, PageHeader, ProgressBar, Section, StatusBadge } from "@/components/ui";
import { AnalysisView } from "@/components/analysis-view";
import { HlsPlayer } from "@/components/hls-player";
import { MediaPreview } from "@/components/media-preview";
import { ai, api, opsApi, PRIORITY_LABEL, type Diagnosis, type JobDetail, type Media } from "@/lib/api";
import { bytes, duration, elapsed, reduction, resolution, shortId, time } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const JOB_TITLE = {
  compress: "Compression",
  trim: "Trim",
  extract_audio: "Audio extraction",
  thumbnail: "Thumbnail",
  transcribe: "Transcription",
  subtitles: "Subtitles",
  convert: "Format conversion",
  watermark: "Watermark",
  hls: "HLS streaming",
  quality: "Quality analysis",
  scenes: "Scene detection",
  highlights: "Highlights",
  short: "Short video",
} as const;

function QualityButton({ outputId }: { outputId: string }) {
  const router = useRouter();
  const [err, setErr] = useState<string | null>(null);
  return (
    <div className="mt-3">
      <Button
        variant="secondary"
        onClick={() =>
          api
            .createJobRaw({ type: "quality", input_asset_id: outputId, params: {} })
            .then((q) => router.push(`/jobs/${q.id}`))
            .catch((e) => setErr(e instanceof Error ? e.message : String(e)))
        }
      >
        Measure quality vs source (SSIM / PSNR / loudness)
      </Button>
      {err && <ErrorNote>{err}</ErrorNote>}
    </div>
  );
}

function DiagnosePanel({ jobId }: { jobId: string }) {
  const [d, setD] = useState<Diagnosis | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    setErr(null);
    try {
      setD(await ai.diagnose(jobId));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section
      title="AI diagnosis"
      note="The local model reads this job's record, tasks, events and FFmpeg log (as untrusted data) and explains what went wrong. Evidence it quotes is checked against the data it was given."
      aside={
        <Button variant="secondary" onClick={run} disabled={busy}>
          <Sparkles size={13} aria-hidden /> {busy ? "Analysing…" : d ? "Analyse again" : "Diagnose with AI"}
        </Button>
      }
    >
      {err && <ErrorNote>{err}</ErrorNote>}
      {d && (
        <div className="border border-line bg-surface p-4 text-[13.5px]">
          <p className="font-medium">{d.summary}</p>
          <p className="mt-2">
            <span className="text-muted">Likely cause: </span>
            {d.likely_cause}
          </p>
          <ul className="mt-2 space-y-1">
            {d.evidence.map((e, i) => (
              <li key={i} className="font-mono text-[12px]">
                <span className={e.found_in_data ? "text-sage" : "text-terracotta"}>{e.found_in_data ? "✓ in data" : "✗ not found in data"}</span> “{e.text}”
              </li>
            ))}
          </ul>
          <p className="mt-2">
            <span className="text-muted">Suggested fix: </span>
            {d.suggested_fix}
          </p>
          <p className="mt-2 font-mono text-[11px] text-muted">
            confidence {d.confidence} · retry {d.retry_recommended ? "recommended" : "not recommended"} · {d.model} · {(d.latency_ms / 1000).toFixed(1)} s
          </p>
        </div>
      )}
    </Section>
  );
}

function Compare({ input, output }: { input: Media | null; output: Media | null }) {
  const rows: [string, (m: Media) => string][] = [
    ["Size", (m) => bytes(m.size_bytes)],
    ["Duration", (m) => duration(m.duration_s)],
    ["Frames", (m) => (m.video_frames != null ? String(m.video_frames) : "—")],
    ["Resolution", (m) => resolution(m.width, m.height)],
    ["Video codec", (m) => m.video_codec ?? "—"],
    ["Audio codec", (m) => m.audio_codec ?? "—"],
    ["Bitrate", (m) => (m.bit_rate ? `${(m.bit_rate / 1000).toFixed(0)} kb/s` : "—")],
    ["Frame rate", (m) => (m.fps ? `${m.fps}` : "—")],
  ];
  return (
    <table className="w-full text-[13px]">
      <thead>
        <tr className="eyebrow border-b border-line text-left">
          <th className="py-2 font-normal" />
          <th className="py-2 font-normal">Input</th>
          <th className="py-2 font-normal">Output</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([label, f]) => (
          <tr key={label} className="border-b border-line">
            <td className="py-1.5 pr-4 text-muted">{label}</td>
            <td className="py-1.5 font-mono text-[12.5px] tabular">{input ? f(input) : "—"}</td>
            <td className="py-1.5 font-mono text-[12.5px] tabular">{output ? f(output) : "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Actions({ job, onChange, onError }: { job: JobDetail; onChange: () => void; onError: (e: string) => void }) {
  const [busy, setBusy] = useState(false);
  const run = (fn: (id: string) => Promise<unknown>) => async () => {
    setBusy(true);
    try {
      await fn(job.id);
      onChange();
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const live = ["queued", "running", "paused"].includes(job.status);
  return (
    <>
      {(job.status === "queued" || job.status === "running") && (
        <Button variant="secondary" disabled={busy} onClick={run(api.pauseJob)} title="Running tasks finish; no new tasks start">
          <Pause size={13} aria-hidden /> Pause
        </Button>
      )}
      {job.status === "paused" && (
        <Button disabled={busy} onClick={run(api.resumeJob)}>
          <Play size={13} aria-hidden /> Resume
        </Button>
      )}
      {job.status === "failed" && job.task_counts.total > 0 && (
        <Button disabled={busy} onClick={run(api.retryJob)} title="Re-run unfinished tasks; completed tasks are reused">
          <RotateCcw size={13} aria-hidden /> Retry from checkpoint
        </Button>
      )}
      {live && (
        <Button variant="danger" disabled={busy} onClick={run(api.cancelJob)}>
          <Square size={12} aria-hidden /> Cancel
        </Button>
      )}
    </>
  );
}

export default function JobDetailPage() {
  const { id } = useParams<{ id: string }>();
  const job = usePoll(() => api.job(id), 1500, [id]);
  const [showLog, setShowLog] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const log = usePoll(() => (showLog ? api.jobLog(id) : Promise.resolve("")), 3000, [id, showLog]);
  const j = job.data;
  const active = j && ["queued", "running", "paused"].includes(j.status);
  const segmented = j?.strategy === "segmented";
  const retried = j?.tasks.filter((t) => t.attempts > 1).length ?? 0;

  return (
    <>
      <div className="pt-6">
        <Link href="/jobs" className="inline-flex items-center gap-1 font-mono text-[11.5px] text-muted hover:text-ink">
          <ArrowLeft size={12} aria-hidden /> All jobs
        </Link>
      </div>
      <PageHeader
        index={`Job · ${id}`}
        title={j ? `${segmented ? "Parallel compression" : JOB_TITLE[j.type]} ${shortId(j.id)}` : "Job"}
        lede={
          j?.input_asset ? (
            <>
              Source: <span className="text-ink">{j.input_asset.original_filename || `output ${shortId(j.input_asset.id)} of an earlier job`}</span>
              {segmented && (
                <>
                  {" "}· {j.task_counts.total} tasks ({j.total_frames} frames in ~{j.segment_seconds}s segments)
                </>
              )}
            </>
          ) : undefined
        }
        actions={j && <Actions job={j} onChange={job.refresh} onError={setActionError} />}
      />
      {(job.error || actionError) && <ErrorNote>{job.error || actionError}</ErrorNote>}

      {j && (
        <>
          <div className="grid grid-cols-2 gap-y-3 border-b border-line py-5 sm:grid-cols-4">
            <div>
              <div className="eyebrow mb-1">Status</div>
              <StatusBadge status={j.status} />
            </div>
            <div>
              <div className="eyebrow mb-1">Elapsed</div>
              <span className="font-mono tabular">{duration(elapsed(j.started_at, j.finished_at))}</span>
            </div>
            <div>
              <div className="eyebrow mb-1">Tasks</div>
              <span className="font-mono tabular">
                {j.task_counts.completed}/{j.task_counts.total} done
                {retried > 0 && <span className="text-terracotta"> · {retried} retried</span>}
                {j.task_counts.dead > 0 && <span className="text-terracotta"> · {j.task_counts.dead} dead</span>}
              </span>
            </div>
            <div>
              <div className="eyebrow mb-1">Workers</div>
              <span className="block truncate font-mono text-[12px]" title={j.workers.join(", ")}>
                {j.workers.length ? j.workers.map(shortWorker).join(", ") : "—"}
              </span>
            </div>
            <div className="col-span-2 pt-2 sm:col-span-4">
              <div className="mb-1.5 flex justify-between font-mono text-[11.5px] text-muted">
                <span>
                  {j.strategy} · {j.mode} (≤{j.max_parallel} parallel) · {PRIORITY_LABEL[j.priority].toLowerCase()} priority
                  {j.deadline_at ? ` · deadline ${time(j.deadline_at)}` : ""} ·{" "}
                  {j.type === "compress"
                    ? `crf ${j.params.crf} · ${j.params.preset} · ${j.params.max_height ? `≤${j.params.max_height}p` : "original size"} · aac ${j.params.audio_bitrate_k}k`
                    : Object.entries(j.params as unknown as Record<string, unknown>).map(([k, v]) => `${k} ${v}`).join(" · ")}
                </span>
                <span className="tabular">{Math.round(j.progress * 100)}%</span>
              </div>
              <ProgressBar value={j.progress} status={j.status} />
            </div>
          </div>

          {j.error && (
            <ErrorNote>
              <span className="font-mono text-[12px]">{j.error}</span>
            </ErrorNote>
          )}
          {(j.status === "failed" || j.status === "cancelled" || j.tasks.some((t) => t.attempts > 1)) && <DiagnosePanel jobId={j.id} />}
          {j.type === "transcribe" && j.status === "completed" && (
            <p className="mt-4 border-l-2 border-sage bg-surface px-3 py-2 text-[13px]">
              The transcript is ready.{" "}
              <Link className="text-terracotta underline" href={`/workspace?job=${j.id}`}>
                Open it in the AI Workspace
              </Link>{" "}
              to read it, download subtitles, summarise it or ask questions about it.
            </p>
          )}

          {j.tasks.length > 0 && (
            <Section
              title="Execution"
              note={
                segmented
                  ? "Each segment is an independent task: a worker seeks to its first frame and encodes exactly its frame count. Audio is encoded once; assembly joins the segments without re-encoding."
                  : "One task: a single FFmpeg pass over the whole file."
              }
            >
              {segmented && (
                <div className="mb-6">
                  <div className="eyebrow mb-2">Segment map · coloured by worker</div>
                  <SegmentMap tasks={j.tasks} />
                </div>
              )}
              <div className="eyebrow mb-2">Worker timeline</div>
              <WorkerTimeline tasks={j.tasks} />
              <div className="mt-6">
                <TaskTable tasks={j.tasks} />
              </div>
            </Section>
          )}

          <div className="grid gap-x-12 lg:grid-cols-[1.3fr_1fr]">
            <Section
              title="Output"
            >
              {["quality", "scenes", "highlights"].includes(j.type) ? (
                <AnalysisView jobId={j.id} />
              ) : j.output_asset?.content_type === "application/vnd.apple.mpegurl" ? (
                <HlsPlayer src={opsApi.hlsUrl(j.output_asset.id)} />
              ) : j.output_asset ? (
                <>
                  <MediaPreview media={j.output_asset} />
                  <p className="mt-1 font-mono text-[11.5px] text-muted">
                    {reduction(j.input_asset?.size_bytes, j.output_asset.size_bytes)} size vs input · sha256 {j.output_asset.sha256.slice(0, 16)}…
                  </p>
                </>
              ) : (
                <Empty>{active ? "Output will appear when the job completes and passes verification." : "No output was produced."}</Empty>
              )}
              {j.status === "completed" && j.output_asset && ["compress", "convert", "watermark", "subtitles"].includes(j.type) &&
                !(j.type === "convert" && (j.params as unknown as Record<string, unknown>).format === "gif") && (
                  <QualityButton outputId={j.output_asset.id} />
                )}
              {j.predicted_s != null && j.started_at && j.finished_at && (
                <p className="mt-2 font-mono text-[11.5px] text-muted">
                  Predicted {j.predicted_s.toFixed(0)} s · actual {((Date.parse(j.finished_at) - Date.parse(j.started_at)) / 1000).toFixed(0)} s
                </p>
              )}
              <div className="mt-6">
                <Compare input={j.input_asset} output={j.output_asset} />
              </div>
            </Section>

            <Section title="Timeline" note="Job-level events, retries and recoveries.">
              <ol className="relative border-l border-sand pl-5">
                {j.events.map((e) => (
                  <li key={e.id} className="relative pb-4">
                    <span
                      className={`absolute -left-[24.5px] top-1.5 h-2 w-2 rounded-full ring-2 ring-bg ${
                        ["failed", "task_dead"].includes(e.kind)
                          ? "bg-terracotta"
                          : e.kind === "completed"
                            ? "bg-sage"
                            : ["task_retry", "task_requeued"].includes(e.kind)
                              ? "bg-ochre"
                              : "bg-espresso"
                      }`}
                      aria-hidden
                    />
                    <div className="flex gap-3 font-mono text-[11px] text-muted">
                      <span className="tabular">{time(e.ts)}</span>
                      <span className="uppercase tracking-wide">{e.kind.replace("_", " ")}</span>
                    </div>
                    <p className="text-[13px]">{e.message}</p>
                    {typeof e.data.log_tail === "string" && (
                      <pre className="mt-1 max-h-40 overflow-auto bg-espresso p-2 font-mono text-[11px] leading-snug text-sand">{e.data.log_tail}</pre>
                    )}
                  </li>
                ))}
              </ol>
            </Section>
          </div>

          <Section
            title="FFmpeg log"
            aside={
              <Button variant="secondary" onClick={() => setShowLog((s) => !s)}>
                {showLog ? "Hide" : "Show"} log
              </Button>
            }
          >
            {showLog && (
              <pre className="max-h-96 overflow-auto bg-espresso p-4 font-mono text-[11.5px] leading-relaxed text-sand">{log.data || "(empty)"}</pre>
            )}
          </Section>
        </>
      )}
    </>
  );
}
