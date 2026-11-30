"use client";

import { AlertTriangle } from "lucide-react";
import { Empty, ErrorNote } from "@/components/ui";
import type { WorkflowPlan } from "@/lib/api";
import { duration } from "@/lib/format";

/** sessionStorage key: a draft handed from the Workflows page to the builder. */
export const BUILDER_IMPORT = "rg:builder:import";

export const OP_LABEL: Record<string, string> = {
  compress: "Compress / resize",
  trim: "Trim",
  extract_audio: "Extract audio",
  thumbnail: "Thumbnail",
  transcribe: "Transcribe speech",
  subtitles: "Burn subtitles",
  convert: "Convert format",
  watermark: "Text watermark",
  hls: "HLS streaming",
  short: "Short video",
  scenes: "Detect scenes",
  highlights: "Find highlights",
  unsupported: "Not supported",
};

export function params(p: Record<string, unknown>) {
  const entries = Object.entries(p).filter(([, v]) => v !== null && v !== undefined);
  return entries.length ? entries.map(([k, v]) => `${k} ${v}`).join(" · ") : "defaults";
}

export function PlanView({ plan }: { plan: WorkflowPlan }) {
  const v = plan.validation;
  const wf = plan.workflow;
  return (
    <div>
      {wf ? (
        <>
          <div className="mb-3 flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <span className="font-display text-[20px]">{wf.name}</span>
            <span className="font-mono text-[11.5px] text-muted">
              mode {wf.mode} · {wf.steps.length} step{wf.steps.length === 1 ? "" : "s"}
            </span>
          </div>
          <ol className="space-y-2">
            {(v.order?.length ? v.order : wf.steps.map((s) => s.id)).map((sid) => {
              const s = wf.steps.find((x) => x.id === sid)!;
              const err = v.errors.filter((e) => e.step === s.id);
              const out = v.outputs?.[s.id];
              return (
                <li key={s.id} className={`border-l-2 py-1.5 pl-3 ${err.length ? "border-terracotta" : "border-sand"}`}>
                  <div className="flex flex-wrap items-baseline gap-x-3">
                    <span className="font-mono text-[12px] text-muted">{s.id}</span>
                    <span className="text-[13.5px] font-medium">{OP_LABEL[s.op] ?? s.op}</span>
                    <span className="font-mono text-[11.5px] text-muted">
                      ← {s.input === "source" ? "source file" : s.input}
                    </span>
                    {out && (
                      <span className="font-mono text-[11.5px] text-sage">
                        → {out.kind}
                        {out.height ? ` ${out.height}p` : ""}
                        {out.duration_s ? ` ${duration(out.duration_s)}` : ""}
                      </span>
                    )}
                  </div>
                  <div className="font-mono text-[11.5px] text-muted">{s.op === "unsupported" ? `requested: ${s.requested}` : params(s.params)}</div>
                  {s.note && <div className="text-[12.5px] text-ink/80">{s.note}</div>}
                  {err.map((e, i) => (
                    <div key={i} className="text-[12.5px] text-terracotta">
                      {e.message}
                    </div>
                  ))}
                </li>
              );
            })}
          </ol>
        </>
      ) : (
        <Empty>The model's draft could not be read as a workflow.</Empty>
      )}
      {v.errors.filter((e) => !e.step || !wf?.steps.some((s) => s.id === e.step)).map((e, i) => (
        <ErrorNote key={i}>{e.message}</ErrorNote>
      ))}
      {v.warnings.length > 0 && (
        <div className="mt-4 border-l-2 border-ochre bg-ochre/5 px-3 py-2">
          <div className="eyebrow mb-1 text-ochre">Checks against your request</div>
          <ul className="space-y-0.5 text-[12.5px]">
            {v.warnings.map((w, i) => (
              <li key={i} className="flex gap-1.5">
                <AlertTriangle size={12} className="mt-1 shrink-0 text-ochre" aria-hidden />
                <span>
                  {w.step ? <span className="font-mono text-muted">{w.step}: </span> : null}
                  {w.message}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {plan.estimate && (
        <p className="mt-4 font-mono text-[11.5px] text-muted">
          Estimate: {plan.estimate.total_seconds != null ? `≈ ${duration(plan.estimate.total_seconds)}` : "unknown"} · up to{" "}
          {plan.estimate.max_parallel} parallel task(s) · {plan.estimate.basis}. {plan.estimate.note}
        </p>
      )}
      {plan.latency_ms != null && (
        <p className="mt-1 font-mono text-[10.5px] text-muted">
          Drafted by {plan.model} in {(plan.latency_ms / 1000).toFixed(1)} s, then validated by the backend.
        </p>
      )}
    </div>
  );
}
