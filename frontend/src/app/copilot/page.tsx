"use client";

import { Check, ChevronDown, Send, Square, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button, Empty, ErrorNote, PageHeader, Section } from "@/components/ui";
import { ai, type AIModel, type ProposedAction } from "@/lib/api";
import { bytes } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

interface Turn {
  role: "user" | "assistant";
  content: string;
  meta?: string;
  error?: string;
  unverified?: string[];
  claimsAction?: boolean;
  actions?: ProposedAction[];
  rejected?: { why: string }[];
}

const SUGGESTIONS = [
  "Explain the current infrastructure health.",
  "Summarise the active jobs.",
  "Why did the most recent job fail?",
  "What settings would you recommend for a 1080p video using minimum resources?",
  "Set the maximum number of workers to 2.",
];

const MODEL_TONE: Record<AIModel["status"], string> = {
  enabled: "text-sage",
  disabled: "text-ochre",
  excluded: "text-terracotta",
  "not approved": "text-muted",
};

function ActionCard({ a, onDecided }: { a: ProposedAction; onDecided: (a: ProposedAction) => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const decide = async (approve: boolean) => {
    setBusy(true);
    setErr(null);
    try {
      onDecided({ ...a, ...(approve ? await ai.approve(a.id) : await ai.reject(a.id)) });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const decided = a.status && a.status !== "proposed";
  return (
    <div className="mt-3 border border-sand bg-surface p-3">
      <div className="eyebrow mb-1">Proposed change · needs your approval</div>
      <p className="text-[13.5px] font-medium">{a.summary}</p>
      {a.reason && <p className="mt-0.5 text-[12px] text-muted">Model's reason: {a.reason}</p>}
      {decided ? (
        <p className={`mt-2 font-mono text-[12px] ${a.status === "executed" ? "text-sage" : a.status === "failed" ? "text-terracotta" : "text-muted"}`}>
          {a.status}
          {a.result ? ` — ${a.result}` : ""}
        </p>
      ) : (
        <div className="mt-2 flex gap-2">
          <Button disabled={busy} onClick={() => decide(true)}>
            <Check size={13} aria-hidden /> Approve
          </Button>
          <Button variant="secondary" disabled={busy} onClick={() => decide(false)}>
            <X size={13} aria-hidden /> Reject
          </Button>
        </div>
      )}
      {err && <ErrorNote>{err}</ErrorNote>}
    </div>
  );
}

export default function CopilotPage() {
  const status = usePoll(ai.status, 10000);
  const models = usePoll(ai.models, 15000);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [ctx, setCtx] = useState<Record<string, unknown> | null>(null);
  const abort = useRef<AbortController | null>(null);
  const end = useRef<HTMLDivElement>(null);

  // Braces matter: scrollIntoView() returns a Promise in current Chromium; returned from an effect,
  // React treats it as a cleanup function and crashes when the page is left ("i is not a function").
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [turns]);

  async function ask(q: string) {
    if (!q.trim() || busy) return;
    const history = turns.filter((t) => !t.error).map(({ role, content }) => ({ role, content }));
    setTurns((t) => [...t, { role: "user", content: q }, { role: "assistant", content: "" }]);
    setInput("");
    setBusy(true);
    abort.current = new AbortController();
    const patch = (f: (t: Turn) => Turn) => setTurns((all) => [...all.slice(0, -1), f(all[all.length - 1])]);
    await ai.chat(
      q,
      history,
      (e) => {
        if (e.type === "token") patch((t) => ({ ...t, content: t.content + e.text }));
        else if (e.type === "actions") patch((t) => ({ ...t, actions: e.actions, rejected: e.rejected }));
        else if (e.type === "error") patch((t) => ({ ...t, error: e.message }));
        else if (e.type === "done")
          patch((t) => ({
            ...t,
            unverified: e.unverified_numbers,
            claimsAction: e.claims_action,
            meta: `${e.latency_ms != null ? (e.latency_ms / 1000).toFixed(1) + " s" : ""}${e.load_ms ? ` (incl. ${(e.load_ms / 1000).toFixed(1)} s model load)` : ""} · ${e.eval_count ?? "?"} tokens · context ${(e.context_bytes / 1024).toFixed(1)} KB`,
          }));
      },
      abort.current.signal,
    ).catch((err) => patch((t) => ({ ...t, error: err instanceof DOMException ? "Stopped." : String(err) })));
    setBusy(false);
    status.refresh();
  }

  const s = status.data;
  const lat = s?.latency.by_kind.chat;

  return (
    <>
      <PageHeader
        index="07 — AI Copilot"
        title="Ask the infrastructure"
        lede="Answers come from a local model (Ollama on this Mac) given only real RenderGrid data. It cannot change anything by itself: when you ask for a change it proposes one, the backend validates it, and nothing happens until you approve."
      />
      {s && !s.reachable && (
        <ErrorNote>Ollama is not reachable on the host. The Copilot is offline; every other part of RenderGrid keeps working.</ErrorNote>
      )}

      <div className="grid gap-x-12 lg:grid-cols-[1.6fr_1fr]">
        <Section title="Conversation">
          <div className="min-h-[320px] border border-line bg-surface/60 p-4">
            {turns.length === 0 ? (
              <div className="space-y-2">
                <p className="text-[13px] text-muted">Try one of these:</p>
                {SUGGESTIONS.map((q) => (
                  <button key={q} onClick={() => ask(q)} disabled={busy} className="block text-left text-[13.5px] text-espresso underline decoration-sand underline-offset-4 hover:text-terracotta">
                    {q}
                  </button>
                ))}
              </div>
            ) : (
              <ol className="space-y-5">
                {turns.map((t, i) => (
                  <li key={i}>
                    <div className="eyebrow mb-1">{t.role === "user" ? "You" : `Copilot · ${s?.model ?? "local model"}`}</div>
                    <div className={`whitespace-pre-wrap text-[14px] leading-relaxed ${t.role === "user" ? "text-ink" : "text-ink/90"}`}>
                      {t.content || (t.role === "assistant" && busy && i === turns.length - 1 && !t.error ? <span className="text-muted">Thinking…</span> : null)}
                    </div>
                    {t.error && <ErrorNote>{t.error}</ErrorNote>}
                    {t.claimsAction && (
                      <p className="mt-2 border-l-2 border-ochre pl-2 text-[12px] text-ochre">
                        The model worded this as if it made a change. It cannot: nothing has changed. Any change appears below as a proposal for you to approve.
                      </p>
                    )}
                    {t.unverified && t.unverified.length > 0 && (
                      <p className="mt-2 border-l-2 border-ochre pl-2 text-[12px] text-ochre">
                        Not found in the data the model was given: {t.unverified.join(", ")}. Treat these figures as unreliable.
                      </p>
                    )}
                    {t.actions?.map((a) => (
                      <ActionCard
                        key={a.id}
                        a={a}
                        onDecided={(na) => setTurns((all) => all.map((x) => (x === t ? { ...x, actions: x.actions?.map((y) => (y.id === na.id ? na : y)) } : x)))}
                      />
                    ))}
                    {t.rejected && t.rejected.length > 0 && (
                      <p className="mt-2 font-mono text-[11px] text-muted">
                        Discarded by validation: {t.rejected.map((r) => r.why).join("; ")}
                      </p>
                    )}
                    {t.meta && <p className="mt-1 font-mono text-[10.5px] text-muted">{t.meta}</p>}
                  </li>
                ))}
              </ol>
            )}
            <div ref={end} />
          </div>
          <form
            className="mt-3 flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              ask(input);
            }}
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              maxLength={1000}
              placeholder="Ask about workers, jobs, failures, settings…"
              className="min-w-0 flex-1 border border-sand bg-surface px-3 py-2 text-[14px]"
              aria-label="Question"
            />
            {busy ? (
              <Button variant="secondary" onClick={() => abort.current?.abort()}>
                <Square size={12} aria-hidden /> Stop
              </Button>
            ) : (
              <Button type="submit" disabled={!input.trim()}>
                <Send size={13} aria-hidden /> Ask
              </Button>
            )}
          </form>
          <details className="mt-4" onToggle={(e) => (e.currentTarget.open ? ai.context().then(setCtx).catch(() => setCtx(null)) : null)}>
            <summary className="flex cursor-pointer items-center gap-1 text-[12.5px] text-muted hover:text-ink">
              <ChevronDown size={13} aria-hidden /> Exactly what the model is given
            </summary>
            <pre className="mt-2 max-h-80 overflow-auto bg-espresso p-3 font-mono text-[11px] leading-relaxed text-sand">
              {ctx ? JSON.stringify(ctx, null, 2) : "Loading…"}
            </pre>
          </details>
        </Section>

        <div>
          <Section title="Local model">
            {s ? (
              <table className="w-full text-[13px]">
                <tbody>
                  {[
                    ["Status", <span key="s" className={s.reachable ? "text-sage" : "text-terracotta"}>{s.reachable ? "Online" : "Offline"}</span>],
                    ["Model", s.model],
                    ["Loaded in memory", s.model_loaded ? "yes" : "no (loads on first request)"],
                    ["Context window", `${s.num_ctx} tokens`],
                    ["Keep-alive", s.keep_alive],
                    ["Concurrency", `${s.max_concurrent} request at a time`],
                    ["Chat latency (24 h)", lat ? `median ${(lat.median_ms! / 1000).toFixed(1)} s · ${lat.calls} calls` : "no calls yet"],
                    ["Failures (24 h)", Object.entries(s.latency.not_ok).map(([k, v]) => `${v} ${k}`).join(", ") || "none"],
                  ].map(([k, v]) => (
                    <tr key={String(k)} className="border-b border-line">
                      <td className="py-1.5 pr-3 text-muted">{k}</td>
                      <td className="py-1.5 text-right font-mono text-[12px]">{v}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <Empty>Loading…</Empty>
            )}
          </Section>

          <Section title="Installed models" note="RenderGrid never downloads, replaces or deletes models.">
            {models.data && models.data.models.length > 0 ? (
              <ul className="space-y-3 text-[13px]">
                {models.data.models.map((m) => (
                  <li key={m.name} className="border-b border-line pb-3">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="font-mono text-[12.5px]">{m.name}</span>
                      <span className={`font-mono text-[11px] ${MODEL_TONE[m.status]}`}>{m.status}</span>
                    </div>
                    <p className="mt-0.5 text-[12px] text-muted">{m.note}</p>
                    <div className="mt-1 flex items-center justify-between font-mono text-[11px] text-muted">
                      <span>
                        {bytes(m.size_bytes)} on disk{m.loaded ? ` · loaded (${bytes(m.loaded_bytes)})` : ""}
                      </span>
                      {m.loaded && (
                        <button className="text-terracotta hover:underline" onClick={() => ai.unload(m.name).then(() => models.refresh())}>
                          Unload now
                        </button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>{models.data && !models.data.reachable ? "Ollama unreachable." : "Loading…"}</Empty>
            )}
          </Section>
        </div>
      </div>
    </>
  );
}
