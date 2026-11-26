import { AlertTriangle } from "lucide-react";
import type { JobStatus, TaskStatus } from "@/lib/api";

export function PageHeader({
  index,
  title,
  lede,
  actions,
}: {
  index: string;
  title: string;
  lede?: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <header className="flex flex-col gap-4 border-b border-line pb-6 pt-8 sm:flex-row sm:items-end sm:justify-between lg:pt-12">
      <div className="max-w-2xl">
        <div className="eyebrow mb-3">{index}</div>
        <h1 className="font-display text-[40px] leading-[1.05] tracking-tight sm:text-[48px]">{title}</h1>
        {lede && <p className="mt-3 text-[15px] leading-relaxed text-muted">{lede}</p>}
      </div>
      {actions && <div className="flex shrink-0 gap-2">{actions}</div>}
    </header>
  );
}

export function Section({
  title,
  note,
  aside,
  children,
  className = "",
}: {
  title: string;
  note?: React.ReactNode;
  aside?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={`pt-8 ${className}`}>
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 className="font-display text-[22px] tracking-tight">{title}</h2>
        {aside}
      </div>
      {note && <p className="-mt-1 mb-3 text-[13px] text-muted">{note}</p>}
      {children}
    </section>
  );
}

type AnyStatus = JobStatus | TaskStatus | "idle" | "busy" | "stopping";

const STATUS_STYLE: Record<AnyStatus, { dot: string; text: string; label: string }> = {
  pending: { dot: "border border-muted/50", text: "text-muted", label: "Pending" },
  queued: { dot: "bg-sand ring-1 ring-muted/40", text: "text-muted", label: "Queued" },
  paused: { dot: "bg-espresso", text: "text-espresso", label: "Paused" },
  dead: { dot: "bg-terracotta ring-2 ring-terracotta/25", text: "text-terracotta", label: "Dead" },
  running: { dot: "bg-ochre animate-pulse", text: "text-ochre", label: "Running" },
  completed: { dot: "bg-sage", text: "text-sage", label: "Completed" },
  failed: { dot: "bg-terracotta", text: "text-terracotta", label: "Failed" },
  cancelled: { dot: "bg-muted/50", text: "text-muted", label: "Cancelled" },
  idle: { dot: "bg-sage", text: "text-sage", label: "Idle" },
  busy: { dot: "bg-ochre animate-pulse", text: "text-ochre", label: "Busy" },
  stopping: { dot: "bg-muted", text: "text-muted", label: "Stopping" },
};

export function StatusBadge({ status }: { status: keyof typeof STATUS_STYLE }) {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.queued;
  return (
    <span className={`inline-flex items-center gap-1.5 font-mono text-[11.5px] ${s.text}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${s.dot}`} aria-hidden />
      {s.label}
    </span>
  );
}

export function ProgressBar({ value, status }: { value: number; status?: JobStatus }) {
  const color = status === "failed" ? "bg-terracotta" : status === "completed" ? "bg-sage" : "bg-espresso";
  return (
    <div
      className="h-1 w-full overflow-hidden bg-sand/60"
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(value * 100)}
    >
      <div className={`h-full ${color} transition-[width] duration-500`} style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} />
    </div>
  );
}

export function Stat({ label, value, detail }: { label: string; value: React.ReactNode; detail?: React.ReactNode }) {
  return (
    <div className="min-w-0 py-4 pr-4">
      <div className="eyebrow mb-1.5">{label}</div>
      <div className="font-display text-[34px] leading-none tracking-tight tabular">{value}</div>
      {detail && <div className="mt-1.5 truncate font-mono text-[11px] text-muted">{detail}</div>}
    </div>
  );
}

export function ErrorNote({ children }: { children: React.ReactNode }) {
  return (
    <div role="alert" className="mt-4 flex items-start gap-2 border-l-2 border-terracotta bg-terracotta/5 px-3 py-2 text-[13px] text-terracotta">
      <AlertTriangle size={15} className="mt-0.5 shrink-0" aria-hidden />
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="border border-dashed border-sand px-4 py-8 text-center text-[13px] text-muted">{children}</div>;
}

export function Button({
  variant = "primary",
  className = "",
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" | "ghost" }) {
  const styles = {
    primary: "bg-espresso text-surface hover:bg-ink",
    secondary: "border border-sand bg-surface text-ink hover:border-muted/60",
    danger: "border border-terracotta/40 text-terracotta hover:bg-terracotta/5",
    ghost: "text-muted hover:text-ink",
  }[variant];
  return (
    <button
      type="button"
      {...props}
      className={`inline-flex items-center justify-center gap-1.5 px-3.5 py-2 text-[13px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${styles} ${className}`}
    />
  );
}

/** Key/value table for technical metadata. */
export function Specs({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(110px,auto)_1fr] text-[13px]">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="border-b border-line py-1.5 pr-4 text-muted">{k}</dt>
          <dd className="min-w-0 break-words border-b border-line py-1.5 font-mono text-[12.5px] tabular">{v}</dd>
        </div>
      ))}
    </dl>
  );
}
