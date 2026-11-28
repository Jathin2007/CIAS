"use client";

import { AlertTriangle, ArrowDown, Play, Sparkles, Square } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { MediaPreview } from "@/components/media-preview";
import { Button, Empty, ErrorNote, PageHeader, ProgressBar, Section, StatusBadge } from "@/components/ui";
import { ai, api, workflows, type WorkflowPlan, type WorkflowRun } from "@/lib/api";
import { dateTime, duration, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const EXAMPLES = [
  "Convert this video to 720p, compress it and generate subtitles using minimum computing resources.",
  "Cut the first 10 seconds, make it 480p, and save a thumbnail at 3 seconds.",
  "Extract the audio as an MP3 and give me a 1280-wide poster image at 5 seconds.",
];

const OP_LABEL: Record<string, string> = {
  compress: "Compress / resize",
  trim: "Trim",
  extract_audio: "Extract audio",
  thumbnail: "Thumbnail",
  unsupported: "Not supported",
};

function params(p: Record<string, unknown>) {
  const entries = Object.entries(p).filter(([, v]) => v !== null && v !== undefined);
  return entries.length ? entries.map(([k, v]) => `${k} ${v}`).join(" · ") : "defaults";
}

function PlanView({ plan }: { plan: WorkflowPlan }) {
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

function RunView({ id }: { id: string }) {
  const run = usePoll(() => workflows.get(id), 1500, [id]);
  const r = run.data;
  if (!r) return <Empty>Loading…</Empty>;
  const live = r.status === "running";
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-baseline gap-3">
          <span className="font-display text-[20px]">{r.name}</span>
          <StatusBadge status={r.status === "running" ? "running" : r.status === "completed" ? "completed" : r.status === "failed" ? "failed" : "cancelled"} />
          <span className="font-mono text-[11.5px] text-muted">
            {r.steps_done}/{r.steps.length} steps · {r.origin === "ai" ? "drafted by AI, approved by you" : "manual"}
          </span>
        </div>
        {live && (
          <Button variant="danger" onClick={() => workflows.cancel(r.id).then(run.refresh)}>
            <Square size={12} aria-hidden /> Cancel run
          </Button>
        )}
      </div>
      <ProgressBar value={r.progress} status={r.status === "failed" ? "failed" : r.status === "completed" ? "completed" : undefined} />
      {r.error && <ErrorNote>{r.error}</ErrorNote>}
      <ol className="mt-4 space-y-5">
        {r.steps.map((s) => (
          <li key={s.step_id} className="border-l-2 border-sand pl-3">
            <div className="flex flex-wrap items-baseline gap-x-3">
              <span className="font-mono text-[12px] text-muted">{s.step_id}</span>
              <span className="text-[13.5px] font-medium">{OP_LABEL[s.op]}</span>
              <span className="font-mono text-[11.5px] text-muted">← {s.input === "source" ? "source file" : s.input}</span>
              <span className={`font-mono text-[11.5px] ${s.status === "completed" ? "text-sage" : s.status === "failed" ? "text-terracotta" : "text-muted"}`}>
                {s.status}
                {s.status === "running" ? ` ${Math.round(s.progress * 100)}%` : ""}
              </span>
              {s.job_id && (
                <Link href={`/jobs/${s.job_id}`} className="font-mono text-[11.5px] text-muted hover:text-terracotta">
                  job {shortId(s.job_id)}
                </Link>
              )}
            </div>
            {s.output && <MediaPreview media={s.output} className="mt-2 max-w-xl" />}
          </li>
        ))}
      </ol>
    </div>
  );
}

export default function WorkflowsPage() {
  const library = usePoll(api.listMedia, 15000);
  const runs = usePoll(workflows.list, 4000);
  const [assetId, setAssetId] = useState("");
  const [prompt, setPrompt] = useState(EXAMPLES[0]);
  const [plan, setPlan] = useState<WorkflowPlan | null>(null);
  const [busy, setBusy] = useState<"draft" | "run" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);

  useEffect(() => {
    if (!assetId && library.data?.length) setAssetId(library.data[0].id);
  }, [library.data, assetId]);

  async function draft() {
    setBusy("draft");
    setError(null);
    setPlan(null);
    try {
      setPlan(await ai.draftWorkflow(prompt, assetId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  // When the only problems are operations RenderGrid does not support, offer to drop them
  // (and anything that depended on them) and validate the rest again.
  const onlyUnsupported =
    plan?.workflow && !plan.validation.valid && plan.validation.errors.every((e) => {
      const st = plan.workflow!.steps.find((x) => x.id === e.step);
      return st?.op === "unsupported" || e.message.includes("produces no usable output");
    });

  async function dropUnsupported() {
    if (!plan?.workflow) return;
    const removed = new Set(plan.workflow.steps.filter((s) => s.op === "unsupported").map((s) => s.id));
    let changed = true;
    while (changed) {
      changed = false;
      for (const s of plan.workflow.steps)
        if (!removed.has(s.id) && removed.has(s.input)) {
          removed.add(s.id);
          changed = true;
        }
    }
    const wf = { ...plan.workflow, steps: plan.workflow.steps.filter((s) => !removed.has(s.id)) };
    if (!wf.steps.length) return setError("Nothing supported is left in this plan.");
    setBusy("draft");
    try {
      const checked = await workflows.validate(wf, assetId, prompt);
      setPlan({ ...checked, latency_ms: plan.latency_ms, model: plan.model });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function run() {
    if (!plan?.workflow) return;
    setBusy("run");
    setError(null);
    try {
      const r = await workflows.run(plan.workflow, assetId, "ai", prompt);
      setRunId(r.id);
      setPlan(null);
      runs.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHeader
        index="07 — Workflows"
        title="Describe it, check it, run it"
        lede="The local model turns a request into a workflow; the backend then validates every operation, parameter, dependency, cycle, media type and time range, and cross-checks the plan against your words. Nothing runs until you approve the plan. A visual editor for workflows arrives in Phase 5."
      />

      <div className="grid gap-x-12 lg:grid-cols-2">
        <Section title="Request">
          <label className="block text-[13px]">
            <span className="mb-1 block font-medium">Source video</span>
            <select value={assetId} onChange={(e) => setAssetId(e.target.value)} className="w-full border border-sand bg-surface px-2.5 py-1.5 font-mono text-[12.5px]">
              {library.data?.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.original_filename} · {duration(m.duration_s)} · {m.height}p
                </option>
              ))}
            </select>
          </label>
          <label className="mt-4 block text-[13px]">
            <span className="mb-1 block font-medium">What should happen?</span>
            <textarea
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              maxLength={500}
              rows={3}
              className="w-full border border-sand bg-surface px-3 py-2 text-[14px] leading-relaxed"
            />
          </label>
          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
            {EXAMPLES.map((ex) => (
              <button key={ex} onClick={() => setPrompt(ex)} className="text-left text-[12px] text-muted underline decoration-sand underline-offset-4 hover:text-ink">
                {ex.slice(0, 48)}…
              </button>
            ))}
          </div>
          <div className="mt-4 flex gap-2">
            <Button onClick={draft} disabled={!assetId || prompt.trim().length < 3 || busy !== null}>
              <Sparkles size={13} aria-hidden /> {busy === "draft" ? "Drafting with the local model…" : "Draft plan"}
            </Button>
          </div>
          {error && <ErrorNote>{error}</ErrorNote>}
        </Section>

        <Section title="Plan">
          {plan ? (
            <>
              <PlanView plan={plan} />
              <div className="mt-5 flex items-center gap-3 border-t border-line pt-4">
                <Button onClick={run} disabled={!plan.validation.valid || busy !== null}>
                  <Play size={13} aria-hidden /> {busy === "run" ? "Starting…" : "Approve and run"}
                </Button>
                {onlyUnsupported ? (
                  <Button variant="secondary" onClick={dropUnsupported} disabled={busy !== null}>
                    Remove unsupported steps and re-check
                  </Button>
                ) : (
                  <span className="text-[12px] text-muted">
                    {plan.validation.valid ? "Review the steps and warnings above first." : "Fix the request: this plan did not pass validation."}
                  </span>
                )}
              </div>
            </>
          ) : (
            <Empty>{busy === "draft" ? "The local model is drafting (typically 5–15 s)…" : "Draft a plan to review it here."}</Empty>
          )}
        </Section>
      </div>

      {runId && (
        <Section title="Running">
          <RunView id={runId} />
        </Section>
      )}

      <Section title="Recent runs">
        {runs.data && runs.data.length > 0 ? (
          <table className="w-full text-[13px]">
            <tbody>
              {runs.data.map((r) => (
                <tr key={r.id} className="cursor-pointer border-b border-line hover:bg-surface/60" onClick={() => setRunId(r.id)}>
                  <td className="py-2">{r.name}</td>
                  <td className="py-2 font-mono text-[12px] text-muted">{r.origin}</td>
                  <td className="py-2 font-mono text-[12px]">{r.status}</td>
                  <td className="py-2 text-right font-mono tabular">
                    {r.steps_done}/{r.steps}
                  </td>
                  <td className="py-2 text-right font-mono text-[12px] text-muted">{dateTime(r.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty>No workflow runs yet.</Empty>
        )}
        <p className="mt-3 flex items-center gap-1 font-mono text-[11px] text-muted">
          <ArrowDown size={11} aria-hidden /> Click a run to follow it. Each step is an ordinary job, visible in Job Manager.
        </p>
      </Section>
    </>
  );
}
