"use client";

import Link from "next/link";
import { DispatchPanel } from "@/components/dispatch-panel";
import { InsightsPanel } from "@/components/insights-panel";
import { Empty, ErrorNote, PageHeader, Section, Stat, StatusBadge } from "@/components/ui";
import { api, PRIORITY_LABEL } from "@/lib/api";
import { duration, shortId, time } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const MODE_NOTE = { economy: "1", balanced: "2", turbo: "3" } as const;

export default function SchedulerPage() {
  const q = usePoll(api.schedulerQueue, 2000);
  const d = q.data;

  return (
    <>
      <PageHeader
        index="05 — Smart Scheduler"
        title="Who runs next, and why"
        lede="Workers ask Postgres for the next task in this order: priority, then earliest deadline, then oldest job — and never more tasks of one job at once than its mode allows. A deadline predicted to be missed escalates the job to turbo."
      />
      {q.error && <ErrorNote>{q.error}</ErrorNote>}

      <div className="grid grid-cols-2 border-b border-line sm:grid-cols-4 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
        <Stat label="Active jobs" value={d?.jobs.length ?? "—"} />
        <Stat label="Runnable tasks" value={d?.runnable_tasks ?? "—"} detail={d ? `${d.running_tasks} running` : undefined} />
        <Stat label="Worker demand" value={d?.demand ?? "—"} detail="what the controller scales to" />
        <Stat
          label="Throughput"
          value={d?.fps_per_worker != null ? d.fps_per_worker.toFixed(1) : "—"}
          detail={d?.fps_per_worker != null ? "frames/s per worker, measured" : "no completed segments yet"}
        />
      </div>

      <Section title="Queue" note={d?.ordering}>
        {d && d.jobs.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[900px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">#</th>
                  <th className="py-2 font-normal">Job</th>
                  <th className="py-2 font-normal">Status</th>
                  <th className="py-2 font-normal">Priority</th>
                  <th className="py-2 font-normal">Deadline</th>
                  <th className="py-2 font-normal">Mode · cap</th>
                  <th className="py-2 text-right font-normal">Running</th>
                  <th className="py-2 text-right font-normal">Waiting</th>
                  <th className="py-2 text-right font-normal">Done</th>
                  <th className="py-2 text-right font-normal">Estimate</th>
                </tr>
              </thead>
              <tbody>
                {d.jobs.map((j) => (
                  <tr key={j.job_id} className="border-b border-line">
                    <td className="py-2 font-mono tabular text-muted">{j.rank}</td>
                    <td className="max-w-[220px] py-2">
                      <Link href={`/jobs/${j.job_id}`} className="font-mono text-[12px] hover:text-terracotta">
                        {shortId(j.job_id)}
                      </Link>
                      <div className="truncate text-[12px] text-muted">{j.source}</div>
                    </td>
                    <td className="py-2">
                      <StatusBadge status={j.status} />
                    </td>
                    <td className={`py-2 font-mono text-[12px] ${j.priority === 2 ? "text-terracotta" : ""}`}>{PRIORITY_LABEL[j.priority]}</td>
                    <td className="py-2 font-mono text-[12px]">
                      {j.deadline_at ? time(j.deadline_at) : <span className="text-muted">—</span>}
                      {j.at_risk && <div className="text-[11px] text-terracotta">at risk</div>}
                    </td>
                    <td className="py-2 font-mono text-[12px]">
                      {j.mode} · {j.max_parallel}
                      {j.max_parallel > Number(MODE_NOTE[j.mode]) && <span className="text-ochre"> (escalated)</span>}
                    </td>
                    <td className="py-2 text-right font-mono tabular">{j.tasks.running}</td>
                    <td className="py-2 text-right font-mono tabular">{j.tasks.queued + j.tasks.pending}</td>
                    <td className="py-2 text-right font-mono tabular">{j.tasks.completed}</td>
                    <td className="py-2 text-right font-mono text-[12px]">
                      {j.estimate_seconds != null ? duration(j.estimate_seconds) : <span className="text-muted">n/a</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{q.loading ? "Loading…" : "No active jobs. Start one from Media Studio — try two jobs with different priorities."}</Empty>
        )}
        <p className="mt-3 font-mono text-[11px] text-muted">
          Estimates use throughput measured from recently completed segments and apply to segmented jobs only; without history the scheduler makes no
          estimate and escalates nothing.
        </p>
      </Section>
      <InsightsPanel />
      <DispatchPanel />
    </>
  );
}
