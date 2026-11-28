"use client";

import Link from "next/link";
import { CompressionChart } from "@/components/compression-chart";
import { Empty, ErrorNote, PageHeader, Section, Stat, StatusBadge } from "@/components/ui";
import { api, type Overview } from "@/lib/api";
import { bytes, relative, shortId, time } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

function ResourceSummary({ cluster }: { cluster: Overview["cluster"] }) {
  if (!cluster.controller_online || !cluster.vm) {
    return (
      <p className="border-l-2 border-terracotta pl-3 text-[12px] text-muted">
        Controller offline: container and VM metrics are unavailable until it reports again.
      </p>
    );
  }
  const vm = cluster.vm;
  const used = vm.mem_total && vm.mem_available != null ? vm.mem_total - vm.mem_available : null;
  return (
    <div className="space-y-2">
      <div className="eyebrow">Docker VM (measured by the controller)</div>
      <table className="w-full text-[13px]">
        <tbody>
          <tr className="border-b border-line">
            <td className="py-1.5 text-muted">CPU (all containers)</td>
            <td className="py-1.5 text-right font-mono tabular">{vm.cpu_pct != null ? `${vm.cpu_pct.toFixed(0)}%` : "—"}</td>
          </tr>
          <tr className="border-b border-line">
            <td className="py-1.5 text-muted">Memory</td>
            <td className="py-1.5 text-right font-mono tabular">
              {bytes(used)} / {bytes(vm.mem_total)}
            </td>
          </tr>
          <tr className="border-b border-line">
            <td className="py-1.5 text-muted">Workers</td>
            <td className="py-1.5 text-right font-mono tabular">
              {cluster.active} active · {cluster.desired} desired
            </td>
          </tr>
        </tbody>
      </table>
      <p className="text-[11.5px] text-muted">
        {cluster.host?.reason}{" "}
        <Link href="/cluster" className="underline decoration-sand underline-offset-4 hover:text-ink">
          Worker Cluster →
        </Link>
      </p>
    </div>
  );
}

