"use client";

import { useState } from "react";
import { useAuth, useCan } from "@/components/auth";
import { Button, Empty, ErrorNote, PageHeader, Section, Stat } from "@/components/ui";
import { authApi, ROLE_NOTE, ROLES, type AuditOutcome, type Role, type SessionRow, type User } from "@/lib/api";
import { dateTime, relative } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const OUTCOME_TONE: Record<AuditOutcome, string> = {
  ok: "text-sage",
  denied: "text-terracotta",
  limited: "text-ochre",
  failed: "text-ochre",
  error: "text-terracotta",
};

const input = "border border-sand bg-surface px-2.5 py-1.5 text-[13px] outline-none focus:border-espresso";

function useAction() {
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const run = async (fn: () => Promise<unknown>, done: string) => {
    try {
      await fn();
      setMsg({ ok: true, text: done });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
    }
  };
  const note = msg && (msg.ok ? <p className="mt-2 font-mono text-[12px] text-sage">{msg.text}</p> : <ErrorNote>{msg.text}</ErrorNote>);
  return { run, note };
}

function ChangePassword() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const { run, note } = useAction();
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      if (next !== repeat) throw new Error("The new passwords do not match");
      await authApi.changePassword(current, next);
      setCurrent("");
      setNext("");
      setRepeat("");
    }, "Password changed. Your other sessions were signed out.");
  };
  return (
    <form onSubmit={submit} className="grid max-w-md gap-2">
      <input className={input} type="password" placeholder="Current password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
      <input className={input} type="password" placeholder="New password (12+ characters)" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} required minLength={12} maxLength={128} />
      <input className={input} type="password" placeholder="Repeat new password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} required />
      <div>
        <Button type="submit" variant="secondary" disabled={!current || !next}>
          Change password
        </Button>
      </div>
      {note}
    </form>
  );
}

