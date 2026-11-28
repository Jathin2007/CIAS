"use client";

import { Play } from "lucide-react";
import { useState } from "react";
import { createOperation, type Media } from "@/lib/api";
import { Button, ErrorNote } from "./ui";

type Op = "trim" | "extract_audio" | "thumbnail";
const sel = "border border-sand bg-surface px-2 py-1 font-mono text-[12.5px]";
const num = `${sel} w-24`;

/** Manual (no-AI) access to the Phase 4 operations. */
export function OperationsForm({ asset, onCreated }: { asset: Media; onCreated: () => void }) {
  const dur = asset.duration_s ?? 0;
  const [op, setOp] = useState<Op>("trim");
  const [start, setStart] = useState(0);
  const [end, setEnd] = useState(Math.min(10, Math.floor(dur)) || 1);
  const [fmt, setFmt] = useState<"m4a" | "mp3">("m4a");
  const [abr, setAbr] = useState(128);
  const [at, setAt] = useState(Math.min(1, dur / 2));
  const [width, setWidth] = useState(640);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    setBusy(true);
    setError(null);
    const params =
      op === "trim" ? { start_s: start, end_s: end } : op === "extract_audio" ? { format: fmt, bitrate_k: abr } : { at_s: at, width };
    try {
      await createOperation(asset.id, op, params);
      onCreated();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="border-t border-line pt-4">
      <div className="eyebrow mb-2">Other operations</div>
      <div className="flex flex-wrap items-center gap-3 text-[13px]">
        <select className={sel} value={op} onChange={(e) => setOp(e.target.value as Op)} aria-label="Operation">
          <option value="trim">Trim</option>
          <option value="extract_audio" disabled={!asset.audio_codec}>
            Extract audio{asset.audio_codec ? "" : " (no audio)"}
          </option>
          <option value="thumbnail">Thumbnail</option>
        </select>
        {op === "trim" && (
          <>
            <label className="flex items-center gap-1.5">
              from <input type="number" className={num} min={0} max={dur} step={0.5} value={start} onChange={(e) => setStart(Number(e.target.value))} /> s
            </label>
            <label className="flex items-center gap-1.5">
              to <input type="number" className={num} min={0.5} max={dur} step={0.5} value={end} onChange={(e) => setEnd(Number(e.target.value))} /> s
            </label>
          </>
        )}
        {op === "extract_audio" && (
          <>
            <select className={sel} value={fmt} onChange={(e) => setFmt(e.target.value as "m4a" | "mp3")} aria-label="Audio format">
              <option value="m4a">M4A (AAC)</option>
              <option value="mp3">MP3</option>
            </select>
            <select className={sel} value={abr} onChange={(e) => setAbr(Number(e.target.value))} aria-label="Audio bitrate">
              {[64, 96, 128, 160, 192].map((b) => (
                <option key={b} value={b}>
                  {b} kb/s
                </option>
              ))}
            </select>
          </>
        )}
        {op === "thumbnail" && (
          <>
            <label className="flex items-center gap-1.5">
              at <input type="number" className={num} min={0} max={dur} step={0.5} value={at} onChange={(e) => setAt(Number(e.target.value))} /> s
            </label>
            <select className={sel} value={width} onChange={(e) => setWidth(Number(e.target.value))} aria-label="Width">
              {[320, 640, 1280].map((w) => (
                <option key={w} value={w}>
                  {w}px wide
                </option>
              ))}
            </select>
          </>
        )}
        <Button variant="secondary" onClick={submit} disabled={busy}>
          <Play size={12} aria-hidden /> {busy ? "Queuing…" : "Run"}
        </Button>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}
