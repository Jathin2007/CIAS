"use client";

import Link from "next/link";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, LabelList, ResponsiveContainer, XAxis, YAxis } from "recharts";
import { useCan } from "@/components/auth";
import { Button, Empty, ErrorNote, PageHeader, Section } from "@/components/ui";
import { api, labApi, type BenchCell, type BenchRun, type CompressParams } from "@/lib/api";
import { bytes, dateTime, duration, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const CELLS: BenchCell[] = [
  { strategy: "single", workers: 1 },
  { strategy: "segmented", workers: 1 },
  { strategy: "segmented", workers: 2 },
  { strategy: "segmented", workers: 3 },
  { strategy: "single", workers: 2 },
  { strategy: "single", workers: 3 },
];
const key = (c: BenchCell) => `${c.strategy}×${c.workers}`;
const STATUS_TONE: Record<string, string> = {
  completed: "text-sage",
  running: "text-ochre",
  warming: "text-ochre",
  queued: "text-muted",
  waiting: "text-muted",
  failed: "text-terracotta",
  cancelled: "text-muted",
};
const sel = "border border-sand bg-surface px-2 py-1.5 font-mono text-[12.5px]";

function NewRun({ onStarted }: { onStarted: (id: string) => void }) {
  const media = usePoll(api.listMedia, 30000);
  const [name, setName] = useState("Single vs segmented");
  const [asset, setAsset] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set(CELLS.slice(0, 4).map(key)));
  const [repeats, setRepeats] = useState(1);
  const [seg, setSeg] = useState(6);
  const [params, setParams] = useState<CompressParams>({ crf: 28, preset: "veryfast", max_height: 720, audio_bitrate_k: 96 });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const usable = (media.data ?? []).filter((m) => m.duration_s && m.duration_s <= 120);
  const matrix = CELLS.filter((c) => picked.has(key(c)));
  const trials = matrix.length * repeats;

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await labApi.startBenchmark({ name, input_asset_id: asset, params, segment_seconds: seg, matrix, repeats });
      onStarted(r.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      title="New benchmark"
      note="Admins only. Each trial pins the pool to its worker count, waits until the cluster is idle, runs one ordinary job and records what happened. Your worker policy is restored afterwards."
    >
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="space-y-3">
          <label className="block">
            <span className="eyebrow">Name</span>
            <input className={`${sel} mt-1 w-full font-sans`} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="block">
            <span className="eyebrow">Input (120 s or shorter)</span>
            <select className={`${sel} mt-1 w-full`} value={asset} onChange={(e) => setAsset(e.target.value)}>
              <option value="">choose a file…</option>
              {usable.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.original_filename} · {duration(m.duration_s)} · {m.height}p
                </option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap gap-3">
            <label>
              <span className="eyebrow block">Preset</span>
              <select className={sel} value={params.preset} onChange={(e) => setParams({ ...params, preset: e.target.value as CompressParams["preset"] })}>
                {["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"].map((p) => (
                  <option key={p}>{p}</option>
                ))}
              </select>
            </label>
            <label>
              <span className="eyebrow block">Max height</span>
              <select
                className={sel}
                value={params.max_height ?? ""}
                onChange={(e) => setParams({ ...params, max_height: (e.target.value ? Number(e.target.value) : null) as CompressParams["max_height"] })}
              >
                <option value="">source</option>
                {[240, 360, 480, 720, 1080].map((h) => (
                  <option key={h}>{h}</option>
                ))}
              </select>
            </label>
            <label>
              <span className="eyebrow block">CRF</span>
              <input type="number" min={18} max={36} className={`${sel} w-16`} value={params.crf} onChange={(e) => setParams({ ...params, crf: Number(e.target.value) })} />
            </label>
            <label>
              <span className="eyebrow block">Segment s</span>
              <input type="number" min={2} max={30} className={`${sel} w-16`} value={seg} onChange={(e) => setSeg(Number(e.target.value))} />
            </label>
            <label>
              <span className="eyebrow block">Repeats</span>
              <select className={sel} value={repeats} onChange={(e) => setRepeats(Number(e.target.value))}>
                {[1, 2, 3].map((n) => (
                  <option key={n}>{n}</option>
                ))}
              </select>
            </label>
          </div>
        </div>
        <div>
          <span className="eyebrow">Configurations (strategy × pinned workers)</span>
          <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-3">
            {CELLS.map((c) => (
              <label key={key(c)} className="flex items-center gap-2 border border-line bg-surface px-2.5 py-1.5 font-mono text-[12.5px]">
                <input
                  type="checkbox"
                  className="accent-terracotta"
                  checked={picked.has(key(c))}
                  onChange={(e) => {
                    const n = new Set(picked);
                    if (e.target.checked) n.add(key(c));
                    else n.delete(key(c));
                    setPicked(n);
                  }}
                />
                {c.strategy} × {c.workers}
              </label>
            ))}
          </div>
          <p className="mt-3 font-mono text-[11px] leading-relaxed text-muted">
            {trials} trial{trials === 1 ? "" : "s"}, run one at a time; repeats are interleaved so drift affects every configuration. Speed-up is measured
            against single × 1 when it is included. Single-pass jobs cannot use more than one worker — including them shows that, measured.
          </p>
          <div className="mt-3">
            <Button onClick={start} disabled={busy || !asset || !matrix.length || trials > 12}>
              {busy ? "Starting…" : `Start ${trials} trial${trials === 1 ? "" : "s"}`}
            </Button>
          </div>
        </div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Section>
  );
}