function Sessions({ rows, onRevoke, showUser }: { rows: SessionRow[]; onRevoke: (id: string) => void; showUser?: boolean }) {
  if (!rows.length) return <Empty>No active sessions.</Empty>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[640px] text-[13px]">
        <thead>
          <tr className="eyebrow border-b border-line text-left">
            {showUser && <th className="py-2 font-normal">User</th>}
            <th className="py-2 font-normal">Client</th>
            <th className="py-2 font-normal">Signed in</th>
            <th className="py-2 font-normal">Last request</th>
            <th className="py-2 font-normal">Expires</th>
            <th className="py-2" />
          </tr>
        </thead>
        <tbody>
          {rows.map((s) => (
            <tr key={s.id} className="border-b border-line">
              {showUser && <td className="py-2 font-mono text-[12px]">{s.username}</td>}
              <td className="max-w-[260px] truncate py-2 text-[12px] text-muted" title={s.client}>
                {s.client || "—"}
              </td>
              <td className="py-2 font-mono text-[12px]">{dateTime(s.created_at)}</td>
              <td className="py-2 font-mono text-[12px]">{relative(s.last_seen_at)}</td>
              <td className="py-2 font-mono text-[12px]">{dateTime(s.expires_at)}</td>
              <td className="py-2 text-right">
                {s.current ? (
                  <span className="font-mono text-[11px] text-sage">this session</span>
                ) : (
                  <button className="text-[12px] text-terracotta hover:underline" onClick={() => onRevoke(s.id)}>
                    sign out
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Accounts({ me }: { me: User }) {
  const users = usePoll(authApi.users, 15000);
  const [form, setForm] = useState({ username: "", password: "", role: "operator" as Role });
  const [resetFor, setResetFor] = useState<string | null>(null);
  const [resetPw, setResetPw] = useState("");
  const { run, note } = useAction();
  const act = (fn: () => Promise<unknown>, done: string) => run(fn, done).then(users.refresh);

  return (
    <Section title="Accounts" note="Admins only. Passwords are hashed with scrypt; the API never returns them.">
      {users.error && <ErrorNote>{users.error}</ErrorNote>}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-[13px]">
          <thead>
            <tr className="eyebrow border-b border-line text-left">
              <th className="py-2 font-normal">User</th>
              <th className="py-2 font-normal">Role</th>
              <th className="py-2 font-normal">Status</th>
              <th className="py-2 font-normal">Last sign-in</th>
              <th className="py-2 font-normal">Password set</th>
              <th className="py-2" />
            </tr>
          </thead>
          <tbody>
            {users.data?.map((u) => (
              <tr key={u.id} className="border-b border-line align-top">
                <td className="py-2 font-mono text-[12px]">
                  {u.username}
                  {u.id === me.id && <span className="text-muted"> (you)</span>}
                </td>
                <td className="py-2">
                  <select
                    className="border border-sand bg-surface px-1.5 py-0.5 font-mono text-[12px]"
                    value={u.role}
                    onChange={(e) => act(() => authApi.updateUser(u.id, { role: e.target.value as Role }), `${u.username} is now ${e.target.value}`)}
                  >
                    {ROLES.map((r) => (
                      <option key={r}>{r}</option>
                    ))}
                  </select>
                </td>
                <td className={`py-2 font-mono text-[12px] ${u.disabled ? "text-terracotta" : "text-sage"}`}>{u.disabled ? "disabled" : "active"}</td>
                <td className="py-2 font-mono text-[12px]">{u.last_login_at ? relative(u.last_login_at) : "never"}</td>
                <td className="py-2 font-mono text-[12px]">{dateTime(u.password_changed_at)}</td>
                <td className="space-x-3 py-2 text-right text-[12px]">
                  <button
                    className="text-terracotta hover:underline"
                    onClick={() => act(() => authApi.updateUser(u.id, { disabled: !u.disabled }), `${u.username} ${u.disabled ? "enabled" : "disabled and signed out"}`)}
                  >
                    {u.disabled ? "enable" : "disable"}
                  </button>
                  <button className="text-muted hover:text-ink" onClick={() => setResetFor(resetFor === u.id ? null : u.id)}>
                    reset password
                  </button>
                  {resetFor === u.id && (
                    <form
                      className="mt-2 flex justify-end gap-2"
                      onSubmit={(e) => {
                        e.preventDefault();
                        act(() => authApi.resetPassword(u.id, resetPw), `Password reset for ${u.username}; their sessions were signed out`).then(() => {
                          setResetPw("");
                          setResetFor(null);
                        });
                      }}
                    >
                      <input className={input} type="password" autoComplete="new-password" placeholder="New password" value={resetPw} onChange={(e) => setResetPw(e.target.value)} minLength={12} required />
                      <Button type="submit" variant="secondary">
                        Set
                      </Button>
                    </form>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <form
        className="mt-5 flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          act(() => authApi.createUser(form.username, form.password, form.role), `Created ${form.username} (${form.role})`).then(() =>
            setForm({ username: "", password: "", role: "operator" }),
          );
        }}
      >
        <input className={`${input} font-mono`} placeholder="username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} required maxLength={32} />
        <input className={input} type="password" autoComplete="new-password" placeholder="Initial password (12+)" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} required minLength={12} />
        <select className={`${input} font-mono`} value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
          {ROLES.map((r) => (
            <option key={r}>{r}</option>
          ))}
        </select>
        <Button type="submit">Create account</Button>
      </form>
      {note}
    </Section>
  );
}

function AuditLog() {
  const [outcome, setOutcome] = useState<AuditOutcome | "">("");
  const [username, setUsername] = useState("");
  const log = usePoll(() => authApi.audit({ outcome: outcome || undefined, username: username || undefined, limit: 150 }), 5000, [outcome, username]);
  const today = log.data?.today ?? {};
  return (
    <>
      <div className="grid grid-cols-2 border-b border-line sm:grid-cols-4 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
        <Stat label="Allowed today" value={today.ok ?? 0} />
        <Stat label="Denied today" value={today.denied ?? 0} detail="no session, wrong role or not the owner" />
        <Stat label="Rate-limited today" value={today.limited ?? 0} />
        <Stat label="Failed / errors today" value={(today.failed ?? 0) + (today.error ?? 0)} />
      </div>
      <Section
        title="Audit log"
        note="Every state-changing request, every refused request and every sign-in attempt. Request bodies are never stored."
        aside={
          <div className="flex gap-2">
            <select className={`${input} font-mono`} value={outcome} onChange={(e) => setOutcome(e.target.value as AuditOutcome | "")}>
              <option value="">all outcomes</option>
              {(["ok", "denied", "limited", "failed", "error"] as const).map((o) => (
                <option key={o}>{o}</option>
              ))}
            </select>
            <input className={`${input} w-32 font-mono`} placeholder="username" value={username} onChange={(e) => setUsername(e.target.value.trim())} />
          </div>
        }
      >
        {log.error && <ErrorNote>{log.error}</ErrorNote>}
        {log.data && log.data.events.length === 0 && <Empty>No matching events.</Empty>}
        {log.data && log.data.events.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[860px] text-[12.5px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">Time</th>
                  <th className="py-2 font-normal">User</th>
                  <th className="py-2 font-normal">Action</th>
                  <th className="py-2 font-normal">Target</th>
                  <th className="py-2 font-normal">Outcome</th>
                  <th className="py-2 text-right font-normal">HTTP</th>
                </tr>
              </thead>
              <tbody>
                {log.data.events.map((e) => (
                  <tr key={e.id} className="border-b border-line">
                    <td className="py-1.5 font-mono text-[11.5px] text-muted">{dateTime(e.ts)}</td>
                    <td className="py-1.5 font-mono">{e.username || <span className="text-muted">—</span>}</td>
                    <td className="py-1.5 font-mono">
                      {e.action}
                      {typeof e.detail.reason === "string" && <span className="text-muted"> · {e.detail.reason}</span>}
                      {e.detail.via === "bearer" && <span className="text-muted"> · script token</span>}
                    </td>
                    <td className="max-w-[240px] truncate py-1.5 font-mono text-[11.5px] text-muted" title={e.target}>
                      {e.target || "—"}
                    </td>
                    <td className={`py-1.5 font-mono ${OUTCOME_TONE[e.outcome]}`}>{e.outcome}</td>
                    <td className="py-1.5 text-right font-mono tabular">{e.status_code ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </>
  );
}

export default function SecurityPage() {
  const { user } = useAuth();
  const isAdmin = useCan("admin");
  const mine = usePoll(authApi.mySessions, 30000);
  const all = usePoll(() => (isAdmin ? authApi.allSessions() : Promise.resolve([])), 30000, [isAdmin]);
  const { run, note } = useAction();
  if (!user) return null;
  const revoke = (id: string) => run(() => authApi.revokeSession(id), "Session signed out").then(() => (mine.refresh(), all.refresh()));

  return (
    <>
      <PageHeader
        index="15 — Security & Audit"
        title="Who can do what, and who did"
        lede="Local accounts with three roles. Operators change only their own files, jobs and workflows; admins manage the cluster, storage, queues and accounts. Every change is recorded."
      />
      <Section title="Your account" note={`${user.username} · ${user.role} — ${ROLE_NOTE[user.role]}`}>
        <div className="grid gap-8 lg:grid-cols-2">
          <div>
            <div className="eyebrow mb-2">Change password</div>
            <ChangePassword />
          </div>
          <div>
            <div className="eyebrow mb-2">Roles</div>
            <dl className="space-y-2 text-[13px]">
              {ROLES.map((r) => (
                <div key={r} className="grid grid-cols-[80px_1fr] gap-2">
                  <dt className={`font-mono ${r === user.role ? "text-terracotta" : ""}`}>{r}</dt>
                  <dd className="text-muted">{ROLE_NOTE[r]}</dd>
                </div>
              ))}
            </dl>
          </div>
        </div>
      </Section>
      <Section title="Your sessions" note="Sign out anything you do not recognise.">
        {mine.error && <ErrorNote>{mine.error}</ErrorNote>}
        {mine.data && <Sessions rows={mine.data} onRevoke={revoke} />}
        {note}
      </Section>
      {isAdmin && (
        <>
          <Accounts me={user} />
          <Section title="All active sessions" note="Browser sessions and script tokens (scripts/create-admin.sh issues one for the shell scripts).">
            {all.data && <Sessions rows={all.data} onRevoke={revoke} showUser />}
          </Section>
          <AuditLog />
        </>
      )}
    </>
  );
}
