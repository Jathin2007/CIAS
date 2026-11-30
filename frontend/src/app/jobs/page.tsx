"use client";

import Link from "next/link";
import { useState } from "react";
import { BatchPanel } from "@/components/batch-panel";
import { Button, Empty, ErrorNote, PageHeader, ProgressBar, Section, StatusBadge } from "@/components/ui";
import { api, type JobStatus } from "@/lib/api";
import { shortWorker, taskLabel } from "@/components/task-views";
import { bytes, dateTime, duration, elapsed, reduction, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const FILTERS: (JobStatus | "all")[] = ["all", "queued", "running", "paused", "completed", "failed", "cancelled"];

export default function JobManager() {
  const [filter, setFilter] = useState<JobStatus | "all">("all");
  const jobs = usePoll(() => api.listJobs(filter === "all" ? {} : { status: filter }), 2000, [filter]);
  const [actionError, setActionError] = useState<string | null>(null);
  const dead = usePoll(api.deadTasks, 5000);

  async function act(fn: (id: string) => Promise<unknown>, id: string) {
    setActionError(null);
    try {
      await fn(id);
      jobs.refresh();
      dead.refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <>
      <PageHeader
        index="03 — Job Manager"
        title="Every job, persisted"
        lede="Every job is a set of persistent tasks in Postgres. Workers claim tasks atomically and renew a 30-second lease; a task whose worker dies returns to the queue, and one that keeps failing is moved to the dead-letter list."
      />

      <Section
        title="Jobs"
        aside={
          <div className="flex flex-wrap gap-1" role="tablist" aria-label="Filter by status">
            {FILTERS.map((f) => (
              <button
                key={f}
                role="tab"
                aria-selected={filter === f}
                onClick={() => setFilter(f)}
                className={`px-2.5 py-1 font-mono text-[11.5px] capitalize ${
                  filter === f ? "bg-espresso text-surface" : "text-muted hover:text-ink"
                }`}
              >
                {f}
              </button>
            ))}
          </div>
        }
      >
        {(jobs.error || actionError) && <ErrorNote>{jobs.error || actionError}</ErrorNote>}
        {jobs.data && jobs.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[960px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Job</th>
                  <th className="py-2 font-normal">Source</th>
                  <th className="py-2 font-normal">Status</th>
                  <th className="w-[16%] py-2 font-normal">Progress</th>
                  <th className="py-2 font-normal">Settings</th>
                  <th className="py-2 text-right font-normal">Tasks</th>
                  <th className="py-2 text-right font-normal">Workers</th>
                  <th className="py-2 text-right font-normal">Time</th>
                  <th className="py-2 text-right font-normal">Size</th>
                  <th className="py-2 text-right font-normal">Created</th>
                  <th className="py-2" />
                </tr>
              </thead>
              <tbody>
                {jobs.data.map((j) => (
                  <tr key={j.id} className="border-b border-line align-middle">
                    <td className="py-2 font-mono text-[12px]">
                      <Link href={`/jobs/${j.id}`} className="hover:text-terracotta">{shortId(j.id)}</Link>
                    </td>
                    <td className="max-w-[200px] truncate py-2" title={j.input_asset?.original_filename}>
                      {j.input_asset?.original_filename ?? "—"}
                    </td>
                    <td className="py-2"><StatusBadge status={j.status} /></td>
                    <td className="py-2 pr-4">
                      <div className="flex items-center gap-2">
                        <ProgressBar value={j.progress} status={j.status} />
                        <span className="w-9 text-right font-mono text-[11px] tabular text-muted">{Math.round(j.progress * 100)}%</span>
                      </div>
                    </td>
                    <td className="py-2 font-mono text-[11.5px] text-muted">
                      {j.strategy === "segmented" ? `${j.segment_seconds}s segments` : "single"} · crf {j.params.crf}
                      {j.params.max_height ? ` · ${j.params.max_height}p` : ""}
                    </td>
                    <td className="py-2 text-right font-mono tabular text-muted">
                      {j.task_counts.total ? `${j.task_counts.completed}/${j.task_counts.total}` : "—"}
                      {j.task_counts.dead > 0 && <span className="text-terracotta"> ·{j.task_counts.dead}✕</span>}
                    </td>
                    <td className="py-2 text-right font-mono tabular text-muted" title={j.workers.join(", ")}>
                      {j.workers.length || "—"}
                    </td>
                    <td className="py-2 text-right font-mono tabular">{duration(elapsed(j.started_at, j.finished_at))}</td>
                    <td className="py-2 text-right font-mono tabular">
                      {j.output_asset ? (
                        <span title={`${bytes(j.input_asset?.size_bytes)} → ${bytes(j.output_asset.size_bytes)}`}>
                          {reduction(j.input_asset?.size_bytes, j.output_asset.size_bytes)}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="py-2 text-right font-mono text-[12px] text-muted">{dateTime(j.created_at)}</td>
                    <td className="py-2 text-right">
                      {["queued", "running", "paused"].includes(j.status) && (
                        <Button variant="danger" className="px-2 py-1 text-[12px]" onClick={() => act(api.cancelJob, j.id)}>
                          Cancel
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{jobs.loading ? "Loading…" : filter === "all" ? "No jobs yet. Start one from Media Studio." : `No ${filter} jobs.`}</Empty>
        )}
      </Section>

      <Section
        title="Dead letter"
        note="Tasks that failed deterministically (FFmpeg rejected the input) or exhausted their retries. Their job is marked failed; retrying it re-runs only unfinished tasks."
        aside={<span className="eyebrow">{dead.data?.length ?? 0} tasks</span>}
      >
        {dead.data && dead.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Job</th>
                  <th className="py-2 font-normal">Task</th>
                  <th className="py-2 font-normal">Error</th>
                  <th className="py-2 text-right font-normal">Attempts</th>
                  <th className="py-2 text-right font-normal">Last worker</th>
                  <th className="py-2" />
                </tr>
              </thead>
              <tbody>
                {dead.data.map((t) => (
                  <tr key={t.id} className="border-b border-line align-top">
                    <td className="py-2 font-mono text-[12px]">
                      <Link href={`/jobs/${t.job_id}`} className="hover:text-terracotta">{shortId(t.job_id)}</Link>
                    </td>
                    <td className="py-2">{taskLabel(t)}</td>
                    <td className="max-w-[360px] py-2 font-mono text-[11px] text-terracotta">
                      <span className="line-clamp-2" title={t.error ?? ""}>{t.error}</span>
                    </td>
                    <td className="py-2 text-right font-mono tabular">{t.attempts}/{t.max_attempts}</td>
                    <td className="py-2 text-right font-mono text-[11px] text-muted">{t.worker_id ? shortWorker(t.worker_id) : "—"}</td>
                    <td className="py-2 text-right">
                      <Button variant="secondary" className="px-2 py-1 text-[12px]" onClick={() => act(api.retryJob, t.job_id)}>
                        Retry job
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{dead.loading ? "Loading…" : "No dead tasks."}</Empty>
        )}
      </Section>
      <BatchPanel />
    </>
  );
}
