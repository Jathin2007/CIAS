"use client";

import { useEffect, useState } from "react";
import { useCan } from "@/components/auth";
import { Button, ErrorNote, PageHeader, Section } from "@/components/ui";
import { governance, type CostModel } from "@/lib/api";
import { bytes } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const PRICE_FIELDS: { key: keyof CostModel; label: string; hint: string; step?: number }[] = [
  { key: "s3_per_gb_month", label: "S3 storage, per GB-month", hint: "from your provider's pricing page, for your region and storage class" },
  { key: "sqs_per_million", label: "SQS, per million requests", hint: "standard queue requests" },
  { key: "sqs_free_per_month", label: "SQS free requests per month", hint: "your plan's monthly allowance, if any", step: 1 },
  { key: "cloud_vcpu_hour", label: "Cloud vCPU-hour (comparison)", hint: "only to compare with running the same work in the cloud" },
  { key: "electricity_per_kwh", label: "Electricity, per kWh", hint: "your tariff" },
  { key: "watts_per_busy_worker", label: "Watts per busy worker", hint: "your own estimate of extra draw while a worker encodes", step: 1 },
];
const input = "w-full border border-sand bg-surface px-2.5 py-1.5 font-mono text-[13px] outline-none focus:border-espresso disabled:opacity-60";

function CostModelForm() {
  const isAdmin = useCan("admin");
  const [m, setM] = useState<CostModel | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    governance.costModel().then(setM).catch((e) => setMsg({ ok: false, text: String(e.message ?? e) }));
  }, []);
  if (!m) return msg ? <ErrorNote>{msg.text}</ErrorNote> : null;
  const save = async () => {
    try {
      setM(await governance.saveCostModel(m));
      setMsg({ ok: true, text: "Saved. The Cost Estimator uses these prices from now on." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
    }
  };
  return (
    <Section
      title="Cost model"
      note="RenderGrid ships with no prices: they change and depend on your region and plan. Enter the ones you want the estimator to use. Empty fields simply produce no money figure."
    >
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <label className="block">
          <span className="eyebrow">Currency (ISO code)</span>
          <input className={input} maxLength={3} disabled={!isAdmin} value={m.currency} onChange={(e) => setM({ ...m, currency: e.target.value.toUpperCase() })} />
        </label>
        {PRICE_FIELDS.map((f) => (
          <label key={f.key} className="block">
            <span className="eyebrow">{f.label}</span>
            <input
              type="number"
              min={0}
              step={f.step ?? "any"}
              className={input}
              disabled={!isAdmin}
              placeholder="not set"
              value={m[f.key] == null ? "" : String(m[f.key])}
              onChange={(e) => setM({ ...m, [f.key]: e.target.value === "" ? null : Number(e.target.value) })}
            />
            <span className="mt-0.5 block text-[11.5px] text-muted">{f.hint}</span>
          </label>
        ))}
        <label className="block sm:col-span-2 lg:col-span-3">
          <span className="eyebrow">Where these prices came from, and when</span>
          <input className={`${input} font-sans`} maxLength={300} disabled={!isAdmin} value={m.source_note} onChange={(e) => setM({ ...m, source_note: e.target.value })} />
        </label>
      </div>
      <div className="mt-4 flex items-center gap-3">
        {isAdmin ? <Button onClick={save}>Save prices</Button> : <span className="text-[13px] text-muted">Only admins can change prices.</span>}
      </div>
      {msg && (msg.ok ? <p className="mt-2 font-mono text-[12px] text-sage">{msg.text}</p> : <ErrorNote>{msg.text}</ErrorNote>)}
    </Section>
  );
}

function show(k: string, v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "number" && k.endsWith("bytes")) return bytes(v);
  if (Array.isArray(v)) return v.join(" ");
  if (typeof v === "object") return Object.entries(v as Record<string, unknown>).map(([a, b]) => `${a} ${b}`).join(" · ");
  return String(v);
}

export default function SettingsPage() {
  const rt = usePoll(governance.runtime, 60000);
  const groups = rt.data ? Object.entries(rt.data).filter(([, v]) => v && typeof v === "object" && !Array.isArray(v)) : [];
  return (
    <>
      <PageHeader
        index="16 — Settings"
        title="What RenderGrid is running with"
        lede="Prices for the cost estimator are edited here by admins. Everything else is the effective configuration, read-only: it comes from .env and applies after a restart, so this page can never quietly change how the platform behaves."
      />
      <CostModelForm />
      <Section title="Runtime configuration" note={rt.data?.where_to_change}>
        {rt.error && <ErrorNote>{rt.error}</ErrorNote>}
        <div className="grid gap-x-10 gap-y-6 lg:grid-cols-2">
          {groups.map(([g, vals]) => (
            <div key={g}>
              <div className="eyebrow mb-1.5">{g}</div>
              <dl className="divide-y divide-line border-y border-line">
                {Object.entries(vals as Record<string, unknown>).map(([k, v]) => (
                  <div key={k} className="grid grid-cols-[1fr_auto] gap-4 py-1.5 text-[12.5px]">
                    <dt className="text-muted">{k.replaceAll("_", " ")}</dt>
                    <dd className="text-right font-mono">{show(k, v)}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </div>
        {rt.data && <p className="mt-4 font-mono text-[11px] text-muted">RenderGrid {rt.data.version}. Secrets, URLs and account identifiers are never shown here.</p>}
      </Section>
    </>
  );
}
