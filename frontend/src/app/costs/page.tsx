"use client";

import Link from "next/link";
import { useState } from "react";
import { ErrorNote, PageHeader, Section, Stat } from "@/components/ui";
import { governance } from "@/lib/api";
import { bytes } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const DAYS = [1, 7, 30] as const;

function money(v: number | null, cur: string) {
  return v == null ? "—" : `${v.toLocaleString(undefined, { maximumFractionDigits: 4 })} ${cur}`;
}

export default function CostsPage() {
  const [days, setDays] = useState<(typeof DAYS)[number]>(30);
  const est = usePoll(() => governance.costs(days), 30000, [days]);
  const e = est.data;
  return (
    <>
      <PageHeader
        index="10 — Cost Estimator"
        title="What this would cost — hypothetically"
        lede="Measured usage multiplied by prices you enter in Settings. It is an estimate for planning and comparison, never a bill; your provider's billing console is the only source of actual charges."
        actions={
          <div className="flex border border-sand">
            {DAYS.map((d) => (
              <button key={d} onClick={() => setDays(d)} className={`px-3 py-1.5 font-mono text-[12px] ${days === d ? "bg-espresso text-surface" : "bg-surface"}`}>
                {d}d
              </button>
            ))}
          </div>
        }
      />
      {est.error && <ErrorNote>{est.error}</ErrorNote>}
      {e && (
        <>
          <div className="grid grid-cols-2 border-b border-line sm:grid-cols-4 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
            <Stat label="Busy worker time" value={`${(e.usage.busy_worker_seconds / 3600).toFixed(2)} h`} detail={`${e.usage.tasks} task runs in ${days} d`} />
            <Stat label="Stored in S3" value={bytes(e.usage.s3_stored_bytes)} detail="current versions RenderGrid synced" />
            <Stat label="SQS requests" value={e.usage.sqs_requests.toLocaleString()} detail={`counted over ${e.usage.sqs_days_counted} day(s)`} />
            <Stat
              label="Monthly estimate"
              value={e.monthly_total != null ? money(e.monthly_total, e.currency) : "—"}
              detail={e.monthly_total != null ? `hypothetical · ${e.priced_lines} priced line(s)` : "no prices entered"}
            />
          </div>
          <Section title="Breakdown (per 30-day month)" note={e.model.source_note ? `Prices: ${e.model.source_note}` : undefined}>
            {e.priced_lines === 0 && (
              <p className="mb-4 border-l-2 border-ochre bg-surface px-3 py-2 text-[13px]">
                No prices are set, so only measured usage is shown. An admin can enter prices in{" "}
                <Link className="text-terracotta underline" href="/settings">
                  Settings
                </Link>
                .
              </p>
            )}
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] text-[13px]">
                <thead>
                  <tr className="eyebrow border-b border-line text-left">
                    <th className="py-2 font-normal">Item</th>
                    <th className="py-2 text-right font-normal">Quantity</th>
                    <th className="py-2 text-right font-normal">Price</th>
                    <th className="py-2 text-right font-normal">Cost</th>
                    <th className="py-2 pl-6 font-normal">How it was measured</th>
                  </tr>
                </thead>
                <tbody>
                  {e.lines.map((l) => (
                    <tr key={l.item} className="border-b border-line align-top">
                      <td className="py-2">{l.item}</td>
                      <td className="py-2 text-right font-mono tabular">
                        {l.quantity == null ? "—" : l.quantity.toLocaleString(undefined, { maximumFractionDigits: 3 })} <span className="text-muted">{l.unit}</span>
                      </td>
                      <td className="py-2 text-right font-mono text-[12px]">{l.price == null ? <span className="text-muted">not set</span> : `${l.price} ${l.price_unit}`}</td>
                      <td className="py-2 text-right font-mono tabular">{money(l.cost, e.currency)}</td>
                      <td className="py-2 pl-6 text-[12px] text-muted">{l.basis}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-3 font-mono text-[11px] leading-relaxed text-muted">
              {e.note} The cloud vCPU line is a comparison only and is excluded from the total. Measured in {e.usage.storage_mode} storage and{" "}
              {e.usage.queue_mode} dispatch mode; the {days}-day window is scaled to 30 days for flows (requests, compute), while storage is what is held now.
            </p>
          </Section>
        </>
      )}
    </>
  );
}
