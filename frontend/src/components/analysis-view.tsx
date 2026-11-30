"use client";

import { opsApi, type AnalysisRow } from "@/lib/api";
import { duration } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";
import { Empty } from "./ui";

const mmss = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${(s % 60).toFixed(1).padStart(4, "0")}`;

function Quality({ r }: { r: Record<string, any> }) { // eslint-disable-line @typescript-eslint/no-explicit-any
  const tone = r.rating === "excellent" || r.rating === "good" ? "text-sage" : r.rating === "fair" ? "text-ochre" : "text-terracotta";
  return (
    <div className="space-y-2 text-[13px]">
      <p>
        <span className={`font-display text-[28px] ${tone}`}>{r.rating}</span>
        <span className="ml-2 font-mono text-[12px] text-muted">{r.rating_basis}</span>
      </p>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 font-mono text-[12.5px] sm:grid-cols-4">
        <div><dt className="text-muted">SSIM</dt><dd>{r.ssim?.toFixed(4)}</dd></div>
        <div><dt className="text-muted">SSIM (dB)</dt><dd>{r.ssim_db ?? "—"}</dd></div>
        <div><dt className="text-muted">PSNR</dt><dd>{r.psnr != null ? `${r.psnr.toFixed(2)} dB` : "identical"}</dd></div>
        <div><dt className="text-muted">Size vs source</dt><dd>{r.size_ratio != null ? `${(r.size_ratio * 100).toFixed(1)}%` : "—"}</dd></div>
        <div><dt className="text-muted">Loudness out</dt><dd>{r.loudness?.output?.integrated_lufs ?? "—"} LUFS</dd></div>
        <div><dt className="text-muted">Loudness source</dt><dd>{r.loudness?.source?.integrated_lufs ?? "—"} LUFS</dd></div>
        <div><dt className="text-muted">True peak out</dt><dd>{r.loudness?.output?.true_peak_dbfs ?? "—"} dBFS</dd></div>
      </dl>
      <p className="font-mono text-[11px] text-muted">{r.vmaf_note}</p>
    </div>
  );
}

function Scenes({ r }: { r: Record<string, any> }) { // eslint-disable-line @typescript-eslint/no-explicit-any
  const scenes = (r.scenes ?? []) as { index: number; start: number; end: number; duration: number; cut_score: number | null }[];
  return (
    <div>
      <p className="mb-2 text-[13px]">
        {r.cuts?.length ?? 0} cut(s) → {scenes.length} scene(s) at {r.threshold}% sensitivity
      </p>
      <div className="flex h-6 w-full overflow-hidden border border-line" aria-label="Scene timeline">
        {scenes.map((s) => (
          <div key={s.index} title={`Scene ${s.index + 1}: ${mmss(s.start)}–${mmss(s.end)}`} style={{ width: `${(s.duration / (r.duration_s || 1)) * 100}%` }}
            className={s.index % 2 ? "bg-sand" : "bg-sage/60"} />
        ))}
      </div>
      <table className="mt-3 w-full text-[12.5px]">
        <tbody>
          {scenes.slice(0, 40).map((s) => (
            <tr key={s.index} className="border-b border-line font-mono">
              <td className="py-1 text-muted">{s.index + 1}</td>
              <td className="py-1">{mmss(s.start)} – {mmss(s.end)}</td>
              <td className="py-1 text-right">{duration(s.duration)}</td>
              <td className="py-1 text-right text-muted">{s.cut_score != null ? `cut ${s.cut_score}` : "start"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Highlights({ r }: { r: Record<string, any> }) { // eslint-disable-line @typescript-eslint/no-explicit-any
  const h = (r.highlights ?? []) as { start: number; end: number; score: number; reasons: string[]; audio_db: number; cut_score: number; words_per_s: number }[];
  return (
    <div className="text-[13px]">
      <p className="mb-2 font-mono text-[11.5px] text-muted">
        {r.method} · signals: {r.signals?.scene_cuts} cuts, {r.signals?.audio_seconds} s of audio, {r.signals?.transcript_segments} transcript segments
      </p>
      <ol className="space-y-1.5">
        {h.map((x, i) => (
          <li key={i} className="border-l-2 border-terracotta pl-3">
            <span className="font-mono">{mmss(x.start)} – {mmss(x.end)}</span>
            <span className="ml-2 font-mono text-[12px] text-muted">
              score {x.score} · {x.audio_db} dB · cuts {x.cut_score} · {x.words_per_s} words/s
            </span>
            {x.reasons.length > 0 && <span className="ml-2 text-[12px] text-sage">stands out on {x.reasons.join(", ")}</span>}
          </li>
        ))}
      </ol>
    </div>
  );
}

/** The measured report produced by a quality, scenes or highlights job. */
export function AnalysisView({ jobId }: { jobId: string }) {
  const q = usePoll(() => opsApi.analyses({ job_id: jobId }), 5000, [jobId]);
  const a: AnalysisRow | undefined = q.data?.[0];
  if (!a) return <Empty>{q.loading ? "Loading…" : "The report appears when the job completes."}</Empty>;
  return a.kind === "quality" ? <Quality r={a.result} /> : a.kind === "scenes" ? <Scenes r={a.result} /> : <Highlights r={a.result} />;
}
