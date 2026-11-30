"use client";

import {
  Activity,
  BarChart3,
  Boxes,
  Bot,
  CalendarClock,
  Coins,
  FileText,
  FlaskConical,
  Gauge,
  HardDrive,
  ListChecks,
  LogOut,
  Menu,
  PenLine,
  Clapperboard,
  CloudCog,
  Settings,
  ShieldCheck,
  Sparkles,
  Workflow,
  X,
  Zap,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { useAuth } from "@/components/auth";

type Item = { label: string; href?: string; icon: LucideIcon; phase?: number };

// Modules without an href are not built yet; they are shown with the phase that delivers them.
const SECTIONS: { title: string; items: Item[] }[] = [
  {
    title: "Operate",
    items: [
      { label: "Command Center", href: "/", icon: Gauge },
      { label: "Media Studio", href: "/media", icon: Clapperboard },
      { label: "Job Manager", href: "/jobs", icon: ListChecks },
    ],
  },
  {
    title: "Infrastructure",
    items: [
      { label: "Worker Cluster", href: "/cluster", icon: Boxes },
      { label: "Smart Scheduler", href: "/scheduler", icon: CalendarClock },
      { label: "Storage Manager", href: "/storage", icon: HardDrive },
      { label: "AWS Monitor", href: "/cloud", icon: CloudCog },
    ],
  },
  {
    title: "Intelligence",
    items: [
      { label: "AI Copilot", href: "/copilot", icon: Bot },
      { label: "Workflows", href: "/workflows", icon: Workflow },
      { label: "Workflow Builder", href: "/workflows/builder", icon: PenLine },
      { label: "AI Workspace", href: "/workspace", icon: Sparkles },
    ],
  },
  {
    title: "Laboratory",
    items: [
      { label: "Benchmark Lab", href: "/benchmarks", icon: BarChart3 },
      { label: "Chaos Lab", href: "/chaos", icon: Zap },
      { label: "Cost Estimator", href: "/costs", icon: Coins },
    ],
  },
  {
    title: "Governance",
    items: [
      { label: "Security & Audit", href: "/security", icon: ShieldCheck },
      { label: "Reports", href: "/reports", icon: FileText },
      { label: "Settings", href: "/settings", icon: Settings },
    ],
  },
];

function NavList({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  // The most specific matching item is active (/workflows/builder, not also /workflows).
  const hrefs = SECTIONS.flatMap((s) => s.items.map((i) => i.href).filter((h): h is string => !!h));
  const matches = (href: string) => (href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`));
  const best = hrefs.filter(matches).sort((a, b) => b.length - a.length)[0];
  const isActive = (href: string) => href === best;

  return (
    <nav aria-label="Primary" className="space-y-6">
      {SECTIONS.map((section) => (
        <div key={section.title}>
          <div className="eyebrow mb-2 px-3">{section.title}</div>
          <ul className="space-y-px">
            {section.items.map(({ label, href, icon: Icon, phase }) =>
              href ? (
                <li key={label}>
                  <Link
                    href={href}
                    onClick={onNavigate}
                    aria-current={isActive(href) ? "page" : undefined}
                    className={`flex items-center gap-2.5 border-l-2 px-3 py-1.5 text-[13.5px] transition-colors ${
                      isActive(href)
                        ? "border-terracotta bg-surface font-medium text-ink"
                        : "border-transparent text-ink/80 hover:bg-surface/70 hover:text-ink"
                    }`}
                  >
                    <Icon size={15} strokeWidth={1.75} aria-hidden />
                    {label}
                  </Link>
                </li>
              ) : (
                <li
                  key={label}
                  className="flex items-center gap-2.5 border-l-2 border-transparent px-3 py-1.5 text-[13.5px] text-muted/70"
                  title={`Planned for Phase ${phase}`}
                >
                  <Icon size={15} strokeWidth={1.5} aria-hidden />
                  <span className="flex-1">{label}</span>
                  <span className="font-mono text-[10px] tracking-wide text-muted/80">P{phase}</span>
                </li>
              ),
            )}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function Brand() {
  return (
    <Link href="/" className="flex items-baseline gap-2">
      <span className="grid h-6 w-6 shrink-0 translate-y-1 grid-cols-2 gap-[2px]" aria-hidden>
        <span className="bg-espresso" />
        <span className="bg-terracotta" />
        <span className="bg-sage" />
        <span className="bg-sand" />
      </span>
      <span className="font-display text-[22px] leading-none tracking-tight">
        RenderGrid <span className="italic text-terracotta">AI</span>
      </span>
    </Link>
  );
}

function Account() {
  const { user, signOut } = useAuth();
  if (!user) return null;
  return (
    <div className="mt-4 flex items-center justify-between gap-2 border-t border-line px-3 pt-4">
      <Link href="/security" className="min-w-0 hover:text-terracotta">
        <div className="truncate text-[13px] font-medium">{user.username}</div>
        <div className="font-mono text-[10.5px] text-muted">{user.role}</div>
      </Link>
      <button type="button" onClick={signOut} className="flex items-center gap-1 text-[12px] text-muted hover:text-ink" title="Sign out">
        <LogOut size={13} aria-hidden />
        Sign out
      </button>
    </div>
  );
}

export function Sidebar() {
  const [open, setOpen] = useState(false);

  return (
    <>
      {/* Mobile header */}
      <header className="sticky top-0 z-30 flex items-center justify-between border-b border-line bg-bg/95 px-4 py-3 backdrop-blur lg:hidden">
        <Brand />
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          aria-label={open ? "Close navigation" : "Open navigation"}
          className="p-1.5 text-ink"
        >
          {open ? <X size={20} /> : <Menu size={20} />}
        </button>
      </header>
      {open && (
        <div className="border-b border-line bg-bg px-2 py-4 lg:hidden">
          <NavList onNavigate={() => setOpen(false)} />
          <Account />
        </div>
      )}

      {/* Desktop sidebar */}
      <aside className="sticky top-0 hidden h-screen flex-col border-r border-line px-3 py-6 lg:flex">
        <div className="mb-8 px-3">
          <Brand />
          <p className="mt-2 font-mono text-[10.5px] leading-snug text-muted">
            Media processing &amp; workload
            <br />
            orchestration · local-first
          </p>
        </div>
        <div className="flex-1 overflow-y-auto">
          <NavList />
        </div>
        <Account />
        <div className="mt-3 flex items-center gap-2 px-3 font-mono text-[10.5px] text-muted">
          <Activity size={12} aria-hidden />
          v1.2.0 · Phase 8
        </div>
      </aside>
    </>
  );
}
