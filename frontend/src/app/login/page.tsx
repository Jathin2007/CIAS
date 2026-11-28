"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { useAuth } from "@/components/auth";
import { Button, ErrorNote } from "@/components/ui";
import { authApi } from "@/lib/api";

/** Only same-app paths: never redirect to another site after sign-in. */
function safeNext(raw: string | null): string {
  return raw && raw.startsWith("/") && !raw.startsWith("//") && !raw.startsWith("/login") ? raw : "/";
}

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const { refresh } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [usersExist, setUsersExist] = useState<boolean | null>(null);

  useEffect(() => {
    authApi
      .me()
      .then(() => router.replace(safeNext(params.get("next"))))
      .catch(() => authApi.status().then((s) => setUsersExist(s.users_exist)).catch(() => setUsersExist(null)));
  }, [router, params]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await authApi.login(username, password);
      await refresh();
      router.replace(safeNext(params.get("next")));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto grid min-h-screen max-w-[420px] content-center px-6 py-16">
      <div className="mb-8 flex items-baseline gap-2">
        <span className="grid h-6 w-6 shrink-0 translate-y-1 grid-cols-2 gap-[2px]" aria-hidden>
          <span className="bg-espresso" />
          <span className="bg-terracotta" />
          <span className="bg-sage" />
          <span className="bg-sand" />
        </span>
        <span className="font-display text-[26px] leading-none tracking-tight">
          RenderGrid <span className="italic text-terracotta">AI</span>
        </span>
      </div>
      <h1 className="font-display text-[36px] leading-tight tracking-tight">Sign in</h1>
      <p className="mt-2 text-[14px] text-muted">Local accounts on this machine. Nothing leaves it.</p>

      {usersExist === false && (
        <div className="mt-6 border-l-2 border-ochre bg-surface px-4 py-3 text-[13px] leading-relaxed">
          No accounts exist yet. Create the first admin in a terminal:
          <div className="mt-2 font-mono text-[12px] text-ink">./scripts/create-admin.sh</div>
        </div>
      )}

      <form onSubmit={submit} className="mt-8 space-y-4 border-t border-line pt-6">
        <label className="block">
          <span className="eyebrow">Username</span>
          <input
            className="mt-1 w-full border border-sand bg-surface px-3 py-2 font-mono text-[14px] outline-none focus:border-espresso"
            autoComplete="username"
            autoFocus
            required
            maxLength={32}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
        </label>
        <label className="block">
          <span className="eyebrow">Password</span>
          <input
            type="password"
            className="mt-1 w-full border border-sand bg-surface px-3 py-2 text-[14px] outline-none focus:border-espresso"
            autoComplete="current-password"
            required
            maxLength={128}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && <ErrorNote>{error}</ErrorNote>}
        <Button type="submit" disabled={busy || !username || !password} className="w-full">
          {busy ? "Signing in…" : "Sign in"}
        </Button>
      </form>
      <p className="mt-6 font-mono text-[11px] leading-relaxed text-muted">
        Five wrong passwords lock a username for 15 minutes. Sessions end after 2 hours idle or 12 hours in total.
      </p>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}