function Results({ id }: { id: string }) {
  const isAdmin = useCan("admin");
  const run = usePoll(() => labApi.benchmark(id), 3000, [id]);
  const r = run.data;
  if (run.error) return <ErrorNote>{run.error}</ErrorNote>;
  if (!r) return <Empty>Loading…</Empty>;
  const chart = r.summary.map((s) => ({ name: `${s.strategy} × ${s.workers}`, wall: s.wall_s_median, label: `${s.wall_s_median.toFixed(1)} s · ${s.speedup.toFixed(2)}×`, base: s.baseline }));
  const active = r.status === "queued" || r.status === "running";

  return (
    <Section
      title={r.name}
      note={`${r.input_name} · ${r.config.params.preset}, CRF ${r.config.params.crf}, ${r.config.params.max_height ?? "source"}p, ${r.config.segment_seconds} s segments · ${r.trials_done}/${r.trials_total} trials`}
      aside={
        <div className="flex gap-2">
          <a className="border border-sand bg-surface px-3 py-1.5 text-[12.5px] hover:border-muted/60" href={labApi.exportUrl(r.id, "csv")}>
            CSV
          </a>
          <a className="border border-sand bg-surface px-3 py-1.5 text-[12.5px] hover:border-muted/60" href={labApi.exportUrl(r.id, "html")}>
            HTML report
          </a>
          {active && isAdmin && (
            <Button variant="danger" onClick={() => labApi.cancelBenchmark(r.id).then(run.refresh)}>
              Cancel
            </Button>
          )}
        </div>
      }
    >
      {r.current && (
        <p className="mb-4 border-l-2 border-ochre bg-surface px-3 py-2 font-mono text-[12px]">
          Trial {r.current.seq + 1}: {r.current.strategy} × {r.current.workers} — {r.current.status}. {r.current.note}
          {r.current.job_id && (
            <>
              {" "}
              <Link className="text-terracotta hover:underline" href={`/jobs/${r.current.job_id}`}>
                job {shortId(r.current.job_id)}
              </Link>
            </>
          )}
        </p>
      )}
      {r.error && <ErrorNote>{r.error}</ErrorNote>}
      {chart.length > 0 && (
        <div className="mb-5 h-[220px]">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chart} layout="vertical" margin={{ top: 0, right: 120, left: 20, bottom: 0 }}>
              <CartesianGrid horizontal={false} stroke="#e4d9c9" />
              <XAxis type="number" unit=" s" tickLine={false} axisLine={{ stroke: "#d9cdbd" }} tick={{ fontSize: 10.5, fill: "#6b6058", fontFamily: "var(--font-mono)" }} />
              <YAxis type="category" dataKey="name" width={110} tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: "#28231f", fontFamily: "var(--font-mono)" }} />
              <Bar dataKey="wall" isAnimationActive={false} barSize={18}>
                {chart.map((c) => (
                  <Cell key={c.name} fill={c.base ? "#53694E" : "#A54832"} />
                ))}
                <LabelList dataKey="label" position="right" style={{ fontSize: 11, fill: "#28231f", fontFamily: "var(--font-mono)" }} />
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
      {r.summary.length > 0 && (
        <div className="mb-6 overflow-x-auto">
          <table className="w-full min-w-[680px] text-[13px]">
            <thead>
              <tr className="eyebrow border-b border-line text-left">
                <th className="py-2 font-normal">Configuration</th>
                <th className="py-2 text-right font-normal">Median wall</th>
                <th className="py-2 text-right font-normal">Range</th>
                <th className="py-2 text-right font-normal">Frames/s</th>
                <th className="py-2 text-right font-normal">Speed-up</th>
                <th className="py-2 text-right font-normal">Workers used</th>
                <th className="py-2 text-right font-normal">Output</th>
              </tr>
            </thead>
            <tbody>
              {r.summary.map((s) => (
                <tr key={`${s.strategy}${s.workers}`} className="border-b border-line font-mono text-[12.5px]">
                  <td className="py-2">
                    {s.strategy} × {s.workers}
                    {s.baseline && <span className="text-sage"> baseline</span>}
                  </td>
                  <td className="py-2 text-right tabular">{s.wall_s_median.toFixed(2)} s</td>
                  <td className="py-2 text-right tabular text-muted">{s.trials > 1 ? `${s.wall_s_min.toFixed(1)}–${s.wall_s_max.toFixed(1)}` : "—"}</td>
                  <td className="py-2 text-right tabular">{s.fps ?? "—"}</td>
                  <td className="py-2 text-right tabular">{s.speedup.toFixed(2)}×</td>
                  <td className="py-2 text-right tabular">{s.workers_used ?? "—"}</td>
                  <td className="py-2 text-right">{bytes(s.output_bytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="eyebrow mb-2">Every trial</div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[820px] text-[12.5px]">
          <thead>
            <tr className="eyebrow border-b border-line text-left">
              <th className="py-1.5 font-normal">#</th>
              <th className="py-1.5 font-normal">Configuration</th>
              <th className="py-1.5 font-normal">Status</th>
              <th className="py-1.5 text-right font-normal">Wall</th>
              <th className="py-1.5 text-right font-normal">Queue wait</th>
              <th className="py-1.5 text-right font-normal">Frames</th>
              <th className="py-1.5 text-right font-normal">VM CPU</th>
              <th className="py-1.5 font-normal">Job / note</th>
            </tr>
          </thead>
          <tbody>
            {r.trials?.map((t) => (
              <tr key={t.seq} className="border-b border-line font-mono">
                <td className="py-1.5 text-muted">{t.seq + 1}</td>
                <td className="py-1.5">
                  {t.strategy} × {t.workers}
                  {r.config.repeats > 1 && <span className="text-muted"> · r{t.repeat}</span>}
                </td>
                <td className={`py-1.5 ${STATUS_TONE[t.status]}`}>{t.status}</td>
                <td className="py-1.5 text-right tabular">{t.wall_s != null ? `${t.wall_s.toFixed(2)} s` : "—"}</td>
                <td className="py-1.5 text-right tabular">{t.queue_wait_s != null ? `${t.queue_wait_s.toFixed(2)} s` : "—"}</td>
                <td className="py-1.5 text-right tabular">{t.frames ?? "—"}</td>
                <td className="py-1.5 text-right tabular">{t.vm_cpu_avg != null ? `${t.vm_cpu_avg}%` : "—"}</td>
                <td className="max-w-[280px] truncate py-1.5 text-muted" title={t.note}>
                  {t.job_id && (
                    <Link href={`/jobs/${t.job_id}`} className="mr-2 text-ink hover:text-terracotta">
                      {shortId(t.job_id)}
                    </Link>
                  )}
                  {t.note}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {Object.keys(r.environment).length > 0 && (
        <p className="mt-4 font-mono text-[11px] leading-relaxed text-muted">
          Environment: {Object.entries(r.environment).map(([k, v]) => `${k}=${k.endsWith("bytes") && typeof v === "number" ? bytes(v) : v}`).join(" · ")}
        </p>
      )}
    </Section>
  );
}

export default function BenchmarksPage() {
  const isAdmin = useCan("admin");
  const runs = usePoll(labApi.benchmarks, 5000);
  const [open, setOpen] = useState<string | null>(null);
  const selected = open ?? runs.data?.[0]?.id ?? null;

  return (
    <>
      <PageHeader
        index="12 — Benchmark Lab"
        title="Measured, not claimed"
        lede="Run the same video through single-pass and segmented encoding on a pinned number of workers. Every number comes from job timestamps, verified outputs and the controller's own metrics, and can be exported as CSV or a self-contained HTML report."
      />
      {isAdmin && <NewRun onStarted={(id) => (setOpen(id), runs.refresh())} />}
      {runs.error && <ErrorNote>{runs.error}</ErrorNote>}
      <Section title="Runs">
        {runs.data && runs.data.length === 0 && <Empty>No benchmarks yet.</Empty>}
        <ul className="divide-y divide-line border-y border-line">
          {runs.data?.map((r: BenchRun) => (
            <li key={r.id}>
              <button
                className={`flex w-full flex-wrap items-baseline gap-x-4 px-2 py-2 text-left text-[13px] hover:bg-surface ${selected === r.id ? "bg-surface" : ""}`}
                onClick={() => setOpen(r.id)}
              >
                <span className="font-medium">{r.name}</span>
                <span className={`font-mono text-[12px] ${STATUS_TONE[r.status]}`}>{r.status}</span>
                <span className="font-mono text-[12px] text-muted">
                  {r.trials_done}/{r.trials_total} trials · {r.input_name} · {dateTime(r.created_at)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </Section>
      {selected && <Results id={selected} />}
    </>
  );
}