export default function CommandCenter() {
  const { data, error } = usePoll(api.overview, 3000);
  const vol = data?.storage.volume;
  const usedPct = vol ? (vol.used_bytes / vol.total_bytes) * 100 : 0;

  return (
    <>
      <PageHeader
        index="01 — Command Center"
        title="System at a glance"
        lede="Live state of the queue, workers, storage and local AI. Every figure below is read from Postgres, Redis heartbeats or the filesystem — refreshed every three seconds."
      />
      {error && <ErrorNote>{error}</ErrorNote>}

      <div className="grid grid-cols-2 divide-line border-b border-line sm:grid-cols-3 lg:grid-cols-6 lg:divide-x [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
        <Stat label="Queue" value={data?.queue.length ?? "—"} detail={data ? `tasks · ${data.tasks.running} running` : "tasks awaiting a worker"} />
        <Stat label="Running jobs" value={data?.jobs.running ?? "—"} detail={`${data?.jobs.queued ?? 0} queued · ${data?.jobs.paused ?? 0} paused`} />
        <Stat label="Completed" value={data?.jobs.completed ?? "—"} detail="all time" />
        <Stat
          label="Failed"
          value={<span className={data?.jobs.failed ? "text-terracotta" : ""}>{data?.jobs.failed ?? "—"}</span>}
          detail={`${data?.tasks.dead ?? 0} dead tasks · ${data?.jobs.cancelled ?? 0} cancelled`}
        />
        <Stat
          label="Workers"
          value={data?.workers.total ?? "—"}
          detail={data ? `${data.workers.busy} busy · ${data.workers.idle} idle` : "—"}
        />
        <Stat
          label="Local AI"
          value={
            data ? (
              <span className={data.ai.reachable ? "text-sage" : "text-terracotta"}>
                {data.ai.reachable ? "Online" : "Offline"}
              </span>
            ) : (
              "—"
            )
          }
          detail={
            data?.ai.reachable
              ? `${data.ai.model}${data.ai.model_installed ? "" : " (missing)"} · ${
                  data.ai.latency?.by_kind.chat?.median_ms ? `chat median ${(data.ai.latency.by_kind.chat.median_ms / 1000).toFixed(1)} s` : `probe ${data.ai.latency_ms} ms`
                }`
              : data?.ai.model
          }
        />
      </div>

      <div className="grid gap-x-12 lg:grid-cols-[1.4fr_1fr]">
        <Section
          title="Compression results"
          note="Input vs output size for the most recent completed jobs."
          aside={<span className="eyebrow">MB · last 12</span>}
        >
          {data && data.recent_completions.length > 0 ? (
            <CompressionChart rows={data.recent_completions} />
          ) : (
            <Empty>
              No completed jobs yet. <Link className="underline decoration-sand underline-offset-4 hover:text-ink" href="/media">Upload a video</Link> to begin.
            </Empty>
          )}
        </Section>

        <Section title="Workers" note="From Redis heartbeats (TTL 15 s). Containers on this one machine — not separate hosts. A worker that stops beating disappears here.">
          {data && data.workers.items.length > 0 ? (
            <table className="w-full text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Worker</th>
                  <th className="py-2 font-normal">State</th>
                  <th className="py-2 text-right font-normal">Tasks</th>
                  <th className="py-2 text-right font-normal">Seen</th>
                </tr>
              </thead>
              <tbody>
                {data.workers.items.map((w) => (
                  <tr key={w.id} className="border-b border-line">
                    <td className="max-w-[140px] truncate py-2 font-mono text-[12px]" title={w.id}>
                      {w.hostname}
                    </td>
                    <td className="py-2">
                      <StatusBadge status={w.state} />
                      {w.current_job && (
                        <Link href={`/jobs/${w.current_job}`} className="ml-2 font-mono text-[11px] text-muted hover:text-ink">
                          {w.current_kind === "video_segment" ? "segment" : w.current_kind} · {shortId(w.current_job)}
                        </Link>
                      )}
                    </td>
                    <td className="py-2 text-right font-mono tabular">{w.tasks_completed}</td>
                    <td className="py-2 text-right font-mono text-[12px] text-muted">{relative(w.last_seen)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty>{data ? "No live workers. Jobs will wait in the queue." : "Loading…"}</Empty>
          )}
        </Section>
      </div>

      <div className="grid gap-x-12 lg:grid-cols-[1fr_1.4fr]">
        <Section
          title="Storage"
          note="Media volume inside the Docker Desktop VM — this is not the macOS host disk."
        >
          {vol ? (
            <div className="space-y-4">
              <div>
                <div className="mb-1.5 flex justify-between font-mono text-[12px]">
                  <span>{bytes(vol.used_bytes)} used</span>
                  <span className="text-muted">{bytes(vol.free_bytes)} free of {bytes(vol.total_bytes)}</span>
                </div>
                <div className="h-2 bg-sand/50">
                  <div className={`h-full ${usedPct > 85 ? "bg-terracotta" : "bg-espresso"}`} style={{ width: `${usedPct}%` }} />
                </div>
              </div>
              <table className="w-full text-[13px]">
                <tbody>
                  {(["upload", "output"] as const).map((k) => (
                    <tr key={k} className="border-b border-line">
                      <td className="py-1.5 text-muted">{k === "upload" ? "Uploads" : "Outputs"}</td>
                      <td className="py-1.5 text-right font-mono tabular">{data!.storage.rendergrid_files[k]} files</td>
                      <td className="py-1.5 text-right font-mono tabular">{bytes(data!.storage.rendergrid_bytes[k])}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <ResourceSummary cluster={data!.cluster} />
            </div>
          ) : (
            <Empty>Loading…</Empty>
          )}
        </Section>

        <Section title="Recent events" note="Job lifecycle events, newest first.">
          {data && data.recent_events.length > 0 ? (
            <ol className="text-[13px]">
              {data.recent_events.map((e, i) => (
                <li key={i} className="grid grid-cols-[64px_104px_1fr] gap-3 border-b border-line py-1.5">
                  <span className="font-mono text-[11.5px] text-muted tabular">{time(e.ts)}</span>
                  <span className="truncate font-mono text-[11.5px] uppercase tracking-wide text-espresso">{e.kind}</span>
                  <Link href={`/jobs/${e.job_id}`} className="truncate hover:text-terracotta" title={e.message}>
                    {e.message}
                  </Link>
                </li>
              ))}
            </ol>
          ) : (
            <Empty>{data ? "No events recorded yet." : "Loading…"}</Empty>
          )}
        </Section>
      </div>
    </>
  );
}
