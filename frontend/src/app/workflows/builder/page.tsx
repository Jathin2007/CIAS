"use client";

import {
  addEdge,
  Background,
  Controls,
  Handle,
  Position,
  ReactFlow,
  useEdgesState,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Play, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useCan } from "@/components/auth";
import { Button, ErrorNote, PageHeader, Section } from "@/components/ui";
import { defaultParams, OpParams, type OpKind } from "@/components/op-params";
import { BUILDER_IMPORT, OP_LABEL, params as describe, PlanView } from "@/components/workflow-plan";
import { api, SPEECH_LANGUAGES, workflows, type JobType, type Media, type Mode, type WorkflowIn, type WorkflowPlan } from "@/lib/api";
import { duration } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

type StepData = { op: JobType; params: Record<string, unknown>; errors?: string[] };
type SourceData = { label: string };
type StepNode = Node<StepData, "step">;
type SourceNode = Node<SourceData, "source">;
type AnyNode = StepNode | SourceNode;

const MAX_STEPS = 6;
const DRAFT_KEY = "rg:builder:draft";
const OUTPUT: Record<JobType, "video" | "audio" | "image" | "text" | "stream" | "report"> = {
  compress: "video",
  trim: "video",
  extract_audio: "audio",
  thumbnail: "image",
  transcribe: "text",
  subtitles: "video",
  convert: "video",
  watermark: "video",
  hls: "stream",
  quality: "report",
  scenes: "report",
  highlights: "report",
  short: "video",
};
const OPS: JobType[] = ["compress", "trim", "extract_audio", "thumbnail", "transcribe", "subtitles", "convert", "watermark", "hls", "short", "scenes", "highlights"];

function defaults(op: JobType, media?: Media): Record<string, unknown> {
  switch (op) {
    case "compress":
      return { crf: 28, preset: "veryfast", max_height: 720, audio_bitrate_k: 96 };
    case "trim":
      return { start_s: 0, end_s: Math.min(10, Math.floor(media?.duration_s ?? 10)) || 1 };
    case "extract_audio":
      return { format: "m4a", bitrate_k: 128 };
    case "thumbnail":
      return { at_s: 1, width: 640 };
    case "transcribe":
      return { language: "auto" };
    case "subtitles":
      return { language: "auto", font_size: 20, crf: 23 };
    default:
      return defaultParams(op as OpKind, media?.duration_s ?? 10);
  }
}

function SourceView({ data }: NodeProps<SourceNode>) {
  return (
    <div className="min-w-[180px] border border-espresso bg-espresso px-3 py-2 text-surface">
      <div className="font-mono text-[10px] uppercase tracking-wider opacity-70">source</div>
      <div className="max-w-[220px] truncate text-[13px]">{data.label}</div>
      <Handle type="source" position={Position.Right} className="!h-2.5 !w-2.5 !rounded-none !border-0 !bg-terracotta" />
    </div>
  );
}

function StepView({ id, data, selected }: NodeProps<StepNode>) {
  const bad = data.errors && data.errors.length > 0;
  return (
    <div className={`min-w-[190px] max-w-[240px] border bg-surface px-3 py-2 ${bad ? "border-terracotta" : selected ? "border-espresso" : "border-sand"}`}>
      <Handle type="target" position={Position.Left} className="!h-2.5 !w-2.5 !rounded-none !border-0 !bg-espresso" />
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[13px] font-medium">{OP_LABEL[data.op]}</span>
        <span className="font-mono text-[10.5px] text-muted">{id}</span>
      </div>
      <div className="mt-0.5 font-mono text-[10.5px] leading-snug text-muted">{describe(data.params)}</div>
      <div className="mt-1 font-mono text-[10px] text-sage">→ {OUTPUT[data.op]}</div>
      {bad && <div className="mt-1 text-[11px] leading-snug text-terracotta">{data.errors![0]}</div>}
      {/* Images and audio cannot feed another operation; only video steps get an output handle. */}
      {OUTPUT[data.op] === "video" && <Handle type="source" position={Position.Right} className="!h-2.5 !w-2.5 !rounded-none !border-0 !bg-terracotta" />}
    </div>
  );
}

