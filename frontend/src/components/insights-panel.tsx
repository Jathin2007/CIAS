"use client";

import { opsApi } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";
import { Empty, ErrorNote, Section } from "./ui";

const TONE = { info: "text-muted", warning: "text-ochre", critical: "text-terracotta" } as const;

/** Prediction accuracy, the controller's demand forecast, and detected anomalies. */
export function InsightsPanel() {
  const acc = usePoll(opsApi.accuracy, 10000);
  const an = usePoll(() => opsApi.anomalies(false), 5000);
  const a = acc.data;
  const open = (an.data ?? []).filter((x) => !x.closed_at);
  return (
    <>
      <Section
        title="Prediction and forecast"
        note="Processing times are predicted from this machine's completed jobs (a fitted line per operation); the controller pre-warms workers from the recent arrival rate × measured task time (Little's law)."
      >
        {acc.error && <ErrorNote>{acc.error}</ErrorNote>}
        {a && (
          <dl className="grid grid-cols-2 gap-x-8 gap-y-2 font-mono text-[12.5px] sm:grid-cols-4">
            <div><dt className="text-muted">Jobs scored</dt><dd>{a.jobs}</dd></div>
            <div><dt className="text-muted">Mean abs. error</dt><dd>{a.mae_s != null ? `${a.mae_s} s` : "—"}</dd></div>
            <div><dt className="text-muted">Median error</dt><dd>{a.median_abs_pct_error != null ? `${a.median_abs_pct_error}%` : "—"}</dd></div>
            <div><dt className="text-muted">Within ±25%</dt><dd>{a.within_25pct != null ? `${a.within_25pct}/${a.jobs}` : "—"}</dd></div>
            <div><dt className="text-muted">Tasks arrived (10 min)</dt><dd>{a.forecast.arrivals_10min}</dd></div>
            <div><dt className="text-muted">Median task time</dt><dd>{a.forecast.median_task_s != null ? `${a.forecast.median_task_s} s` : "—"}</dd></div>
            <div><dt className="text-muted">Forecast workers</dt><dd>{a.forecast.workers}</dd></div>
          </dl>
        )}
      </Section>
      <Section title="Anomalies" note="Slow jobs vs their prediction, straggler segments, failure bursts, memory pressure and stuck queues — opened once, closed automatically when they clear.">
        {an.error && <ErrorNote>{an.error}</ErrorNote>}
        {an.data && an.data.length === 0 && <Empty>Nothing unusual has been detected.</Empty>}
        <p className="mb-2 font-mono text-[12px]">{open.length} open</p>
        <ul className="space-y-1.5">
          {an.data?.slice(0, 20).map((x) => (
            <li key={x.id} className="text-[13px]">
              <span className={`font-mono text-[11.5px] ${TONE[x.severity]}`}>{x.severity}</span>{" "}
              <span className="font-mono text-[11.5px] text-muted">{x.kind}</span> {x.message}
              <span className="font-mono text-[11px] text-muted">
                {" "}
                · {dateTime(x.opened_at)}
                {x.closed_at ? ` → cleared ${dateTime(x.closed_at)}` : " · open"}
              </span>
            </li>
          ))}
        </ul>
      </Section>
    </>
  );
}
