"use client";

import { useState } from "react";
import { Button, Empty, ErrorNote, PageHeader, Section, Stat } from "@/components/ui";
import { opsApi } from "@/lib/api";
import { bytes, dateTime } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

/* eslint-disable @typescript-eslint/no-explicit-any */
const STATE_TONE: Record<string, string> = { OK: "text-sage", ALARM: "text-terracotta", INSUFFICIENT_DATA: "text-muted" };

export default function CloudPage() {
  const [refresh, setRefresh] = useState(0);
  const mon = usePoll(() => opsApi.cloud(refresh > 0), 60000, [refresh]);
  const backups = usePoll(() => fetchBackups(), 120000);
  const d = mon.data as any;
  return (
    <>
      <PageHeader
        index="07 — AWS Monitor"
        title="What AWS sees"
        lede="An object-verifier Lambda re-hashes every file RenderGrid stores in S3 and compares it with the SHA-256 recorded at upload; CloudWatch holds RenderGrid's metrics and alarms; a budget watches the bill. Read through the least-privilege app role, within the free tier."
        actions={
          <Button variant="secondary" onClick={() => setRefresh((n) => n + 1)}>
            Refresh from AWS
          </Button>
        }
      />
      {mon.error && <ErrorNote>{mon.error}</ErrorNote>}
      {d?.mode === "local" && <Empty>{d.message}</Empty>}
      {d?.mode === "hybrid" && (
        <>
          <div className="grid grid-cols-2 border-b border-line sm:grid-cols-4 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
            <Stat label="Verifier invocations (24 h)" value={d.last_24h?.invocations ?? "—"} detail={`${d.last_24h?.errors ?? 0} errors`} />
            <Stat label="Objects verified (24 h)" value={d.last_24h?.objects_verified ?? "—"} detail={`${bytes(d.last_24h?.verified_bytes)} re-hashed`} />
            <Stat label="Mismatches (24 h)" value={d.last_24h?.objects_mismatched ?? "—"} detail={`${d.last_24h?.objects_skipped ?? 0} skipped (deleted first)`} />
            <Stat
              label="Budget this month"
              value={d.budget?.actual != null ? `${Number(d.budget.actual).toFixed(2)} ${d.budget.unit}` : "—"}
              detail={d.budget?.limit ? `of ${Number(d.budget.limit).toFixed(2)} ${d.budget.unit}${d.budget.forecast ? ` · forecast ${Number(d.budget.forecast).toFixed(2)}` : ""}` : d.budget?.error}
            />
          </div>
          <p className="py-2 font-mono text-[11px] text-muted">
            {d.region} · fetched {dateTime(d.generated_at)}
            {d.cached_age_s ? ` · cached ${d.cached_age_s} s ago` : ""} · {d.cost_controls?.custom_metrics}/{d.cost_controls?.custom_metrics_free} free custom metrics used ·{" "}
            {d.cost_controls?.reads}
          </p>
          <div className="grid gap-x-10 lg:grid-cols-2">
            <Section title="Object-verifier Lambda">
              {d.lambda?.error ? (
                <ErrorNote>{d.lambda.error}</ErrorNote>
              ) : (
                <dl className="grid grid-cols-2 gap-y-1 font-mono text-[12.5px]">
                  <dt className="text-muted">Function</dt><dd>{d.lambda?.name}</dd>
                  <dt className="text-muted">State</dt><dd className="text-sage">{d.lambda?.state}</dd>
                  <dt className="text-muted">Runtime</dt><dd>{d.lambda?.runtime} · {d.lambda?.architecture}</dd>
                  <dt className="text-muted">Memory · timeout</dt><dd>{d.lambda?.memory_mb} MB · {d.lambda?.timeout_s} s</dd>
                  <dt className="text-muted">Deployed</dt><dd>{d.lambda?.last_modified}</dd>
                </dl>
              )}
            </Section>
            <Section title="Alarms" note="No paid actions: they only change state.">
              <ul className="space-y-1.5">
                {(d.alarms ?? []).map((a: any) => (
                  <li key={a.name} className="text-[13px]">
                    <span className={`font-mono text-[12px] ${STATE_TONE[a.state] ?? ""}`}>{a.state}</span> <span className="font-mono">{a.name}</span>
                    <div className="text-[12px] text-muted">{a.description}</div>
                  </li>
                ))}
              </ul>
            </Section>
          </div>
          <Section title="Recent verifications" note="From the Lambda's CloudWatch log (last 24 h).">
            {(d.recent_verifications ?? []).length === 0 ? (
              <Empty>No objects were written to S3 in the last 24 hours.</Empty>
            ) : (
              <table className="w-full text-[12.5px]">
                <tbody>
                  {d.recent_verifications.map((r: any, i: number) => (
                    <tr key={i} className="border-b border-line font-mono">
                      <td className="py-1 text-muted">{dateTime(r.at)}</td>
                      <td className={`py-1 ${r.result === "verified" ? "text-sage" : r.result === "mismatch" ? "text-terracotta" : "text-muted"}`}>{r.result}</td>
                      <td className="max-w-[420px] truncate py-1" title={r.key}>{r.key}</td>
                      <td className="py-1 text-right">{r.bytes != null ? bytes(r.bytes) : r.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Section>
          <Section title="RenderGrid metrics in CloudWatch" note="Published by the cloud agent once a minute (maximum per 5 minutes, last 6 hours).">
            <dl className="grid gap-x-8 gap-y-2 font-mono text-[12.5px] sm:grid-cols-3">
              {Object.entries(d.app_metrics ?? {}).map(([k, pts]: [string, any]) => (
                <div key={k}>
                  <dt className="text-muted">{k}</dt>
                  <dd>{pts.length ? `${pts[pts.length - 1].v} now · peak ${Math.max(...pts.map((p: any) => p.v))} · ${pts.length} points` : "no data yet"}</dd>
                </div>
              ))}
            </dl>
          </Section>
        </>
      )}
      <Section title="Database backups in S3" note="Made with ./scripts/backup.sh (pg_dump, SHA-256 verified by S3 and re-checked by the Lambda); restore-tested with ./scripts/restore.sh.">
        {backups.data?.backups?.length ? (
          <table className="w-full text-[12.5px]">
            <tbody>
              {backups.data.backups.map((b: any) => (
                <tr key={b.name} className="border-b border-line font-mono">
                  <td className="py-1">{b.name}</td>
                  <td className="py-1 text-right">{bytes(b.bytes)}</td>
                  <td className="py-1 text-muted">sha256 {String(b.sha256).slice(0, 12)}…</td>
                  <td className="py-1 text-muted">{dateTime(b.modified)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty>{backups.data?.message ?? "No backups in S3 yet. Run ./scripts/backup.sh."}</Empty>
        )}
      </Section>
    </>
  );
}

async function fetchBackups(): Promise<any> {
  const { API_URL, GUARD_HEADER } = await import("@/lib/api");
  const r = await fetch(`${API_URL}/api/v1/cloud/backups`, { credentials: "include", headers: { ...GUARD_HEADER } });
  if (!r.ok) throw new Error(`backups: HTTP ${r.status}`);
  return r.json();
}
