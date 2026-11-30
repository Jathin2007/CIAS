"use client";

import Link from "next/link";
import { useState } from "react";
import { useCan } from "@/components/auth";
import { Button, Empty, ErrorNote, PageHeader, Section } from "@/components/ui";
import { api, labApi, type ChaosExperimentRow, type ChaosKind } from "@/lib/api";
import { dateTime, duration, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const KINDS: { kind: ChaosKind; title: string; what: string; expect: string }[] = [
  {
    kind: "worker_kill",
    title: "Crash a worker",
    what: "SIGKILL the container of a worker in the middle of a task.",
    expect: "The controller sees the exit on its next tick (≤ 5 s), releases the task at once, starts a replacement, and another worker redoes only that task.",
  },
  {
    kind: "worker_pause",
    title: "Hang a worker",
    what: "Freeze the container: the process stays alive but stops sending heartbeats and renewing its lease.",
    expect: "Recovery comes from whichever fires first: the reaper (30 s lease) or the controller (heartbeat missing ≥ 20 s → kill and replace).",
  },
];
const sel = "border border-sand bg-surface px-2 py-1.5 font-mono text-[12.5px]";
const TONE: Record<ChaosExperimentRow["status"], string> = {
  requested: "text-ochre",
  injected: "text-ochre",
  completed: "text-sage",
  failed: "text-terracotta",
  cancelled: "text-muted",
};

function NewExperiment({ onStarted }: { onStarted: () => void }) {
  const media = usePoll(api.listMedia, 30000);
  const [kind, setKind] = useState<ChaosKind>("worker_kill");
  const [asset, setAsset] = useState("");
  const [ack, setAck] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const usable = (media.data ?? []).filter((m) => m.duration_s && m.duration_s >= 12 && m.duration_s <= 120);

  const start = async () => {
    const k = KINDS.find((x) => x.kind === kind)!;
    if (!window.confirm(`${k.title}: ${k.what}\n\nOnly RenderGrid's own managed worker containers can be targeted. Continue?`)) return;
    setBusy(true);
    setError(null);
    try {
      await labApi.startChaos({ kind, confirm: true, input_asset_id: asset });
      setAck(false);
      onStarted();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="New experiment" note="Admins only. One experiment at a time. A segmented test job (slow preset, 4 s segments) is started so there is work to interrupt.">
      <div className="grid gap-3 sm:grid-cols-2">
        {KINDS.map((k) => (
          <label key={k.kind} className={`block cursor-pointer border p-3 ${kind === k.kind ? "border-espresso bg-surface" : "border-line"}`}>
            <div className="flex items-center gap-2">
              <input type="radio" className="accent-terracotta" checked={kind === k.kind} onChange={() => setKind(k.kind)} />
              <span className="font-medium">{k.title}</span>
              <span className="font-mono text-[11px] text-muted">{k.kind}</span>
            </div>
            <p className="mt-1.5 text-[13px]">{k.what}</p>
            <p className="mt-1 text-[12.5px] text-muted">Expected: {k.expect}</p>
          </label>
        ))}
      </div>
      <div className="mt-4 flex flex-wrap items-end gap-3">
        <label>
          <span className="eyebrow block">Test input (12–120 s)</span>
          <select className={`${sel} min-w-[280px]`} value={asset} onChange={(e) => setAsset(e.target.value)}>
            <option value="">choose a file…</option>
            {usable.map((m) => (
              <option key={m.id} value={m.id}>
                {m.original_filename} · {duration(m.duration_s)} · {m.height}p
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 pb-1.5 text-[13px]">
          <input type="checkbox" className="accent-terracotta" checked={ack} onChange={(e) => setAck(e.target.checked)} />
          I understand this deliberately breaks one RenderGrid worker
        </label>
        <Button onClick={start} disabled={busy || !asset || !ack}>
          {busy ? "Starting…" : "Run experiment"}
        </Button>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Section>
  );
}

function Timeline({ e }: { e: ChaosExperimentRow }) {
  const r = e.result;
  const marks: [string, number | undefined | null, string?][] = [
    ["Failure injected", e.injected_at ? 0 : undefined, e.target_container ? `${e.target_container} · ${r.target_kind ?? "task"} ${e.target_task ? shortId(e.target_task) : ""}` : undefined],
    ["Detected by controller", r.detected_s, r.detected_by],
    ["Task released", r.tasks_released_s, "without waiting for the lease"],
    ["Replacement worker started", r.replacement_started_s],
    ["Task restarted elsewhere", r.task_restarted_s, r.task_restarted_on ? `on ${r.task_restarted_on} · attempt ${r.task_attempts}` : undefined],
    ["Job finished", r.job_finished_s, r.job_status],
  ];
  // In measured order: for a hang, the reaper (lease expiry) can beat the controller's detection.
  marks.sort((a, b) => (a[1] ?? Infinity) - (b[1] ?? Infinity));
  return (
    <ol className="mt-3 space-y-1.5 border-l border-sand pl-4">
      {marks.map(([label, t, detail]) => (
        <li key={label} className="relative text-[13px]">
          <span className={`absolute -left-[21px] top-1.5 h-2 w-2 ${t != null ? "bg-terracotta" : "border border-sand bg-bg"}`} aria-hidden />
          <span className="inline-block w-20 font-mono text-[12px] tabular">{t != null ? `+${t.toFixed(1)} s` : "—"}</span>
          <span className={t != null ? "" : "text-muted"}>{label}</span>
          {detail && <span className="font-mono text-[11.5px] text-muted"> · {detail}</span>}
        </li>
      ))}
    </ol>
  );
}

export default function ChaosPage() {
  const isAdmin = useCan("admin");
  const list = usePoll(labApi.chaos, 3000);

  return (
    <>
      <PageHeader
        index="13 — Chaos Lab"
        title="Break it on purpose, then measure"
        lede="Inject one failure into one of RenderGrid's own worker containers and watch recovery happen. The API only records the request; the controller — the only component with Docker access — picks a busy managed worker and acts. Every time below is read from Postgres afterwards."
      />
      {isAdmin && <NewExperiment onStarted={list.refresh} />}
      {list.error && <ErrorNote>{list.error}</ErrorNote>}
      <Section title="Experiments" note="Poison messages for the SQS dead-letter queue are on the Smart Scheduler page.">
        {list.data && list.data.length === 0 && <Empty>No experiments yet.</Empty>}
        <div className="space-y-4">
          {list.data?.map((e) => (
            <article key={e.id} className="border border-line bg-surface p-4">
              <header className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
                <span className="font-display text-[20px]">{KINDS.find((k) => k.kind === e.kind)?.title}</span>
                <span className={`font-mono text-[12px] ${TONE[e.status]}`}>{e.status}</span>
                <span className="font-mono text-[11.5px] text-muted">requested {dateTime(e.requested_at)}</span>
                {e.job_id && (
                  <Link href={`/jobs/${e.job_id}`} className="font-mono text-[12px] hover:text-terracotta">
                    job {shortId(e.job_id)}
                  </Link>
                )}
                {e.status === "requested" && isAdmin && (
                  <button className="text-[12px] text-terracotta hover:underline" onClick={() => labApi.cancelChaos(e.id).then(list.refresh)}>
                    cancel
                  </button>
                )}
              </header>
              {e.status === "requested" && <p className="mt-2 text-[13px] text-muted">Waiting for a worker to be busy with the test job…</p>}
              {e.injected_at && <Timeline e={e} />}
              {e.result.verdict && (
                <p className={`mt-3 text-[13.5px] ${e.result.verdict.startsWith("recovered") ? "text-sage" : "text-terracotta"}`}>
                  {e.result.verdict}
                  {e.result.frames_expected != null && (
                    <span className="font-mono text-[12px] text-muted">
                      {" "}
                      · frames {e.result.frames_output}/{e.result.frames_expected} · dead tasks {e.result.dead_tasks}
                    </span>
                  )}
                </p>
              )}
              {e.error && <ErrorNote>{e.error}</ErrorNote>}
            </article>
          ))}
        </div>
      </Section>
    </>
  );
}
