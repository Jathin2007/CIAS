"use client";

import { Download, Trash2, Upload } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { CompressForm } from "@/components/compress-form";
import { Button, Empty, ErrorNote, PageHeader, ProgressBar, Section, Specs, StatusBadge } from "@/components/ui";
import { api, contentUrl, type Media, uploadMedia } from "@/lib/api";
import { bytes, dateTime, duration, elapsed, reduction, resolution, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const ACCEPT = ".mp4,.mov,.mkv,.webm,.avi,.m4v";

function UploadZone({ onUploaded }: { onUploaded: (m: Media) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function send(file: File) {
    setError(null);
    setName(file.name);
    setProgress(0);
    try {
      const media = await uploadMedia(file, setProgress);
      onUploaded(media);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setProgress(null);
      if (input.current) input.current.value = "";
    }
  }

  return (
    <div>
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          const f = e.dataTransfer.files[0];
          if (f && progress === null) send(f);
        }}
        className={`flex flex-col items-start gap-4 border border-dashed px-6 py-6 transition-colors sm:flex-row sm:items-center sm:justify-between ${
          drag ? "border-terracotta bg-terracotta/5" : "border-sand bg-surface"
        }`}
      >
        {progress === null ? (
          <>
            <div>
              <p className="font-display text-[19px]">Drop a video here, or choose a file</p>
              <p className="mt-1 font-mono text-[11.5px] text-muted">
                MP4 · MOV · MKV · WEBM · AVI · M4V — validated with ffprobe, SHA-256 recorded
              </p>
            </div>
            <Button onClick={() => input.current?.click()}>
              <Upload size={14} aria-hidden /> Choose file
            </Button>
          </>
        ) : (
          <div className="w-full">
            <div className="mb-2 flex justify-between gap-4 text-[13px]">
              <span className="truncate">Uploading {name}</span>
              <span className="font-mono tabular">{progress < 1 ? `${Math.round(progress * 100)}%` : "Probing…"}</span>
            </div>
            <ProgressBar value={progress} />
          </div>
        )}
        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          className="hidden"
          onChange={(e) => e.target.files?.[0] && send(e.target.files[0])}
        />
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

function AssetPanel({ asset, onDeleted }: { asset: Media; onDeleted: () => void }) {
  const jobs = usePoll(() => api.listJobs({ input_asset_id: asset.id }), 1500, [asset.id]);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const latestDone = jobs.data?.find((j) => j.status === "completed" && j.output_asset);

  async function remove() {
    const n = jobs.data?.length ?? 0;
    if (!confirm(`Delete "${asset.original_filename}"${n ? ` and its ${n} job(s) and outputs` : ""}? This cannot be undone.`)) return;
    setDeleting(true);
    setError(null);
    try {
      await api.deleteMedia(asset.id);
      onDeleted();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setDeleting(false);
    }
  }

  return (
    <div className="space-y-8">
      <div className="grid gap-8 xl:grid-cols-2">
        <div>
          <div className="eyebrow mb-2">Source</div>
          <video
            key={asset.id}
            controls
            preload="metadata"
            className="aspect-video w-full bg-espresso"
            src={contentUrl(asset.id)}
          />
          <div className="mt-4">
            <Specs
              rows={[
                ["Duration", duration(asset.duration_s)],
                ["Resolution", resolution(asset.width, asset.height)],
                ["Frame rate", asset.fps ? `${asset.fps} fps` : "—"],
                ["Codecs", `${asset.video_codec ?? "—"} / ${asset.audio_codec ?? "no audio"}`],
                ["Bitrate", asset.bit_rate ? `${(asset.bit_rate / 1000).toFixed(0)} kb/s` : "—"],
                ["Container", asset.format_name ?? "—"],
                ["Size", bytes(asset.size_bytes)],
                ["SHA-256", <span key="h" title={asset.sha256}>{asset.sha256.slice(0, 20)}…</span>],
              ]}
            />
          </div>
        </div>
        <div>
          <div className="eyebrow mb-2">Compress</div>
          <CompressForm asset={asset} onCreated={jobs.refresh} />
        </div>
      </div>

      <div>
        <div className="mb-2 flex items-baseline justify-between">
          <div className="eyebrow">Jobs for this file</div>
          <Button variant="ghost" onClick={remove} disabled={deleting} className="px-0 hover:text-terracotta">
            <Trash2 size={13} aria-hidden /> Delete file
          </Button>
        </div>
        {error && <ErrorNote>{error}</ErrorNote>}
        {jobs.data && jobs.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[560px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Job</th>
                  <th className="py-2 font-normal">Status</th>
                  <th className="w-[28%] py-2 font-normal">Progress</th>
                  <th className="py-2 text-right font-normal">Time</th>
                  <th className="py-2 text-right font-normal">Output</th>
                  <th className="py-2 text-right font-normal">Change</th>
                </tr>
              </thead>
              <tbody>
                {jobs.data.map((j) => (
                  <tr key={j.id} className="border-b border-line">
                    <td className="py-2 font-mono text-[12px]">
                      <Link href={`/jobs/${j.id}`} className="hover:text-terracotta">{shortId(j.id)}</Link>
                    </td>
                    <td className="py-2"><StatusBadge status={j.status} /></td>
                    <td className="py-2 pr-4"><ProgressBar value={j.progress} status={j.status} /></td>
                    <td className="py-2 text-right font-mono tabular">{duration(elapsed(j.started_at, j.finished_at))}</td>
                    <td className="py-2 text-right font-mono tabular">{bytes(j.output_asset?.size_bytes)}</td>
                    <td className="py-2 text-right font-mono tabular text-sage">{reduction(asset.size_bytes, j.output_asset?.size_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>No jobs yet. Configure compression above and start one.</Empty>
        )}
      </div>

      {latestDone?.output_asset && (
        <div>
          <div className="mb-2 flex items-baseline justify-between">
            <div className="eyebrow">Latest output · job {shortId(latestDone.id)}</div>
            <a href={contentUrl(latestDone.output_asset.id, true)} className="inline-flex items-center gap-1.5 text-[13px] font-medium text-terracotta hover:underline">
              <Download size={13} aria-hidden /> Download MP4
            </a>
          </div>
          <video
            key={latestDone.output_asset.id}
            controls
            preload="metadata"
            className="aspect-video w-full max-w-3xl bg-espresso"
            src={contentUrl(latestDone.output_asset.id)}
          />
          <p className="mt-2 font-mono text-[11.5px] text-muted">
            {resolution(latestDone.output_asset.width, latestDone.output_asset.height)} · {bytes(latestDone.output_asset.size_bytes)} ·{" "}
            {duration(latestDone.output_asset.duration_s)} · {reduction(asset.size_bytes, latestDone.output_asset.size_bytes)} vs source
          </p>
        </div>
      )}
    </div>
  );
}

export default function MediaStudio() {
  const library = usePoll(api.listMedia, 10000);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = library.data?.find((m) => m.id === selectedId) ?? null;

  return (
    <>
      <PageHeader
        index="02 — Media Studio"
        title="Upload, inspect, compress"
        lede="Files are streamed to the media volume, checksummed and probed with ffprobe. Compression runs on a queued worker using FFmpeg (libx264 + AAC) with bounded threads."
      />

      <Section title="Upload">
        <UploadZone
          onUploaded={(m) => {
            library.refresh();
            setSelectedId(m.id);
          }}
        />
      </Section>

      <Section title="Library" aside={<span className="eyebrow">{library.data?.length ?? 0} files</span>}>
        {library.error && <ErrorNote>{library.error}</ErrorNote>}
        {library.data && library.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">File</th>
                  <th className="py-2 font-normal">Duration</th>
                  <th className="py-2 font-normal">Resolution</th>
                  <th className="py-2 font-normal">Codec</th>
                  <th className="py-2 text-right font-normal">Size</th>
                  <th className="py-2 text-right font-normal">Uploaded</th>
                </tr>
              </thead>
              <tbody>
                {library.data.map((m) => (
                  <tr
                    key={m.id}
                    onClick={() => setSelectedId(m.id)}
                    className={`cursor-pointer border-b border-line ${m.id === selectedId ? "bg-surface" : "hover:bg-surface/60"}`}
                  >
                    <td className={`max-w-[280px] truncate border-l-2 py-2 pl-3 ${m.id === selectedId ? "border-terracotta font-medium" : "border-transparent"}`}>
                      <button type="button" className="truncate text-left" onClick={() => setSelectedId(m.id)}>
                        {m.original_filename}
                      </button>
                    </td>
                    <td className="py-2 font-mono tabular">{duration(m.duration_s)}</td>
                    <td className="py-2 font-mono tabular">{resolution(m.width, m.height)}</td>
                    <td className="py-2 font-mono">{m.video_codec}</td>
                    <td className="py-2 text-right font-mono tabular">{bytes(m.size_bytes)}</td>
                    <td className="py-2 text-right font-mono text-[12px] text-muted">{dateTime(m.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{library.loading ? "Loading…" : "No files uploaded yet."}</Empty>
        )}
      </Section>

      {selected && (
        <Section title={selected.original_filename}>
          <AssetPanel
            asset={selected}
            onDeleted={() => {
              setSelectedId(null);
              library.refresh();
            }}
          />
        </Section>
      )}
    </>
  );
}