const nodeTypes = { source: SourceView, step: StepView };

/** Keep every step in view as steps are added or removed (rendered inside <ReactFlow>). */
function AutoFit({ count }: { count: number }) {
  const { fitView } = useReactFlow();
  const measured = useNodesInitialized(); // fit only once React Flow knows each node's size
  useEffect(() => {
    if (!measured) return;
    const id = requestAnimationFrame(() => fitView({ padding: 0.2, maxZoom: 1, duration: 200 }));
    return () => cancelAnimationFrame(id);
  }, [count, measured, fitView]);
  return null;
}
const field = "w-full border border-sand bg-bg px-2 py-1 font-mono text-[12.5px]";

function ParamEditor({ node, media, onChange }: { node: StepNode; media?: Media; onChange: (p: Record<string, unknown>) => void }) {
  const p = node.data.params;
  const set = (k: string, v: unknown) => onChange({ ...p, [k]: v });
  const num = (k: string, min: number, max: number, step = 1) => (
    <input type="number" className={field} min={min} max={max} step={step} value={Number(p[k] ?? 0)} onChange={(e) => set(k, Number(e.target.value))} />
  );
  const choose = (k: string, opts: (string | number | null)[], label = (o: string | number | null) => String(o ?? "source")) => (
    <select className={field} value={String(p[k] ?? "")} onChange={(e) => set(k, e.target.value === "" ? null : isNaN(Number(e.target.value)) ? e.target.value : Number(e.target.value))}>
      {opts.map((o) => (
        <option key={String(o)} value={o == null ? "" : String(o)}>
          {label(o)}
        </option>
      ))}
    </select>
  );
  const row = (label: string, input: React.ReactNode) => (
    <label className="block">
      <span className="eyebrow">{label}</span>
      {input}
    </label>
  );
  const dur = media?.duration_s ?? 86400;
  switch (node.data.op) {
    case "compress":
      return (
        <div className="grid grid-cols-2 gap-2">
          {row("CRF (18–36)", num("crf", 18, 36))}
          {row("Preset", choose("preset", ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]))}
          {row("Max height", choose("max_height", [null, 240, 360, 480, 720, 1080]))}
          {row("Audio kbit/s", choose("audio_bitrate_k", [64, 96, 128, 160]))}
        </div>
      );
    case "trim":
      return (
        <div className="grid grid-cols-2 gap-2">
          {row("Start s", num("start_s", 0, dur, 0.1))}
          {row("End s", num("end_s", 0.5, dur, 0.1))}
        </div>
      );
    case "extract_audio":
      return (
        <div className="grid grid-cols-2 gap-2">
          {row("Format", choose("format", ["m4a", "mp3"]))}
          {row("kbit/s", choose("bitrate_k", [64, 96, 128, 160, 192]))}
        </div>
      );
    case "thumbnail":
      return (
        <div className="grid grid-cols-2 gap-2">
          {row("At s", num("at_s", 0, dur, 0.1))}
          {row("Width", choose("width", [320, 640, 1280]))}
        </div>
      );
    case "transcribe":
      return <div className="grid grid-cols-2 gap-2">{row("Language", choose("language", [...SPEECH_LANGUAGES]))}</div>;
    case "subtitles":
      return (
        <div className="grid grid-cols-2 gap-2">
          {row("Language", choose("language", [...SPEECH_LANGUAGES]))}
          {row("Font size", choose("font_size", [16, 20, 24, 28]))}
          {row("CRF (18–36)", num("crf", 18, 36))}
        </div>
      );
    default:
      return (
        <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
          <OpParams op={node.data.op as OpKind} params={p} onChange={onChange} duration={dur === 86400 ? 0 : dur} />
        </div>
      );
  }
}

