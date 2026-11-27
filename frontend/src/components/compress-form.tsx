"use client";

import { Play } from "lucide-react";
import { useState } from "react";
import { api, type CompressParams, type Media, type Mode, type PriorityName, type Strategy } from "@/lib/api";
import { Button, ErrorNote } from "./ui";

const PRESETS: CompressParams["preset"][] = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"];
const HEIGHTS: NonNullable<CompressParams["max_height"]>[] = [240, 360, 480, 720, 1080];
const AUDIO: CompressParams["audio_bitrate_k"][] = [64, 96, 128, 160];
const SEGMENT_SECONDS = [2, 4, 6, 10, 15, 30];
const MODES: [Mode, string, string][] = [
  ["economy", "Economy", "1 task at a time · least resources"],
  ["balanced", "Balanced", "up to 2 in parallel"],
  ["turbo", "Turbo", "up to 3 in parallel"],
];

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block border-b border-line py-3">
      <div className="mb-1.5 flex items-baseline justify-between gap-4">
        <span className="text-[13px] font-medium">{label}</span>
        {hint && <span className="font-mono text-[11px] text-muted">{hint}</span>}
      </div>
      {children}
    </label>
  );
}

const selectCls = "w-full border border-sand bg-surface px-2.5 py-1.5 font-mono text-[12.5px] text-ink";

export function CompressForm({ asset, onCreated }: { asset: Media; onCreated: () => void }) {
  const [params, setParams] = useState<CompressParams>({ crf: 28, preset: "veryfast", max_height: null, audio_bitrate_k: 96 });
  const [strategy, setStrategy] = useState<Strategy>("single");
  const [segmentSeconds, setSegmentSeconds] = useState(6);
  const [mode, setMode] = useState<Mode>("balanced");
  const [priority, setPriority] = useState<PriorityName>("normal");
  const [deadline, setDeadline] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof CompressParams>(k: K, v: CompressParams[K]) => setParams((p) => ({ ...p, [k]: v }));
  const segments = asset.duration_s ? Math.ceil(asset.duration_s / segmentSeconds) : null;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.createJob(asset.id, params, {
        strategy,
        segment_seconds: segmentSeconds,
        mode,
        priority,
        deadline_minutes: deadline,
      });
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="border-b border-line py-3">
        <div className="mb-2 text-[13px] font-medium">Execution</div>
        <div className="grid grid-cols-2 border border-sand" role="radiogroup" aria-label="Execution strategy">
          {(
            [
              ["single", "Single worker", "One FFmpeg pass over the whole file"],
              ["segmented", "Parallel segments", "Frame-exact segments across workers"],
            ] as const
          ).map(([value, label, hint]) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={strategy === value}
              onClick={() => setStrategy(value)}
              className={`px-3 py-2 text-left transition-colors ${
                strategy === value ? "bg-espresso text-surface" : "bg-surface text-ink hover:bg-bg"
              }`}
            >
              <div className="text-[13px] font-medium">{label}</div>
              <div className={`font-mono text-[10.5px] ${strategy === value ? "text-sand" : "text-muted"}`}>{hint}</div>
            </button>
          ))}
        </div>
        {strategy === "segmented" && (
          <div className="mt-3 flex items-center gap-3">
            <span className="text-[12.5px] text-muted">Segment length</span>
            <select className={`${selectCls} w-auto`} value={segmentSeconds} onChange={(e) => setSegmentSeconds(Number(e.target.value))}>
              {SEGMENT_SECONDS.map((s) => (
                <option key={s} value={s}>
                  {s} s
                </option>
              ))}
            </select>
            <span className="font-mono text-[11px] text-muted">
              {segments ? `≈ ${segments} segment${segments === 1 ? "" : "s"}` : ""}
              {asset.audio_codec ? " + audio" : ""} + assembly
            </span>
          </div>
        )}
      </div>
      {strategy === "segmented" && (
        <div className="border-b border-line py-3">
          <div className="mb-2 flex items-baseline justify-between">
            <span className="text-[13px] font-medium">Processing mode</span>
            <span className="font-mono text-[11px] text-muted">max parallel tasks for this job</span>
          </div>
          <div className="grid grid-cols-3 border border-sand" role="radiogroup" aria-label="Processing mode">
            {MODES.map(([value, label, hint]) => (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={mode === value}
                onClick={() => setMode(value)}
                className={`px-3 py-2 text-left transition-colors ${mode === value ? "bg-espresso text-surface" : "bg-surface hover:bg-bg"}`}
              >
                <div className="text-[13px] font-medium">{label}</div>
                <div className={`font-mono text-[10.5px] ${mode === value ? "text-sand" : "text-muted"}`}>{hint}</div>
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="grid grid-cols-2 gap-x-6">
        <Field label="Priority">
          <select className={selectCls} value={priority} onChange={(e) => setPriority(e.target.value as PriorityName)}>
            <option value="low">Low</option>
            <option value="normal">Normal</option>
            <option value="high">High</option>
          </select>
        </Field>
        <Field label="Deadline" hint={deadline ? "earliest-deadline-first" : undefined}>
          <select className={selectCls} value={deadline ?? ""} onChange={(e) => setDeadline(e.target.value ? Number(e.target.value) : null)}>
            <option value="">None</option>
            {[1, 2, 5, 10, 30, 60].map((m) => (
              <option key={m} value={m}>
                within {m} min
              </option>
            ))}
          </select>
        </Field>
      </div>
      <Field label="Quality (CRF)" hint={`${params.crf} · ${params.crf <= 23 ? "high quality" : params.crf <= 29 ? "balanced" : "small file"}`}>
        <input
          type="range"
          min={18}
          max={36}
          value={params.crf}
          onChange={(e) => set("crf", Number(e.target.value))}
          className="w-full"
          aria-label="Constant rate factor"
        />
        <div className="flex justify-between font-mono text-[10.5px] text-muted">
          <span>18 · larger</span>
          <span>36 · smaller</span>
        </div>
      </Field>
      <div className="grid grid-cols-1 gap-x-6 sm:grid-cols-3">
        <Field label="Encoder preset" hint="speed vs size">
          <select className={selectCls} value={params.preset} onChange={(e) => set("preset", e.target.value as CompressParams["preset"])}>
            {PRESETS.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </Field>
        <Field label="Max height">
          <select
            className={selectCls}
            value={params.max_height ?? ""}
            onChange={(e) => set("max_height", e.target.value ? (Number(e.target.value) as CompressParams["max_height"]) : null)}
          >
            <option value="">Keep {asset.height ? `${asset.height}p` : "original"}</option>
            {HEIGHTS.filter((h) => !asset.height || h < asset.height).map((h) => (
              <option key={h} value={h}>
                {h}p
              </option>
            ))}
          </select>
        </Field>
        <Field label="Audio">
          <select className={selectCls} value={params.audio_bitrate_k} onChange={(e) => set("audio_bitrate_k", Number(e.target.value) as CompressParams["audio_bitrate_k"])}>
            {AUDIO.map((a) => (
              <option key={a} value={a}>
                AAC {a} kb/s
              </option>
            ))}
          </select>
        </Field>
      </div>
      <div className="mt-4 flex items-center justify-between gap-4">
        <p className="font-mono text-[11px] text-muted">H.264 / AAC · MP4 · faststart</p>
        <Button type="submit" disabled={busy}>
          <Play size={13} aria-hidden /> {busy ? "Queuing…" : "Start compression"}
        </Button>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </form>
  );
}
