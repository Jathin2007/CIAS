"use client";

import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { Sidebar } from "@/components/sidebar";
import { ApiError, authApi, ROLES, UNAUTHORIZED_EVENT, type Role, type User } from "@/lib/api";

type Auth = { user: User | null; refresh: () => Promise<void>; signOut: () => Promise<void> };
const AuthContext = createContext<Auth>({ user: null, refresh: async () => {}, signOut: async () => {} });

export const useAuth = () => useContext(AuthContext);

/** True when the signed-in user has at least this role. The API enforces the same rule;
 *  this only hides controls that would be refused. */
export function useCan(role: Role): boolean {
  const { user } = useAuth();
  return !!user && ROLES.indexOf(user.role) >= ROLES.indexOf(role);
}

const PUBLIC = ["/login"];

export function AuthShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [state, setState] = useState<"loading" | "in" | "out" | "offline">("loading");
  const isPublic = PUBLIC.includes(pathname);

  const toLogin = useCallback(() => {
    if (window.location.pathname === "/login") return;
    const next = window.location.pathname + window.location.search;
    router.replace(`/login${next && next !== "/" ? `?next=${encodeURIComponent(next)}` : ""}`);
  }, [router]);

  const refresh = useCallback(async () => {
    try {
      setUser(await authApi.me());
      setState("in");
    } catch (e) {
      setUser(null);
      setState(e instanceof ApiError && e.status === 0 ? "offline" : "out");
    }
  }, []);

  const signOut = useCallback(async () => {
    try {
      await authApi.logout();
    } finally {
      setUser(null);
      setState("out");
      router.replace("/login");
    }
  }, [router]);

  useEffect(() => {
    refresh();
  }, [refresh, pathname]);

  useEffect(() => {
    const onUnauthorized = () => {
      setUser(null);
      setState("out");
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  useEffect(() => {
    if (state === "out" && !isPublic) toLogin();
  }, [state, isPublic, toLogin]);

  const ctx = { user, refresh, signOut };

  if (isPublic) return <AuthContext.Provider value={ctx}>{children}</AuthContext.Provider>;

  if (state === "offline")
    return (
      <div className="mx-auto max-w-md px-6 pt-24">
        <h1 className="font-display text-[32px]">The API is not reachable</h1>
        <p className="mt-3 text-[14px] text-muted">
          RenderGrid&apos;s backend did not answer. Start it with <span className="font-mono text-ink">./scripts/start.sh</span>, then reload.
        </p>
      </div>
    );

  if (state !== "in") return <div className="px-6 pt-24 font-mono text-[12px] text-muted">Checking your session…</div>;

  return (
    <AuthContext.Provider value={ctx}>
      <div className="lg:grid lg:grid-cols-[248px_1fr]">
        <Sidebar />
        <main className="min-w-0 px-4 pb-16 sm:px-8 lg:px-12">{children}</main>
      </div>
    </AuthContext.Provider>
  );
}
