"use client";

import Link from "next/link";
import { useState } from "react";
import { useCan } from "@/components/auth";
import { api, opsApi, type BatchRow, type JobType } from "@/lib/api";
import { duration, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";
import { defaultParams, OP_TITLES, OpParams, type OpKind } from "./op-params";
import { Button, Empty, ErrorNote, ProgressBar, Section } from "./ui";

const sel = "border border-sand bg-surface px-2 py-1 font-mono text-[12.5px]";
const BATCH_OPS: (OpKind | "compress")[] = ["compress", "convert", "watermark", "thumbnail", "extract_audio", "hls", "scenes", "highlights", "short"];

/** One operation applied to many files; each file becomes an ordinary job. */
export function BatchPanel() {
  const canRun = useCan("operator");
  const media = usePoll(api.listMedia, 30000);
  const batches = usePoll(opsApi.batches, 4000);
  const [op, setOp] = useState<OpKind | "compress">("convert");
  const [params, setParams] = useState<Record<string, unknown>>(defaultParams("convert", 10));
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [name, setName] = useState("Batch");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const detail = usePoll(() => (open ? opsApi.batch(open) : Promise.resolve(null)), 3000, [open]);

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const b = await opsApi.createBatch({ name, type: op as JobType, params, asset_ids: [...picked] });
      setOpen(b.id);
      setPicked(new Set());
      batches.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="Batch processing" note="Apply one operation to up to 20 files. Files that cannot take the operation are listed with the reason; the rest run as ordinary jobs.">
      {canRun && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-3 text-[13px]">
            <input className={`${sel} w-40 font-sans`} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} aria-label="Batch name" />
            <select
              className={sel}
              value={op}
              onChange={(e) => {
                const o = e.target.value as OpKind | "compress";
                setOp(o);
                setParams(o === "compress" ? { crf: 28, preset: "veryfast", max_height: 720, audio_bitrate_k: 96 } : defaultParams(o, 10));
              }}
            >
              {BATCH_OPS.map((o) => (
                <option key={o} value={o}>
                  {o === "compress" ? "Compress / resize" : OP_TITLES[o]}
                </option>
              ))}
            </select>
            {op === "compress" ? (
              <span className="font-mono text-[12px] text-muted">crf 28 · veryfast · ≤720p</span>
            ) : (
              <OpParams op={op} params={params} onChange={setParams} duration={10} />
            )}
          </div>
          <div className="max-h-48 overflow-y-auto border border-line">
            {(media.data ?? []).map((m) => (
              <label key={m.id} className="flex items-center gap-2 border-b border-line px-2 py-1 text-[12.5px] last:border-0">
                <input
                  type="checkbox"
                  className="accent-terracotta"
                  checked={picked.has(m.id)}
                  disabled={!picked.has(m.id) && picked.size >= 20}
                  onChange={(e) => {
                    const n = new Set(picked);
                    if (e.target.checked) n.add(m.id);
                    else n.delete(m.id);
                    setPicked(n);
                  }}
                />
                <span className="flex-1 truncate">{m.original_filename}</span>
                <span className="font-mono text-[11.5px] text-muted">
                  {duration(m.duration_s)} · {m.height}p{m.audio_codec ? "" : " · no audio"}
                </span>
              </label>
            ))}
          </div>
          <Button onClick={start} disabled={busy || picked.size === 0}>
            {busy ? "Starting…" : `Run on ${picked.size} file${picked.size === 1 ? "" : "s"}`}
          </Button>
          {error && <ErrorNote>{error}</ErrorNote>}
        </div>
      )}
      <ul className="mt-5 divide-y divide-line border-y border-line">
        {batches.data?.length === 0 && <Empty>No batches yet.</Empty>}
        {batches.data?.map((b: BatchRow) => (
          <li key={b.id}>
            <button className={`w-full px-2 py-2 text-left text-[13px] hover:bg-surface ${open === b.id ? "bg-surface" : ""}`} onClick={() => setOpen(open === b.id ? null : b.id)}>
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <span>
                  <span className="font-medium">{b.name}</span> <span className="font-mono text-[12px] text-muted">{b.type} · {shortId(b.id)}</span>
                </span>
                <span className="font-mono text-[12px]">
                  {b.jobs_done}/{b.jobs_total} · {b.status}
                  {b.rejected.length ? ` · ${b.rejected.length} refused` : ""}
                </span>
              </div>
              <div className="mt-1">
                <ProgressBar value={b.jobs_total ? b.jobs_done / b.jobs_total : 0} />
              </div>
            </button>
            {open === b.id && detail.data && (
              <div className="px-2 pb-3 text-[12.5px]">
                {detail.data.jobs?.map((j) => (
                  <div key={j.id} className="flex flex-wrap gap-x-3 border-b border-line py-1 font-mono">
                    <Link className="hover:text-terracotta" href={`/jobs/${j.id}`}>
                      {shortId(j.id)}
                    </Link>
                    <span className="truncate font-sans">{j.input}</span>
                    <span className={j.status === "completed" ? "text-sage" : j.status === "failed" ? "text-terracotta" : "text-muted"}>{j.status}</span>
                    {j.error && <span className="text-terracotta">{j.error.slice(0, 80)}</span>}
                  </div>
                ))}
                {detail.data.rejected.map((r) => (
                  <div key={r.asset_id} className="py-1 text-terracotta">
                    refused {r.file ?? shortId(r.asset_id)}: {r.reason}
                  </div>
                ))}
                {detail.data.status === "running" && canRun && (
                  <button className="mt-2 text-[12px] text-terracotta hover:underline" onClick={() => opsApi.cancelBatch(b.id).then(detail.refresh)}>
                    cancel remaining jobs
                  </button>
                )}
              </div>
            )}
          </li>
        ))}
      </ul>
    </Section>
  );
}
