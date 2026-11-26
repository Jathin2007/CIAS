"use client";

import { ArrowLeft, Download } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Button, Empty, ErrorNote, PageHeader, ProgressBar, Section, StatusBadge } from "@/components/ui";
import { api, contentUrl, type Media } from "@/lib/api";
import { bytes, duration, elapsed, reduction, resolution, shortId, time } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

function Compare({ input, output }: { input: Media | null; output: Media | null }) {
  const rows: [string, (m: Media) => string][] = [
    ["Size", (m) => bytes(m.size_bytes)],
    ["Duration", (m) => duration(m.duration_s)],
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

export default function JobDetailPage() {
  const { id } = useParams<{ id: string }>();
  const job = usePoll(() => api.job(id), 1500, [id]);
  const [showLog, setShowLog] = useState(false);
  const log = usePoll(() => (showLog ? api.jobLog(id) : Promise.resolve("")), 3000, [id, showLog]);
  const j = job.data;
  const active = j && (j.status === "queued" || j.status === "running");

  return (
    <>
      <div className="pt-6">
        <Link href="/jobs" className="inline-flex items-center gap-1 font-mono text-[11.5px] text-muted hover:text-ink">
          <ArrowLeft size={12} aria-hidden /> All jobs
        </Link>
      </div>
      <PageHeader
        index={`Job · ${id}`}
        title={j ? `${j.type === "compress" ? "Compression" : j.type} ${shortId(j.id)}` : "Job"}
        lede={j?.input_asset ? <>Source: <span className="text-ink">{j.input_asset.original_filename}</span></> : undefined}
        actions={
          active && !j.cancel_requested ? (
            <Button variant="danger" onClick={() => api.cancelJob(id).then(job.refresh)}>
              Cancel job
            </Button>
          ) : undefined
        }
      />
      {job.error && <ErrorNote>{job.error}</ErrorNote>}

      {j && (
        <>
          <div className="grid grid-cols-2 gap-y-2 border-b border-line py-5 sm:grid-cols-4">
            <div>
              <div className="eyebrow mb-1">Status</div>
              <StatusBadge status={j.status} />
            </div>
            <div>
              <div className="eyebrow mb-1">Elapsed</div>
              <span className="font-mono tabular">{duration(elapsed(j.started_at, j.finished_at))}</span>
            </div>
            <div>
              <div className="eyebrow mb-1">Attempts</div>
              <span className="font-mono tabular">{j.attempts} / {j.max_attempts}</span>
            </div>
            <div>
              <div className="eyebrow mb-1">Worker</div>
              <span className="block truncate font-mono text-[12px]">{j.worker_id ?? "—"}</span>
            </div>
            <div className="col-span-2 pt-3 sm:col-span-4">
              <div className="mb-1.5 flex justify-between font-mono text-[11.5px] text-muted">
                <span>
                  crf {j.params.crf} · {j.params.preset} · {j.params.max_height ? `≤${j.params.max_height}p` : "original size"} · aac {j.params.audio_bitrate_k}k
                </span>
                <span className="tabular">{Math.round(j.progress * 100)}%</span>
              </div>
              <ProgressBar value={j.progress} status={j.status} />
            </div>
          </div>

          {j.error && <ErrorNote><span className="font-mono text-[12px]">{j.error}</span></ErrorNote>}

          <div className="grid gap-x-12 lg:grid-cols-[1.3fr_1fr]">
            <Section
              title="Output"
              aside={
                j.output_asset && (
                  <a href={contentUrl(j.output_asset.id, true)} className="inline-flex items-center gap-1.5 text-[13px] font-medium text-terracotta hover:underline">
                    <Download size={13} aria-hidden /> Download MP4
                  </a>
                )
              }
            >
              {j.output_asset ? (
                <>
                  <video key={j.output_asset.id} controls preload="metadata" className="aspect-video w-full bg-espresso" src={contentUrl(j.output_asset.id)} />
                  <p className="mt-2 font-mono text-[11.5px] text-muted">
                    {reduction(j.input_asset?.size_bytes, j.output_asset.size_bytes)} size vs input · sha256 {j.output_asset.sha256.slice(0, 16)}…
                  </p>
                </>
              ) : (
                <Empty>{active ? "Output will appear when the job completes and passes verification." : "No output was produced."}</Empty>
              )}
              <div className="mt-6">
                <Compare input={j.input_asset} output={j.output_asset} />
              </div>
            </Section>

            <Section title="Timeline" note="Recorded lifecycle events.">
              <ol className="relative border-l border-sand pl-5">
                {j.events.map((e) => (
                  <li key={e.id} className="relative pb-4">
                    <span
                      className={`absolute -left-[24.5px] top-1.5 h-2 w-2 rounded-full ring-2 ring-bg ${
                        e.kind === "failed" ? "bg-terracotta" : e.kind === "completed" ? "bg-sage" : "bg-espresso"
                      }`}
                      aria-hidden
                    />
                    <div className="flex gap-3 font-mono text-[11px] text-muted">
                      <span className="tabular">{time(e.ts)}</span>
                      <span className="uppercase tracking-wide">{e.kind}</span>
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
              <pre className="max-h-96 overflow-auto bg-espresso p-4 font-mono text-[11.5px] leading-relaxed text-sand">
                {log.data || "(empty)"}
              </pre>
            )}
          </Section>
        </>
      )}
    </>
  );
}
