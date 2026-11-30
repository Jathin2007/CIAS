"use client";

import Link from "next/link";
import { useState } from "react";
import { Empty, ErrorNote, PageHeader, Section, Stat } from "@/components/ui";
import { governance } from "@/lib/api";
import { bytes, dateTime } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const DAYS = [1, 7, 30] as const;

function Counts({ data }: { data: Record<string, number | null> }) {
  const rows = Object.entries(data);
  if (!rows.length) return <Empty>Nothing recorded.</Empty>;
  return (
    <dl className="divide-y divide-line border-y border-line">
      {rows.map(([k, v]) => (
        <div key={k} className="grid grid-cols-[1fr_auto] gap-4 py-1.5 text-[12.5px]">
          <dt className="text-muted">{k.replaceAll("_", " ")}</dt>
          <dd className="font-mono tabular">{v == null ? "—" : k.endsWith("mem_peak") ? bytes(v) : v}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function ReportsPage() {
  const [days, setDays] = useState<(typeof DAYS)[number]>(7);
  const rep = usePoll(() => governance.report(days), 30000, [days]);
  const r = rep.data;
  return (
    <>
      <PageHeader
        index="16 — Reports"
        title="What actually happened"
        lede="Counts, sums and percentiles of RenderGrid's own records for a period: jobs, reliability, scaling, AI, storage, security and lab results. Download it as a self-contained HTML report for submissions or reviews."
        actions={
          <div className="flex items-center gap-2">
            <div className="flex border border-sand">
              {DAYS.map((d) => (
                <button key={d} onClick={() => setDays(d)} className={`px-3 py-1.5 font-mono text-[12px] ${days === d ? "bg-espresso text-surface" : "bg-surface"}`}>
                  {d}d
                </button>
              ))}
            </div>
            <a href={governance.reportUrl(days)} className="border border-sand bg-surface px-3.5 py-1.5 text-[13px] font-medium hover:border-muted/60">
              Download HTML
            </a>
          </div>
        }
      />
      {rep.error && <ErrorNote>{rep.error}</ErrorNote>}
      {r && (
        <>
          <div className="grid grid-cols-2 border-b border-line sm:grid-cols-4 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
            <Stat label="Jobs created" value={r.jobs.created} detail={`${r.jobs.by_status.completed ?? 0} completed · ${r.jobs.by_status.failed ?? 0} failed`} />
            <Stat
              label="Data compressed"
              value={bytes(r.jobs.bytes_in)}
              detail={r.jobs.median_reduction != null ? `→ ${bytes(r.jobs.bytes_out)} · median −${(r.jobs.median_reduction * 100).toFixed(1)}%` : "no compressions"}
            />
            <Stat label="Tasks retried" value={r.reliability.tasks_retried ?? 0} detail={`${r.reliability.tasks_dead ?? 0} dead-lettered`} />
            <Stat label="Peak workers" value={r.cluster.peak_workers ?? "—"} detail={`${r.cluster.scale_ups ?? 0} scale-ups · ${r.cluster.scale_downs ?? 0} scale-downs`} />
          </div>
          <p className="py-3 font-mono text-[11px] text-muted">
            {dateTime(r.period.from)} → {dateTime(r.period.to)} · RenderGrid {r.generated.app_version} · storage {r.generated.storage_mode} · dispatch{" "}
            {r.generated.queue_mode}
          </p>
          <div className="grid gap-x-10 lg:grid-cols-2">
            <Section title="Compression by strategy">
              {r.jobs.compress_by_strategy.length ? (
                <table className="w-full text-[13px]">
                  <thead>
                    <tr className="eyebrow border-b border-line text-left">
                      <th className="py-1.5 font-normal">Strategy</th>
                      <th className="py-1.5 text-right font-normal">Completed</th>
                      <th className="py-1.5 text-right font-normal">Median</th>
                      <th className="py-1.5 text-right font-normal">p90</th>
                    </tr>
                  </thead>
                  <tbody>
                    {r.jobs.compress_by_strategy.map((s) => (
                      <tr key={s.strategy} className="border-b border-line font-mono text-[12.5px]">
                        <td className="py-1.5">{s.strategy}</td>
                        <td className="py-1.5 text-right">{s.jobs}</td>
                        <td className="py-1.5 text-right">{s.median_wall_s ?? "—"} s</td>
                        <td className="py-1.5 text-right">{s.p90_wall_s ?? "—"} s</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <Empty>No completed compressions.</Empty>
              )}
            </Section>
            <Section title="Reliability">
              <Counts data={r.reliability} />
            </Section>
            <Section title="Cluster">
              <Counts data={r.cluster} />
            </Section>
            <Section title="Security">
              <Counts data={Object.fromEntries([...Object.entries(r.security.by_outcome).map(([k, v]) => [`requests ${k}`, v]), ...Object.entries(r.security.logins).map(([k, v]) => [`sign-ins ${k}`, v])])} />
            </Section>
            <Section title="Local AI">
              {r.ai.length ? (
                <Counts data={Object.fromEntries(r.ai.map((a) => [`${a.kind} ${a.status} (median ${a.median_ms ?? "—"} ms)`, a.calls]))} />
              ) : (
                <Empty>No AI calls in this period.</Empty>
              )}
            </Section>
            <Section title="Storage (now)">
              <Counts data={r.storage.by_sync_status} />
            </Section>
          </div>
          <Section title="Laboratory">
            {r.benchmarks.length === 0 && r.chaos.length === 0 && <Empty>No benchmarks or chaos experiments in this period.</Empty>}
            {r.benchmarks.map((b) => (
              <p key={b.id} className="text-[13px]">
                <Link className="font-medium hover:text-terracotta" href="/benchmarks">
                  {b.name}
                </Link>
                <span className="font-mono text-[12px] text-muted">
                  {" "}
                  · {b.summary.map((s) => `${s.strategy}×${s.workers} ${s.wall_s_median}s (${s.speedup.toFixed(2)}×)`).join(" · ")}
                </span>
              </p>
            ))}
            {r.chaos.map((c, i) => (
              <p key={i} className="text-[13px]">
                <Link className="font-medium hover:text-terracotta" href="/chaos">
                  {c.kind.replace("_", " ")}
                </Link>
                <span className="font-mono text-[12px] text-muted">
                  {" "}
                  · {c.status} · {c.verdict ?? ""}
                  {c.job_finished_s != null ? ` · job finished +${c.job_finished_s}s` : ""}
                </span>
              </p>
            ))}
          </Section>
          <Section title="Costs (hypothetical)">
            <p className="text-[13px]">
              {r.costs.monthly_total != null ? `${r.costs.monthly_total} ${r.costs.currency} per month with the prices entered in Settings.` : "No prices entered, so no money figures."}{" "}
              <Link className="text-terracotta underline" href="/costs">
                Breakdown
              </Link>
            </p>
          </Section>
        </>
      )}
    </>
  );
}
