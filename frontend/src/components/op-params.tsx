"use client";

import { useEffect, useState } from "react";
import { opsApi, type JobType, type Media, type Prediction } from "@/lib/api";

export type OpKind = Exclude<JobType, "compress" | "quality" | "transcribe" | "subtitles">;
export const OP_TITLES: Record<OpKind, string> = {
  trim: "Trim",
  extract_audio: "Extract audio",
  thumbnail: "Thumbnail",
  convert: "Convert format",
  watermark: "Text watermark",
  hls: "HLS streaming",
  scenes: "Detect scenes",
  highlights: "Find highlights",
  short: "Short video from highlights",
};

export function defaultParams(op: OpKind, dur: number): Record<string, unknown> {
  switch (op) {
    case "trim":
      return { start_s: 0, end_s: Math.min(10, Math.floor(dur)) || 1 };
    case "extract_audio":
      return { format: "m4a", bitrate_k: 128 };
    case "thumbnail":
      return { at_s: Math.min(1, dur / 2), width: 640 };
    case "convert":
      return { format: "webm", quality: "balanced", max_height: null };
    case "watermark":
      return { text: "RenderGrid", position: "bottom_right", font_size: 24, opacity: 0.7 };
    case "hls":
      return { renditions: [360, 720], segment_seconds: 4 };
    case "scenes":
      return { threshold: 12 };
    case "highlights":
      return { count: 4, clip_seconds: 5 };
    case "short":
      return { max_seconds: 30, clip_seconds: 5, vertical: true, subtitles: true };
  }
}

const sel = "border border-sand bg-surface px-2 py-1 font-mono text-[12.5px]";
const num = `${sel} w-20`;

/** Controls for one operation's parameters — limited to the backend's allowlists. */
export function OpParams({ op, params, onChange, duration }: { op: OpKind; params: Record<string, unknown>; onChange: (p: Record<string, unknown>) => void; duration: number }) {
  const set = (k: string, v: unknown) => onChange({ ...params, [k]: v });
  const n = (k: string, min: number, max: number, step = 1) => (
    <input type="number" className={num} min={min} max={max} step={step} value={Number(params[k] ?? 0)} onChange={(e) => set(k, Number(e.target.value))} />
  );
  const pick = (k: string, opts: (string | number)[], labels?: Record<string, string>) => (
    <select className={sel} value={String(params[k] ?? "")} onChange={(e) => set(k, typeof opts[0] === "number" ? Number(e.target.value) : e.target.value)}>
      {opts.map((o) => (
        <option key={String(o)} value={String(o)}>
          {labels?.[String(o)] ?? String(o)}
        </option>
      ))}
    </select>
  );
  const L = ({ t, children }: { t: string; children: React.ReactNode }) => (
    <label className="flex items-center gap-1.5">
      <span className="text-muted">{t}</span>
      {children}
    </label>
  );
  switch (op) {
    case "trim":
      return (
        <>
          <L t="from">{n("start_s", 0, duration, 0.5)} s</L>
          <L t="to">{n("end_s", 0.5, duration, 0.5)} s</L>
        </>
      );
    case "extract_audio":
      return (
        <>
          <L t="format">{pick("format", ["m4a", "mp3"])}</L>
          <L t="kbit/s">{pick("bitrate_k", [64, 96, 128, 160, 192])}</L>
        </>
      );
    case "thumbnail":
      return (
        <>
          <L t="at">{n("at_s", 0, duration, 0.5)} s</L>
          <L t="width">{pick("width", [320, 640, 1280])}</L>
        </>
      );
    case "convert":
      return (
        <>
          <L t="to">{pick("format", ["webm", "mkv", "mov", "mp4_hevc", "gif"], { webm: "WebM (VP9/Opus)", mkv: "MKV (H.264)", mov: "MOV (H.264)", mp4_hevc: "MP4 (HEVC)", gif: "GIF (first 15 s)" })}</L>
          <L t="quality">{pick("quality", ["high", "balanced", "small"])}</L>
          <L t="max height">
            <select className={sel} value={String(params.max_height ?? "")} onChange={(e) => set("max_height", e.target.value ? Number(e.target.value) : null)}>
              <option value="">source</option>
              {[240, 360, 480, 720, 1080].map((h) => (
                <option key={h}>{h}</option>
              ))}
            </select>
          </L>
        </>
      );
    case "watermark":
      return (
        <>
          <L t="text">
            <input className={`${sel} w-44 font-sans`} maxLength={60} value={String(params.text ?? "")} onChange={(e) => set("text", e.target.value)} />
          </L>
          <L t="where">{pick("position", ["top_left", "top_right", "bottom_left", "bottom_right", "center"])}</L>
          <L t="size">{pick("font_size", [18, 24, 32, 40, 48])}</L>
          <L t="opacity">{n("opacity", 0.2, 1, 0.1)}</L>
        </>
      );
    case "hls":
      return (
        <>
          <span className="text-muted">renditions</span>
          {[240, 360, 480, 720, 1080].map((h) => {
            const on = ((params.renditions as number[]) ?? []).includes(h);
            return (
              <label key={h} className="flex items-center gap-1 font-mono text-[12px]">
                <input
                  type="checkbox"
                  className="accent-terracotta"
                  checked={on}
                  onChange={(e) => {
                    const cur = new Set((params.renditions as number[]) ?? []);
                    if (e.target.checked) cur.add(h);
                    else cur.delete(h);
                    set("renditions", [...cur].sort((a, b) => a - b).slice(0, 3));
                  }}
                />
                {h}p
              </label>
            );
          })}
          <L t="segment">{n("segment_seconds", 2, 10)} s</L>
        </>
      );
    case "scenes":
      return <L t="sensitivity (lower finds more cuts)">{n("threshold", 4, 50, 1)} %</L>;
    case "highlights":
      return (
        <>
          <L t="count">{n("count", 1, 8)}</L>
          <L t="each">{n("clip_seconds", 2, 15)} s</L>
        </>
      );
    case "short":
      return (
        <>
          <L t="up to">{n("max_seconds", 6, 60)} s</L>
          <L t="clips of">{n("clip_seconds", 2, 10)} s</L>
          <label className="flex items-center gap-1">
            <input type="checkbox" className="accent-terracotta" checked={Boolean(params.vertical)} onChange={(e) => set("vertical", e.target.checked)} /> vertical 9:16
          </label>
          <label className="flex items-center gap-1">
            <input type="checkbox" className="accent-terracotta" checked={Boolean(params.subtitles)} onChange={(e) => set("subtitles", e.target.checked)} /> subtitles (if transcribed)
          </label>
        </>
      );
  }
}

/** Live processing-time prediction for the chosen operation (from this machine's own history). */
export function PredictionNote({ op, assetId, params }: { op: JobType; assetId: string; params: Record<string, unknown> }) {
  const [p, setP] = useState<Prediction | null>(null);
  const key = JSON.stringify([op, assetId, params]);
  useEffect(() => {
    const t = setTimeout(() => {
      opsApi.predict({ type: op, input_asset_id: assetId, params }).then(setP).catch(() => setP(null));
    }, 400);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  if (!p) return null;
  return (
    <p className="font-mono text-[11px] text-muted">
      {p.seconds != null
        ? `Predicted ≈ ${p.seconds.toFixed(0)} s (${p.low?.toFixed(0)}–${p.high?.toFixed(0)} s) from ${p.samples} ${p.basis} job(s) on this machine${p.loo_mae_s != null ? `; typical error ±${p.loo_mae_s.toFixed(0)} s` : ""}`
        : `No prediction yet: ${p.basis}`}
    </p>
  );
}
