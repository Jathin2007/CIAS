"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Button, Empty, ErrorNote, PageHeader, Section, Stat } from "@/components/ui";
import { api, type ClusterWorker, type MetricSeries, type Policy } from "@/lib/api";
import { bytes, duration, relative, shortId, time } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";
import { useCan } from "@/components/auth";

const HEALTH: Record<ClusterWorker["health"], string> = {
  healthy: "text-sage",
  starting: "text-ochre",
  draining: "text-espresso",
  unhealthy: "text-terracotta",
  stopped: "text-muted",
};

const EVENT_TONE: Record<string, string> = {
  scale_up: "text-sage",
  scale_down: "text-espresso",
  worker_removed: "text-muted",
  worker_failed: "text-terracotta",
  worker_unhealthy: "text-terracotta",
  scale_blocked: "text-ochre",
  controller_error: "text-terracotta",
  controller_refused: "text-terracotta",
  deadline_escalated: "text-ochre",
};

const axis = { fontSize: 10.5, fill: "#6b6058", fontFamily: "var(--font-mono)" };
const tooltipStyle = { background: "#fcf9f2", border: "1px solid #d9cdbd", borderRadius: 0, fontSize: 12, fontFamily: "var(--font-mono)" };
const hhmm = (t: string) => new Date(t).toLocaleTimeString(undefined, { hour12: false, hour: "2-digit", minute: "2-digit" });

