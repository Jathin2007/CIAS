"use client";

import type { Task } from "@/lib/api";
import { bytes, duration, elapsed } from "@/lib/format";
import { StatusBadge } from "./ui";

// Stable, palette-only colours for workers (no hue invented outside the design tokens).
const WORKER_COLORS = ["bg-espresso", "bg-terracotta", "bg-sage", "bg-ochre", "bg-muted"];

export function workerColors(tasks: Task[]): Map<string, string> {
  const ids = [...new Set(tasks.map((t) => t.worker_id).filter(Boolean) as string[])].sort();
  return new Map(ids.map((id, i) => [id, WORKER_COLORS[i % WORKER_COLORS.length]]));
}

export const shortWorker = (id: string) => id.split("-").slice(-2).join("-").slice(-13);

export function taskLabel(t: Task): string {
  return { video_segment: `Segment ${t.seq}`, audio: "Audio", assemble: "Assembly", transcode: "Transcode" }[t.kind];
}

const CELL: Record<Task["status"], string> = {
  pending: "bg-transparent border border-dashed border-sand",
  queued: "bg-sand/50",
  running: "bg-sand/50",
  completed: "",
  dead: "bg-terracotta",
  cancelled: "bg-muted/20",
};

/** One cell per segment, in order. Completed cells take the colour of the worker that encoded them. */
export function SegmentMap({ tasks }: { tasks: Task[] }) {
  const segs = tasks.filter((t) => t.kind === "video_segment").sort((a, b) => a.seq - b.seq);
  const colors = workerColors(tasks);
  if (!segs.length) return null;
  return (
    <div>
      <div className="flex h-9 w-full gap-[2px]" role="list" aria-label="Segment status">
        {segs.map((t) => {
          const color = t.status === "completed" && t.worker_id ? colors.get(t.worker_id) : CELL[t.status];
          return (
            <div
              key={t.id}
              role="listitem"
              title={`${taskLabel(t)} · ${t.status} · frames ${t.params.start_frame}–${(t.params.start_frame ?? 0) + (t.params.frame_count ?? 0) - 1}${t.worker_id ? ` · ${t.worker_id}` : ""}${t.attempts > 1 ? ` · attempt ${t.attempts}` : ""}`}
              className={`relative min-w-[3px] flex-1 overflow-hidden ${color}`}
              style={{ flexGrow: t.params.frame_count ?? 1 }}
            >
              {t.status === "running" && (
                <div className="absolute inset-y-0 left-0 bg-ochre/80 transition-[width] duration-500" style={{ width: `${t.progress * 100}%` }} />
              )}
              {t.attempts > 1 && t.status === "completed" && (
                <span className="absolute right-0.5 top-0 font-mono text-[9px] text-surface" aria-hidden>
                  ↻
                </span>
              )}
            </div>
          );
        })}
      </div>
      <div className="mt-1.5 flex justify-between font-mono text-[10.5px] text-muted">
        <span>frame 0</span>
        <span>
          {segs.filter((t) => t.status === "completed").length}/{segs.length} segments
        </span>
        <span>frame {(segs.at(-1)?.params.start_frame ?? 0) + (segs.at(-1)?.params.frame_count ?? 0)}</span>
      </div>
    </div>
  );
}