/** Steps with depth-based positions, for workflows imported from the Copilot or the saved draft. */
function layout(wf: WorkflowIn, sourceLabel: string): { nodes: AnyNode[]; edges: Edge[] } {
  const depth: Record<string, number> = { source: 0 };
  const byId = Object.fromEntries(wf.steps.map((s) => [s.id, s]));
  const d = (id: string, seen = new Set<string>()): number => {
    if (id in depth) return depth[id];
    if (seen.has(id) || !byId[id]) return 1;
    seen.add(id);
    return (depth[id] = d(byId[id].input, seen) + 1);
  };
  const rows: Record<number, number> = {};
  const nodes: AnyNode[] = [{ id: "source", type: "source", position: { x: 0, y: 80 }, data: { label: sourceLabel }, deletable: false }];
  for (const s of wf.steps) {
    if (s.op === "unsupported") continue;
    const k = d(s.id);
    const r = (rows[k] = (rows[k] ?? -1) + 1);
    nodes.push({ id: s.id, type: "step", position: { x: k * 280, y: r * 130 }, data: { op: s.op, params: s.params } });
  }
  const ids = new Set(nodes.map((n) => n.id));
  const edges = wf.steps
    .filter((s) => ids.has(s.id) && ids.has(s.input))
    .map((s) => ({ id: `${s.input}->${s.id}`, source: s.input, target: s.id }));
  return { nodes, edges };
}