function PoolChart({ series }: { series: MetricSeries }) {
  if (!series.cluster.length) return <Empty>No samples yet.</Empty>;
  return (
    <div className="h-[200px]">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={series.cluster} margin={{ top: 4, right: 4, left: -24, bottom: 0 }}>
          <CartesianGrid vertical={false} stroke="#e4d9c9" />
          <XAxis dataKey="t" tickFormatter={hhmm} tickLine={false} axisLine={{ stroke: "#d9cdbd" }} tick={axis} minTickGap={40} />
          <YAxis allowDecimals={false} domain={[0, 4]} tickLine={false} axisLine={false} tick={axis} />
          <Tooltip contentStyle={tooltipStyle} labelFormatter={(l) => time(String(l))} formatter={(v) => (typeof v === "number" ? v.toFixed(1) : v)} />
          <Legend wrapperStyle={{ fontSize: 11, fontFamily: "var(--font-mono)" }} iconType="plainline" />
          <Line type="stepAfter" dataKey="demand" name="demand" stroke="#a54832" strokeWidth={1.5} dot={false} isAnimationActive={false} />
          <Line type="stepAfter" dataKey="desired" name="desired" stroke="#d9cdbd" strokeWidth={2} strokeDasharray="4 3" dot={false} isAnimationActive={false} />
          <Line type="stepAfter" dataKey="active" name="active workers" stroke="#382f29" strokeWidth={2} dot={false} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

function CpuChart({ series }: { series: MetricSeries }) {
  if (!series.vm.length) return <Empty>No samples yet.</Empty>;
  const data = series.vm.map((v) => ({
    t: v.t,
    cpu: v.cpu_pct,
    mem: v.mem_bytes && v.mem_total ? (100 * v.mem_bytes) / v.mem_total : null,
  }));
  return (
    <div className="h-[200px]">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 4, right: 4, left: -24, bottom: 0 }}>
          <CartesianGrid vertical={false} stroke="#e4d9c9" />
          <XAxis dataKey="t" tickFormatter={hhmm} tickLine={false} axisLine={{ stroke: "#d9cdbd" }} tick={axis} minTickGap={40} />
          <YAxis domain={[0, 100]} tickLine={false} axisLine={false} tick={axis} unit="%" />
          <Tooltip contentStyle={tooltipStyle} labelFormatter={(l) => time(String(l))} formatter={(v) => (typeof v === "number" ? `${v.toFixed(0)}%` : v)} />
          <Legend wrapperStyle={{ fontSize: 11, fontFamily: "var(--font-mono)" }} iconType="plainline" />
          <Line type="monotone" dataKey="cpu" name="VM CPU" stroke="#a54832" strokeWidth={1.5} dot={false} isAnimationActive={false} />
          <Line type="monotone" dataKey="mem" name="VM memory" stroke="#53694e" strokeWidth={1.5} dot={false} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

function PolicyEditor({ current, onSaved }: { current: Policy; onSaved: () => void }) {
  const [p, setP] = useState<Policy>(current);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setP(current);
  }, [current.autoscale, current.min_workers, current.max_workers]); // eslint-disable-line react-hooks/exhaustive-deps
  const dirty = p.autoscale !== current.autoscale || p.min_workers !== current.min_workers || p.max_workers !== current.max_workers;
  const sel = "border border-sand bg-surface px-2 py-1 font-mono text-[12.5px]";

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await api.setPolicy(p);
      onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 text-[13px]">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={p.autoscale} onChange={(e) => setP({ ...p, autoscale: e.target.checked })} className="accent-terracotta" />
          Autoscale
        </label>
        <label className="flex items-center gap-2">
          <span className="text-muted">{p.autoscale ? "Min" : "Pinned at"}</span>
          <select
            className={sel}
            value={p.min_workers}
            onChange={(e) => {
              const v = Number(e.target.value);
              setP({ ...p, min_workers: v, max_workers: p.autoscale ? Math.max(v, p.max_workers) : Math.max(v, 1) });
            }}
          >
            {[0, 1, 2, 3].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
        </label>
        {p.autoscale && (
          <label className="flex items-center gap-2">
            <span className="text-muted">Max</span>
            <select className={sel} value={p.max_workers} onChange={(e) => setP({ ...p, max_workers: Number(e.target.value) })}>
              {[1, 2, 3].filter((n) => n >= p.min_workers).map((n) => (
                <option key={n}>{n}</option>
              ))}
            </select>
          </label>
        )}
        <Button disabled={!dirty || busy} onClick={() => save()}>
          {busy ? "Saving…" : "Apply policy"}
        </Button>
      </div>
      <p className="mt-2 font-mono text-[11px] text-muted">
        Hard limit 3 workers. Scale-up: one worker per 5 s tick, only with VM memory and CPU headroom. Scale-down: after 30 s of surplus, by draining an
        idle worker.
      </p>
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

export default function ClusterPage() {
  const cluster = usePoll(api.cluster, 2500);
  const canEdit = useCan("admin");
  const series = usePoll(() => api.metrics(15), 10000);
  const c = cluster.data;
  const s = c?.state;
  const vm = s?.vm;
  const vmUsed = vm?.mem_total && vm.mem_available != null ? vm.mem_total - vm.mem_available : null;

  return (
    <>
      <PageHeader
        index="04 — Worker Cluster"
        title="Autoscaling workers"
        lede="The controller owns the media worker containers: it sizes the pool to real demand, replaces workers that crash or stop heartbeating, and drains idle ones. All containers run on this one machine — this is container-level distribution, not a multi-host cluster."
      />
      {cluster.error && <ErrorNote>{cluster.error}</ErrorNote>}
      {c && !c.controller_online && (
        <ErrorNote>Controller offline: no state published in the last 20 s. Workers keep running but are not scaled or healed.</ErrorNote>
      )}

      <div className="grid grid-cols-2 border-b border-line sm:grid-cols-3 lg:grid-cols-6 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
        <Stat label="Active" value={s?.active ?? "—"} detail={s ? `desired ${s.desired}` : "—"} />
        <Stat label="Demand" value={s?.demand ?? "—"} detail="Σ min(job cap, tasks)" />
        <Stat label="Runnable" value={s?.runnable_tasks ?? "—"} detail={s ? `${s.running_tasks} running` : "—"} />
        <Stat label="VM CPU" value={vm?.cpu_pct != null ? `${vm.cpu_pct.toFixed(0)}%` : "—"} detail="15 s average" />
        <Stat label="VM memory" value={vmUsed != null ? bytes(vmUsed) : "—"} detail={vm?.mem_total ? `of ${bytes(vm.mem_total)}` : "—"} />
        <Stat
          label="Controller"
          value={<span className={c?.controller_online ? "text-sage" : "text-terracotta"}>{c ? (c.controller_online ? "Online" : "Offline") : "—"}</span>}
          detail={s ? `tick ${s.controller.tick_seconds}s · up ${relative(s.controller.started_at).replace(" ago", "")}` : "—"}
        />
      </div>
      {s && (
        <p className="mt-3 font-mono text-[11.5px] text-muted">
          {s.summary}
          {s.holding.length > 0 && <span className="text-ochre"> · holding: {s.holding.join("; ")}</span>}
        </p>
      )}

      <Section title="Policy">
        {c &&
          (canEdit ? (
            <PolicyEditor current={c.policy} onSaved={cluster.refresh} />
          ) : (
            <p className="font-mono text-[12px] text-muted">Only admins can change the worker policy.</p>
          ))}
      </Section>

      <Section title="Workers" note="Managed containers (rendergrid-mw-*), joined with their Redis heartbeats and Docker stats.">
        {s && s.workers.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Container</th>
                  <th className="py-2 font-normal">Health</th>
                  <th className="py-2 font-normal">Doing</th>
                  <th className="py-2 text-right font-normal">CPU</th>
                  <th className="py-2 text-right font-normal">Memory</th>
                  <th className="py-2 text-right font-normal">Tasks</th>
                  <th className="py-2 text-right font-normal">Up</th>
                </tr>
              </thead>
              <tbody>
                {s.workers.map((w) => (
                  <tr key={w.container} className="border-b border-line">
                    <td className="py-2 font-mono text-[12px]" title={w.worker_id ?? w.container}>
                      {w.name}
                    </td>
                    <td className={`py-2 font-mono text-[12px] ${HEALTH[w.health]}`}>{w.health}</td>
                    <td className="py-2 font-mono text-[12px]">
                      {w.current_job ? (
                        <Link href={`/jobs/${w.current_job}`} className="hover:text-terracotta">
                          {w.current_kind === "video_segment" ? "segment" : w.current_kind} · {shortId(w.current_job)}
                        </Link>
                      ) : (
                        <span className="text-muted">{w.activity ?? "—"}</span>
                      )}
                    </td>
                    <td className="py-2 text-right font-mono tabular">{w.cpu_pct != null ? `${w.cpu_pct.toFixed(0)}%` : "—"}</td>
                    <td className="py-2 text-right font-mono tabular">
                      {bytes(w.mem_bytes)} <span className="text-muted">/ {bytes(w.mem_limit)}</span>
                    </td>
                    <td className="py-2 text-right font-mono tabular">
                      {w.tasks_completed}
                      {w.tasks_failed > 0 && <span className="text-terracotta"> · {w.tasks_failed}✕</span>}
                    </td>
                    <td className="py-2 text-right font-mono text-[12px] text-muted">{duration((Date.now() - new Date(w.created_at).getTime()) / 1000)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{c ? "No managed workers." : "Loading…"}</Empty>
        )}
      </Section>

      <div className="grid gap-x-12 lg:grid-cols-2">
        <Section title="Pool vs demand" aside={<span className="eyebrow">last 15 min</span>}>
          {series.data ? <PoolChart series={series.data} /> : <Empty>Loading…</Empty>}
        </Section>
        <Section title="Docker VM load" aside={<span className="eyebrow">last 15 min</span>} note={s?.host.reason}>
          {series.data ? <CpuChart series={series.data} /> : <Empty>Loading…</Empty>}
        </Section>
      </div>

      <div className="grid gap-x-12 lg:grid-cols-[1fr_1.3fr]">
        <Section title="Containers" note="Every RenderGrid container, from the Docker stats API.">
          {s ? (
            <table className="w-full text-[13px]">
              <tbody>
                {s.containers.map((ct) => (
                  <tr key={ct.name} className="border-b border-line">
                    <td className="py-1.5 font-mono text-[12px]">{ct.name.replace("rendergrid-", "")}</td>
                    <td className="py-1.5 text-right font-mono tabular">{ct.cpu_pct != null ? `${ct.cpu_pct.toFixed(1)}%` : "—"}</td>
                    <td className="py-1.5 text-right font-mono tabular">{bytes(ct.mem_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty>Loading…</Empty>
          )}
        </Section>

        <Section title="Decisions & lifecycle" note="Every scaling action, health action and blocked scale-up, newest first.">
          {c && c.events.length > 0 ? (
            <ol className="max-h-[420px] overflow-y-auto text-[13px]">
              {c.events.map((e) => (
                <li key={e.id} className="grid grid-cols-[64px_128px_1fr] gap-3 border-b border-line py-1.5">
                  <span className="font-mono text-[11.5px] text-muted tabular">{time(e.ts)}</span>
                  <span className={`truncate font-mono text-[11px] uppercase tracking-wide ${EVENT_TONE[e.kind] ?? "text-espresso"}`}>
                    {e.kind.replaceAll("_", " ")}
                  </span>
                  <span className="min-w-0 break-words">{e.message}</span>
                </li>
              ))}
            </ol>
          ) : (
            <Empty>No events yet.</Empty>
          )}
        </Section>
      </div>
    </>
  );
}
