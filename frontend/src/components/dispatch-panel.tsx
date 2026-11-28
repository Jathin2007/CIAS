"use client";

import { useState } from "react";
import { dispatchApi, type QueueStats } from "@/lib/api";
import { dateTime, duration } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";
import { useCan } from "./auth";
import { Button, Empty, ErrorNote, Section } from "./ui";

function QueueCard({ q, label }: { q: QueueStats; label: string }) {
  return (
    <div className="border border-line bg-surface p-3">
      <div className="eyebrow mb-1">{label}</div>
      <div className="font-mono text-[12px]">{q.name}</div>
      <div className="mt-2 grid grid-cols-3 gap-2">
        {[
          ["Visible", q.visible],
          ["In flight", q.in_flight],
          ["Delayed", q.delayed],
        ].map(([k, v]) => (
          <div key={String(k)}>
            <div className="font-display text-[26px] leading-none tabular">{v}</div>
            <div className="font-mono text-[10.5px] text-muted">{k}</div>
          </div>
        ))}
      </div>
      <p className="mt-2 font-mono text-[10.5px] text-muted">
        visibility {q.visibility_timeout_s}s · retention {duration(q.retention_s)} · long poll {q.long_poll_s}s
        {q.max_receive_count ? ` · DLQ after ${q.max_receive_count} receives` : ""} · {q.encrypted ? "encrypted" : "not encrypted"}
      </p>
    </div>
  );
}

export function DispatchPanel() {
  const st = usePoll(dispatchApi.status, 10000); // server caches SQS stats for 15 s
  const sqs = st.data?.mode === "sqs";
  const isAdmin = useCan("admin");
  const dlq = usePoll(() => (sqs && isAdmin ? dispatchApi.dlq() : Promise.resolve({ messages: [] })), 20000, [sqs, isAdmin]);
  const [note, setNote] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const act = (fn: () => Promise<unknown>, done: (r: unknown) => string) => async () => {
    setErr(null);
    try {
      setNote(done(await fn()));
      st.refresh();
      dlq.refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };
  const days = Object.entries(st.data?.requests_per_day ?? {});
  const today = days.at(-1);
  const total = (d: Record<string, number>) => Object.values(d).reduce((a, b) => a + b, 0);

  return (
    <Section
      title="Dispatch"
      aside={<span className="eyebrow">{sqs ? "Amazon SQS (hybrid)" : "Local: Postgres + Redis"}</span>}
      note={
        sqs
          ? "Postgres still decides the order; a dispatcher sends only next-in-line tasks to SQS (no backlog, because SQS has no priority). Workers long-poll, extend visibility while busy, and delete the message when Postgres has recorded the outcome."
          : "Workers ask Postgres for the next task and Redis only wakes them. Set RG_QUEUE_MODE=sqs in .env for Amazon SQS."
      }
    >
      {st.error && <ErrorNote>{st.error}</ErrorNote>}
      {st.data?.error && <ErrorNote>SQS unavailable: {st.data.error}</ErrorNote>}
      {sqs && st.data?.queues && (
        <div className="grid gap-4 lg:grid-cols-2">
          <QueueCard q={st.data.queues.tasks} label="Task queue" />
          {st.data.queues.dlq && <QueueCard q={st.data.queues.dlq} label="Dead-letter queue" />}
        </div>
      )}
      {sqs && (
        <p className="mt-3 font-mono text-[11px] text-muted">
          {st.data?.dispatched_not_claimed ?? 0} dispatched, not yet claimed · SQS requests today:{" "}
          {today ? `${total(today[1])} (${Object.entries(today[1]).map(([k, v]) => `${k} ${v}`).join(", ")})` : "0"} ·{" "}
          {st.data?.free_tier_note}
        </p>
      )}

      {sqs && !isAdmin && <p className="mt-5 font-mono text-[11px] text-muted">Dead letters and SQS diagnostics are for admins.</p>}
      {sqs && isAdmin && (
        <div className="mt-5">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <span className="eyebrow mr-2">Dead letters</span>
            <Button variant="secondary" onClick={act(dispatchApi.roundTrip, (r) => {
              const x = r as { ok: boolean; send_ms?: number; receive_ms?: number; delete_ms?: number; error?: string };
              return x.ok ? `Round trip passed: send ${x.send_ms} ms · receive ${x.receive_ms} ms · delete ${x.delete_ms} ms` : `Round trip failed: ${x.error}`;
            })}>
              Run SQS round trip
            </Button>
            <Button variant="secondary" onClick={act(dispatchApi.poison, () => "Poison test message sent. Workers will fail to read it; after 3 receives SQS moves it here (≈ 15–30 s).")}>
              Send poison test message
            </Button>
          </div>
          {note && <p className="mb-2 text-[12.5px] text-muted">{note}</p>}
          {err && <ErrorNote>{err}</ErrorNote>}
          {dlq.data && dlq.data.messages.length > 0 ? (
            <table className="w-full text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Message</th>
                  <th className="py-2 font-normal">Body</th>
                  <th className="py-2 font-normal">Sent</th>
                  <th className="py-2" />
                </tr>
              </thead>
              <tbody>
                {dlq.data.messages.map((m) => (
                  <tr key={m.message_id} className="border-b border-line align-top">
                    <td className="py-2 font-mono text-[11.5px]">
                      {m.message_id.slice(0, 8)}…
                      <div className={m.valid_task ? "text-sage" : "text-terracotta"}>{m.valid_task ? "valid task" : "not a task (poison)"}</div>
                    </td>
                    <td className="max-w-[360px] break-all py-2 font-mono text-[11px] text-muted">{m.body}</td>
                    <td className="py-2 font-mono text-[11.5px] text-muted">{dateTime(m.sent_at)}</td>
                    <td className="py-2 text-right text-[12px]">
                      <button className="mr-3 text-terracotta hover:underline" onClick={act(() => dispatchApi.redrive(m.message_id), () => "Moved back to the task queue.")}>
                        Redrive
                      </button>
                      <button className="text-muted hover:text-ink" onClick={act(() => dispatchApi.remove(m.message_id), () => "Deleted from the DLQ.")}>
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty>{dlq.loading ? "Loading…" : "The dead-letter queue is empty."}</Empty>
          )}
        </div>
      )}

      {st.data && (
        <details className="mt-5">
          <summary className="cursor-pointer text-[12.5px] text-muted hover:text-ink">How local and SQS dispatch differ</summary>
          <table className="mt-2 w-full text-[12.5px]">
            <thead>
              <tr className="eyebrow border-b border-line text-left">
                <th className="py-2 font-normal">Aspect</th>
                <th className="py-2 font-normal">Local</th>
                <th className="py-2 font-normal">Amazon SQS</th>
              </tr>
            </thead>
            <tbody>
              {st.data.semantics.map((r) => (
                <tr key={r.aspect} className="border-b border-line align-top">
                  <td className="py-1.5 pr-3 text-muted">{r.aspect}</td>
                  <td className="py-1.5 pr-3">{r.local}</td>
                  <td className="py-1.5">{r.sqs}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </Section>
  );
}
