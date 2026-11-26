"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Overview } from "@/lib/api";

const MB = 1024 * 1024;

export function CompressionChart({ rows }: { rows: Overview["recent_completions"] }) {
  const data = rows.map((r) => ({
    job: r.job_id.slice(0, 6),
    input: +(r.input_bytes / MB).toFixed(2),
    output: r.output_bytes != null ? +(r.output_bytes / MB).toFixed(2) : 0,
  }));

  return (
    <div>
      <div className="mb-2 flex gap-4 font-mono text-[11px] text-muted">
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 bg-sand" aria-hidden /> Input
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 bg-terracotta" aria-hidden /> Output
        </span>
      </div>
      <div className="h-[220px]">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} barGap={2} margin={{ top: 4, right: 0, left: -18, bottom: 0 }}>
            <CartesianGrid vertical={false} stroke="#e4d9c9" />
            <XAxis dataKey="job" tickLine={false} axisLine={{ stroke: "#d9cdbd" }} tick={{ fontSize: 10.5, fill: "#6b6058", fontFamily: "var(--font-mono)" }} />
            <YAxis tickLine={false} axisLine={false} tick={{ fontSize: 10.5, fill: "#6b6058", fontFamily: "var(--font-mono)" }} />
            <Tooltip
              cursor={{ fill: "#d9cdbd", fillOpacity: 0.25 }}
              contentStyle={{ background: "#fcf9f2", border: "1px solid #d9cdbd", borderRadius: 0, fontSize: 12, fontFamily: "var(--font-mono)" }}
              formatter={(v, name) => [`${v} MB`, name === "input" ? "Input" : "Output"]}
              labelFormatter={(l) => `Job ${l}`}
            />
            <Bar dataKey="input" fill="#d9cdbd" maxBarSize={18} isAnimationActive={false} />
            <Bar dataKey="output" fill="#a54832" maxBarSize={18} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
