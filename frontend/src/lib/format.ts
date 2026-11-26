export function bytes(n: number | null | undefined): string {
  if (n == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

export function duration(s: number | null | undefined): string {
  if (s == null) return "—";
  if (s < 60) return `${s.toFixed(1)}s`;
  const m = Math.floor(s / 60);
  const sec = Math.round(s % 60);
  if (m < 60) return `${m}m ${sec.toString().padStart(2, "0")}s`;
  return `${Math.floor(m / 60)}h ${(m % 60).toString().padStart(2, "0")}m`;
}

export function resolution(w: number | null, h: number | null): string {
  return w && h ? `${w}×${h}` : "—";
}

export function time(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString(undefined, { hour12: false });
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return `${d.toLocaleDateString(undefined, { day: "2-digit", month: "short" })} ${d.toLocaleTimeString(undefined, { hour12: false, hour: "2-digit", minute: "2-digit" })}`;
}

export function relative(iso: string | null | undefined): string {
  if (!iso) return "—";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 5) return "just now";
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function elapsed(start: string | null, end: string | null): number | null {
  if (!start) return null;
  const e = end ? new Date(end).getTime() : Date.now();
  return (e - new Date(start).getTime()) / 1000;
}

/** Output size as a percentage reduction vs input. */
export function reduction(input: number | null | undefined, output: number | null | undefined): string {
  if (!input || output == null) return "—";
  const pct = (1 - output / input) * 100;
  return `${pct >= 0 ? "−" : "+"}${Math.abs(pct).toFixed(1)}%`;
}

export const shortId = (id: string) => id.slice(0, 8);