/** Gantt view: one row per worker, one bar per task (final attempt), on a shared wall-clock axis. */
export function WorkerTimeline({ tasks }: { tasks: Task[] }) {
  const ran = tasks.filter((t) => t.worker_id && t.started_at);
  if (!ran.length) return <p className="text-[13px] text-muted">No task has started yet.</p>;
  const colors = workerColors(tasks);
  const start = Math.min(...ran.map((t) => new Date(t.started_at!).getTime()));
  const end = Math.max(...ran.map((t) => (t.finished_at ? new Date(t.finished_at).getTime() : Date.now())));
  const span = Math.max(1, end - start);
  const workers = [...new Set(ran.map((t) => t.worker_id!))].sort();

  const busy = ran.reduce((s, t) => s + (elapsed(t.started_at, t.finished_at) ?? 0), 0);
  const wall = span / 1000;

  return (
    <div>
      <div className="space-y-1.5">
        {workers.map((w) => (
          <div key={w} className="grid grid-cols-[110px_1fr] items-center gap-3">
            <span className="flex items-center gap-1.5 truncate font-mono text-[11px]" title={w}>
              <span className={`h-2 w-2 shrink-0 ${colors.get(w)}`} aria-hidden />
              {shortWorker(w)}
            </span>
            <div className="relative h-6 bg-sand/25">
              {ran
                .filter((t) => t.worker_id === w)
                .map((t) => {
                  const s = new Date(t.started_at!).getTime();
                  const e = t.finished_at ? new Date(t.finished_at).getTime() : Date.now();
                  return (
                    <div
                      key={t.id}
                      title={`${taskLabel(t)} · ${duration((e - s) / 1000)}${t.status !== "completed" ? ` · ${t.status}` : ""}`}
                      className={`absolute inset-y-0 border-r border-surface ${t.status === "completed" ? colors.get(w) : t.status === "running" ? "bg-ochre/70" : "bg-terracotta/60"}`}
                      style={{ left: `${((s - start) / span) * 100}%`, width: `${Math.max(0.4, ((e - s) / span) * 100)}%` }}
                    >
                      <span className="block truncate px-1 font-mono text-[9.5px] leading-6 text-surface">
                        {t.kind === "video_segment" ? t.seq : t.kind === "audio" ? "A" : t.kind === "assemble" ? "∑" : "T"}
                      </span>
                    </div>
                  );
                })}
            </div>
          </div>
        ))}
      </div>
      <div className="mt-1.5 grid grid-cols-[110px_1fr] gap-3 font-mono text-[10.5px] text-muted">
        <span />
        <div className="flex justify-between">
          <span>0s</span>
          <span>{duration(wall / 2)}</span>
          <span>{duration(wall)}</span>
        </div>
      </div>
      <p className="mt-3 font-mono text-[11.5px] text-muted">
        Σ task time {duration(busy)} over {duration(wall)} wall clock →{" "}
        <span className="text-ink">{(busy / wall).toFixed(2)}× effective concurrency</span> on {workers.length} worker
        {workers.length === 1 ? "" : "s"}. Bars show each task&apos;s final attempt.
        {ran.some((t) => t.attempts > 1) &&
          " Wall clock includes the wait for a dead worker's lease to expire before its task was retried."}
      </p>
    </div>
  );
}

export function TaskTable({ tasks }: { tasks: Task[] }) {
  const order: Record<Task["kind"], number> = { transcode: 0, video_segment: 1, audio: 2, assemble: 3 };
  const rows = [...tasks].sort((a, b) => order[a.kind] - order[b.kind] || a.seq - b.seq);
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] text-[12.5px]">
        <thead>
          <tr className="eyebrow border-b border-line text-left">
            <th className="py-2 font-normal">Task</th>
            <th className="py-2 font-normal">Status</th>
            <th className="py-2 font-normal">Frames</th>
            <th className="py-2 font-normal">Worker</th>
            <th className="py-2 text-right font-normal">Try</th>
            <th className="py-2 text-right font-normal">Time</th>
            <th className="py-2 text-right font-normal">Output</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => (
            <tr key={t.id} className="border-b border-line align-top">
              <td className="py-1.5">{taskLabel(t)}</td>
              <td className="py-1.5">
                <StatusBadge status={t.status} />
                {t.status === "running" && <span className="ml-2 font-mono text-[11px] text-muted">{Math.round(t.progress * 100)}%</span>}
                {t.error && t.status !== "completed" && (
                  <div className="mt-0.5 max-w-[320px] truncate font-mono text-[10.5px] text-terracotta" title={t.error}>
                    {t.error}
                  </div>
                )}
              </td>
              <td className="py-1.5 font-mono tabular text-muted">
                {t.kind === "video_segment"
                  ? `${t.params.start_frame}+${t.params.frame_count}`
                  : t.output_frames ?? "—"}
              </td>
              <td className="max-w-[140px] truncate py-1.5 font-mono text-[11px]" title={t.worker_id ?? ""}>
                {t.worker_id ? shortWorker(t.worker_id) : "—"}
              </td>
              <td className={`py-1.5 text-right font-mono tabular ${t.attempts > 1 ? "text-terracotta" : "text-muted"}`}>
                {t.attempts}/{t.max_attempts}
              </td>
              <td className="py-1.5 text-right font-mono tabular">{t.started_at ? duration(elapsed(t.started_at, t.finished_at)) : "—"}</td>
              <td className="py-1.5 text-right font-mono tabular">{bytes(t.output_bytes)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