export default function BuilderPage() {
  const canRun = useCan("operator");
  const library = usePoll(api.listMedia, 30000);
  const [assetId, setAssetId] = useState("");
  const [name, setName] = useState("My workflow");
  const [mode, setMode] = useState<Mode>("balanced");
  const [nodes, setNodes, onNodesChange] = useNodesState<AnyNode>([
    { id: "source", type: "source", position: { x: 0, y: 80 }, data: { label: "source file" }, deletable: false },
  ]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [plan, setPlan] = useState<WorkflowPlan | null>(null);
  const [checkedFor, setCheckedFor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const media = library.data?.find((m) => m.id === assetId);

  // Restore: a draft handed over from the Workflows page wins over the saved local draft.
  useEffect(() => {
    let wf: WorkflowIn | null = null;
    let asset = "";
    try {
      const handed = sessionStorage.getItem(BUILDER_IMPORT);
      if (handed) {
        sessionStorage.removeItem(BUILDER_IMPORT);
        const j = JSON.parse(handed);
        wf = j.workflow;
        asset = j.asset ?? "";
      } else {
        const saved = localStorage.getItem(DRAFT_KEY);
        if (saved) {
          const j = JSON.parse(saved);
          wf = j.workflow;
          asset = j.asset ?? "";
        }
      }
    } catch {
      /* storage unavailable or corrupt: start empty */
    }
    if (wf?.steps?.length) {
      const g = layout(wf, "source file");
      setNodes(g.nodes);
      setEdges(g.edges);
      setName(wf.name || "My workflow");
      setMode(wf.mode || "balanced");
    }
    if (asset) setAssetId(asset);
    setLoaded(true);
  }, [setNodes, setEdges]);

  useEffect(() => {
    if (!assetId && library.data?.length) setAssetId(library.data[0].id);
  }, [library.data, assetId]);

  useEffect(() => {
    const label = media ? `${media.original_filename} · ${duration(media.duration_s)}` : "source file";
    setNodes((ns) => ns.map((n): AnyNode => (n.type === "source" ? { ...n, data: { label } } : n)));
  }, [media, setNodes]);

  const steps = nodes.filter((n): n is StepNode => n.type === "step");

  const workflow: WorkflowIn = useMemo(
    () => ({
      name: name.trim() || "Workflow",
      mode,
      steps: steps.map((n) => ({ id: n.id, op: n.data.op, input: edges.find((e) => e.target === n.id)?.source ?? "", params: n.data.params })),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [name, mode, JSON.stringify(steps.map((n) => [n.id, n.data.op, n.data.params])), JSON.stringify(edges.map((e) => [e.source, e.target]))],
  );
  const signature = JSON.stringify([workflow, assetId]);
  const stale = checkedFor !== signature;
  const unconnected = workflow.steps.filter((s) => !s.input).map((s) => s.id);

  // Save the draft locally (a convenience only; nothing here is authoritative).
  useEffect(() => {
    if (!loaded) return;
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify({ workflow, asset: assetId }));
    } catch {
      /* ignore */
    }
  }, [workflow, assetId, loaded]);

  // Show the backend's per-step errors on the nodes they belong to.
  useEffect(() => {
    const errs: Record<string, string[]> = {};
    if (plan && !stale) for (const e of plan.validation.errors) if (e.step) (errs[e.step] ??= []).push(e.message);
    for (const id of unconnected) (errs[id] ??= []).unshift("Connect an input");
    setNodes((ns) =>
      ns.map((n) => {
        if (n.type !== "step") return n;
        const next = errs[n.id] ?? [];
        const cur = (n.data as StepData).errors ?? [];
        return JSON.stringify(next) === JSON.stringify(cur) ? n : { ...n, data: { ...(n.data as StepData), errors: next } };
      }),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [plan, stale, unconnected.join(","), setNodes]);

  const onConnect = useCallback(
    (c: Connection) => {
      if (!c.source || !c.target || c.target === "source" || c.source === c.target) return;
      // No cycles: walk up from the source; the target must not be an ancestor.
      let cur: string | undefined = c.source;
      const seen = new Set<string>();
      while (cur && cur !== "source" && !seen.has(cur)) {
        if (cur === c.target) return setError("That connection would create a cycle.");
        seen.add(cur);
        cur = edges.find((e) => e.target === cur)?.source;
      }
      setError(null);
      // Each step has exactly one input: a new connection replaces the old one.
      setEdges((es) => addEdge({ ...c, id: `${c.source}->${c.target}` }, es.filter((e) => e.target !== c.target)));
    },
    [edges, setEdges],
  );

  const addStep = (op: JobType) => {
    if (steps.length >= MAX_STEPS) return setError(`At most ${MAX_STEPS} steps.`);
    let n = 1;
    while (nodes.some((x) => x.id === `${op}${n}`)) n++;
    const id = `${op}${n}`;
    const parent = selected ? nodes.find((x) => x.id === selected && (x.type === "source" || OUTPUT[(x.data as StepData).op] === "video")) : undefined;
    const from = parent ?? nodes.find((x) => x.id === "source")!;
    setNodes((ns) => [
      ...ns,
      { id, type: "step", position: { x: from.position.x + 280, y: from.position.y + ns.filter((x) => x.type === "step").length * 30 }, data: { op, params: defaults(op, media) } },
    ]);
    setEdges((es) => [...es, { id: `${from.id}->${id}`, source: from.id, target: id }]);
    setSelected(id);
    setError(null);
  };

  const sel = steps.find((n) => n.id === selected);
  const updateParams = (p: Record<string, unknown>) =>
    setNodes((ns) => ns.map((n) => (n.id === selected && n.type === "step" ? { ...n, data: { ...(n.data as StepData), params: p } } : n)));
  const removeSelected = () => {
    if (!sel) return;
    setNodes((ns) => ns.filter((n) => n.id !== sel.id));
    setEdges((es) => es.filter((e) => e.source !== sel.id && e.target !== sel.id));
    setSelected(null);
  };

  const check = async () => {
    setBusy(true);
    setError(null);
    setStarted(null);
    try {
      setPlan(await workflows.validate(workflow, assetId));
      setCheckedFor(signature);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await workflows.run(workflow, assetId, "manual");
      setStarted(r.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const reset = () => {
    setNodes((ns) => ns.filter((n) => n.id === "source"));
    setEdges([]);
    setPlan(null);
    setSelected(null);
  };

  return (
    <>
      <PageHeader
        index="10 — Workflow Builder"
        title="Draw the workflow"
        lede="Add operations, connect each one to its input, set its parameters. The backend checks the graph — references, cycles, media types, durations, parameter allowlists — exactly as it checks a Copilot draft, and nothing runs until you approve the checked plan."
        actions={
          <Link href="/workflows" className="inline-flex items-center border border-sand bg-surface px-3.5 py-2 text-[13px] font-medium hover:border-muted/60">
            Runs and the Copilot
          </Link>
        }
      />
      <div className="flex flex-wrap items-end gap-3 border-b border-line py-4">
        <label>
          <span className="eyebrow block">Name</span>
          <input className={`${field} w-48 font-sans`} maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label>
          <span className="eyebrow block">Source video</span>
          <select className={`${field} w-72`} value={assetId} onChange={(e) => setAssetId(e.target.value)}>
            {library.data?.map((m) => (
              <option key={m.id} value={m.id}>
                {m.original_filename} · {duration(m.duration_s)} · {m.height}p
              </option>
            ))}
          </select>
        </label>
        <label>
          <span className="eyebrow block">Mode</span>
          <select className={field} value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
            {(["economy", "balanced", "turbo"] as Mode[]).map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>
        </label>
        <div className="flex flex-wrap gap-1.5">
          {OPS.map((op) => (
            <Button key={op} variant="secondary" onClick={() => addStep(op)} disabled={steps.length >= MAX_STEPS}>
              + {OP_LABEL[op]}
            </Button>
          ))}
        </div>
        <Button variant="ghost" onClick={reset}>
          Clear
        </Button>
      </div>

      <div className="grid gap-6 py-6 xl:grid-cols-[1fr_320px]">
        <div className="h-[460px] border border-line bg-surface">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodeClick={(_, n) => setSelected(n.id)}
            onPaneClick={() => setSelected(null)}
            onNodesDelete={() => setSelected(null)}
            fitView
            minZoom={0.25}
            fitViewOptions={{ padding: 0.2, maxZoom: 1 }}
            proOptions={{ hideAttribution: false }}
            defaultEdgeOptions={{ style: { stroke: "#A54832", strokeWidth: 1.5 } }}
          >
            <Background color="#d9cdbd" gap={20} size={1} />
            <Controls showInteractive={false} />
            <AutoFit count={nodes.length} />
          </ReactFlow>
        </div>
        <aside className="space-y-5">
          <div>
            <div className="eyebrow mb-2">{sel ? `${OP_LABEL[sel.data.op]} · ${sel.id}` : "Selected step"}</div>
            {sel ? (
              <div className="space-y-3">
                <ParamEditor node={sel} media={media} onChange={updateParams} />
                <Button variant="danger" onClick={removeSelected}>
                  <Trash2 size={13} aria-hidden /> Remove step
                </Button>
              </div>
            ) : (
              <p className="text-[13px] text-muted">
                Click a step to edit it. Drag from a step&apos;s right edge to another step&apos;s left edge to connect them; each step has one input. With a
                step selected, new steps attach to it.
              </p>
            )}
          </div>
          <div className="border-t border-line pt-4">
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" onClick={check} disabled={busy || !canRun || !assetId || steps.length === 0 || unconnected.length > 0}>
                <ShieldCheck size={13} aria-hidden /> Check
              </Button>
              <Button onClick={run} disabled={busy || !canRun || stale || !plan?.validation.valid}>
                <Play size={13} aria-hidden /> Approve and run
              </Button>
            </div>
            <p className="mt-2 font-mono text-[11px] text-muted">
              {!canRun
                ? "Checking and running workflows needs the operator role."
                : unconnected.length
                  ? `Connect an input to: ${unconnected.join(", ")}`
                  : plan && stale
                    ? "Changed since the last check — check again before running."
                    : plan?.validation.valid
                      ? "Checked. Review the plan below, then approve."
                      : "Run is enabled once the backend has checked this exact graph."}
            </p>
            {error && <ErrorNote>{error}</ErrorNote>}
            {started && (
              <p className="mt-2 text-[13px] text-sage">
                Started.{" "}
                <Link className="underline" href="/workflows">
                  Follow it on the Workflows page
                </Link>
                .
              </p>
            )}
          </div>
        </aside>
      </div>
      {plan && (
        <Section title="Checked plan" note={stale ? "Out of date: the graph changed after this check." : "Exactly what will run, in order."}>
          <div className={stale ? "opacity-50" : ""}>
            <PlanView plan={plan} />
          </div>
        </Section>
      )}
    </>
  );
}
