"use client";

import { Cloud, Download, HardDrive, RotateCcw, Upload } from "lucide-react";
import { useState } from "react";
import { Button, Empty, ErrorNote, PageHeader, Section, Stat } from "@/components/ui";
import { cloud, type ObjectVersion, type StorageAsset } from "@/lib/api";
import { bytes, dateTime, relative } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const CHECK_LABEL: Record<string, string> = {
  identity: "App identity (assumed role)",
  location: "Bucket region",
  versioning: "Versioning",
  encryption: "Default encryption",
  public_access_block: "Public access fully blocked",
  policy_is_public: "Bucket policy makes it public",
  lifecycle_rules: "Lifecycle rules",
};

const SYNC_TONE: Record<StorageAsset["sync_status"], string> = {
  local_only: "text-muted",
  pending: "text-ochre",
  syncing: "text-ochre",
  synced: "text-sage",
  failed: "text-terracotta",
};

function show(v: unknown): string {
  if (Array.isArray(v)) return v.length ? v.join(", ") : "none";
  if (typeof v === "boolean") return v ? "yes" : "no";
  return v == null ? "—" : String(v);
}

function Versions({ asset, onChanged }: { asset: StorageAsset; onChanged: () => void }) {
  const v = usePoll(() => cloud.versions(asset.id), 30000, [asset.id]);
  const [msg, setMsg] = useState<string | null>(null);
  const restore = async (ver: ObjectVersion) => {
    try {
      const r = await cloud.restoreVersion(asset.id, ver.version_id);
      setMsg(`Restored: version ${r.restored_from.slice(0, 8)}… is current again as ${r.new_version.slice(0, 8)}…`);
      v.refresh();
      onChanged();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    }
  };
  if (v.error) return <ErrorNote>{v.error}</ErrorNote>;
  return (
    <div className="mt-2 border-l-2 border-sand pl-3">
      <div className="eyebrow mb-1">S3 versions of {v.data?.key}</div>
      {v.data?.versions.map((ver) => (
        <div key={ver.version_id} className="flex flex-wrap items-center gap-x-3 font-mono text-[11.5px]">
          <span className={ver.latest ? "text-ink" : "text-muted"}>{ver.version_id.slice(0, 12)}…</span>
          <span className="text-muted">{dateTime(ver.modified)}</span>
          <span>{ver.delete_marker ? "delete marker" : bytes(ver.size)}</span>
          {ver.latest && <span className="text-sage">current</span>}
          {!ver.latest && !ver.delete_marker && (
            <button className="text-terracotta hover:underline" onClick={() => restore(ver)}>
              make current
            </button>
          )}
        </div>
      ))}
      {msg && <p className="mt-1 text-[12px] text-muted">{msg}</p>}
    </div>
  );
}

function AssetRow({ a, remote, onChanged }: { a: StorageAsset; remote: boolean; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const act = (fn: () => Promise<unknown>) => async () => {
    setBusy(true);
    setErr(null);
    try {
      await fn();
      onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const download = act(async () => {
    const l = await cloud.link(a.id);
    window.location.assign(l.source === "api" ? `${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8100"}${l.url}` : l.url);
  });
  return (
    <>
      <tr className="border-b border-line align-top">
        <td className="max-w-[220px] truncate py-2" title={a.name}>
          {a.name}
          <div className="font-mono text-[10.5px] text-muted">
            {a.kind} · {a.content_type}
          </div>
        </td>
        <td className="py-2 text-right font-mono tabular">{bytes(a.size_bytes)}</td>
        <td className={`py-2 font-mono text-[12px] ${SYNC_TONE[a.sync_status]}`}>
          {a.sync_status.replace("_", " ")}
          {a.sync_error && <div className="max-w-[220px] truncate text-[10.5px] text-terracotta" title={a.sync_error}>{a.sync_error}</div>}
          {a.synced_at && a.sync_status === "synced" && <div className="text-[10.5px] text-muted">{relative(a.synced_at)}</div>}
        </td>
        <td className="py-2 font-mono text-[11px] text-muted" title={a.object_version ?? ""}>
          {a.object_version ? `${a.object_version.slice(0, 10)}…` : "—"}
        </td>
        <td className="py-2 font-mono text-[12px]">{a.local_present ? "on volume" : <span className="text-ochre">evicted</span>}</td>
        <td className="py-2 text-right">
          <div className="flex flex-wrap justify-end gap-x-3 gap-y-1 text-[12px]">
            <button disabled={busy} onClick={download} className="inline-flex items-center gap-1 text-terracotta hover:underline">
              <Download size={11} aria-hidden /> {remote && a.sync_status === "synced" ? "Presigned link" : "Download"}
            </button>
            {remote && a.sync_status === "synced" && a.local_present && (
              <button disabled={busy} onClick={act(() => cloud.evict(a.id))} className="text-muted hover:text-ink">
                Evict local copy
              </button>
            )}
            {remote && !a.local_present && (
              <button disabled={busy} onClick={act(() => cloud.restoreLocal(a.id))} className="text-muted hover:text-ink">
                Restore to volume
              </button>
            )}
            {remote && a.sync_status === "failed" && (
              <button disabled={busy} onClick={act(() => cloud.resync(a.id))} className="text-muted hover:text-ink">
                Retry sync
              </button>
            )}
            {remote && a.object_key && (
              <button onClick={() => setOpen((o) => !o)} className="text-muted hover:text-ink">
                {open ? "Hide versions" : "Versions"}
              </button>
            )}
          </div>
          {err && <div className="mt-1 text-left text-[11.5px] text-terracotta">{err}</div>}
        </td>
      </tr>
      {open && (
        <tr className="border-b border-line">
          <td colSpan={6} className="pb-3">
            <Versions asset={a} onChanged={onChanged} />
          </td>
        </tr>
      )}
    </>
  );
}

export default function StoragePage() {
  const status = usePoll(cloud.status, 15000);
  const diag = usePoll(cloud.diagnostics, 60000);
  const assets = usePoll(cloud.assets, 4000);
  const [rt, setRt] = useState<Awaited<ReturnType<typeof cloud.roundTrip>> | null>(null);
  const [rtBusy, setRtBusy] = useState(false);
  const [rtErr, setRtErr] = useState<string | null>(null);
  const s = status.data;
  const remote = s?.mode === "s3";
  const synced = s?.sync.by_status.synced;
  const pending = (s?.sync.by_status.pending?.files ?? 0) + (s?.sync.by_status.syncing?.files ?? 0);

  async function roundTrip() {
    setRtBusy(true);
    setRtErr(null);
    try {
      setRt(await cloud.roundTrip());
    } catch (e) {
      setRtErr(e instanceof Error ? e.message : String(e));
    } finally {
      setRtBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        index="08 — Storage Manager"
        title={!s ? "Storage" : remote ? "Hybrid cloud storage" : "Local storage"}
        lede={
          !s
            ? "Loading storage status…"
            : remote
            ? "Files are processed from the Docker volume and kept durably in a private, versioned Amazon S3 bucket. The app uses a restricted IAM role with short-lived credentials from an isolated broker; credentials never reach this page or the AI. Downloads use presigned URLs that expire in minutes."
            : "Local mode: every file lives only on the Docker volume and no AWS connection is made. Switch RG_STORAGE_MODE to s3 in .env (and restart) for hybrid cloud storage."
        }
      />
      {status.error && <ErrorNote>{status.error}</ErrorNote>}
      {s?.provider.error && <ErrorNote>Cloud storage is not reachable: {s.provider.error}</ErrorNote>}

      <div className="grid grid-cols-2 border-b border-line sm:grid-cols-3 lg:grid-cols-5 lg:divide-x lg:divide-line [&>*]:lg:pl-4 [&>*:first-child]:lg:pl-0">
        <Stat
          label="Mode"
          value={<span className="flex items-center gap-2">{remote ? <Cloud size={22} aria-hidden /> : <HardDrive size={22} aria-hidden />}{remote ? "Hybrid" : "Local"}</span>}
          detail={remote ? `s3://${s?.provider.bucket}/${s?.provider.prefix}` : "Docker volume only"}
        />
        <Stat label="Volume free" value={s ? bytes(s.local_volume.free_bytes) : "—"} detail="Docker VM disk" />
        <Stat label="In S3" value={remote && s?.usage ? s.usage.current_objects : "—"} detail={remote && s?.usage ? bytes(s.usage.current_bytes) : "not used in local mode"} />
        <Stat
          label="Old versions"
          value={remote && s?.usage ? s.usage.noncurrent_versions : "—"}
          detail={remote && s?.usage ? `${bytes(s.usage.noncurrent_bytes)} · ${s.usage.delete_markers} delete markers · kept 7 days` : "—"}
        />
        <Stat
          label="Sync"
          value={remote ? synced?.files ?? 0 : "—"}
          detail={remote ? `synced · ${pending} pending · ${s?.sync.evicted_local_copies ?? 0} evicted` : "—"}
        />
      </div>

      {remote && (
        <div className="grid gap-x-12 lg:grid-cols-2">
          <Section title="Diagnostics" note="Live, read-only checks made with the app's own restricted role.">
            {diag.data && Object.keys(diag.data.checks).length > 0 ? (
              <table className="w-full text-[13px]">
                <tbody>
                  {Object.entries(diag.data.checks).map(([k, c]) => (
                    <tr key={k} className="border-b border-line">
                      <td className="py-1.5 pr-3 text-muted">{CHECK_LABEL[k] ?? k}</td>
                      <td className={`py-1.5 font-mono text-[12px] ${c.ok ? "" : "text-terracotta"}`}>{c.ok ? show(c.value) : c.error}</td>
                      <td className="py-1.5 text-right font-mono text-[11px] text-muted">{c.ms} ms</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <Empty>{diag.loading ? "Running checks against AWS…" : diag.error ?? "No diagnostics available."}</Empty>
            )}
            <p className="mt-2 font-mono text-[11px] text-muted">Credentials: {s?.credentials?.source} · role {s?.credentials?.role}</p>
          </Section>

          <Section
            title="Round-trip test"
            note="Writes a tiny object under app/tmp/, reads it back, verifies its SHA-256 (end to end and as stored by S3), then deletes it."
          >
            <Button onClick={roundTrip} disabled={rtBusy}>
              <Upload size={13} aria-hidden /> {rtBusy ? "Testing…" : "Run live test"}
            </Button>
            {rtErr && <ErrorNote>{rtErr}</ErrorNote>}
            {rt && (
              <table className="mt-3 w-full text-[13px]">
                <tbody>
                  {[
                    ["Result", <span key="r" className={rt.ok ? "text-sage" : "text-terracotta"}>{rt.ok ? "passed" : `failed: ${rt.error ?? "checksum mismatch"}`}</span>],
                    ["Object", rt.key],
                    ["Upload (PUT)", rt.put_ms != null ? `${rt.put_ms} ms` : "—"],
                    ["Download (GET)", rt.get_ms != null ? `${rt.get_ms} ms` : "—"],
                    ["Delete", rt.delete_ms != null ? `${rt.delete_ms} ms` : "—"],
                    ["SHA-256 verified", rt.checksum_verified ? "yes" : "no"],
                  ].map(([k, v]) => (
                    <tr key={String(k)} className="border-b border-line">
                      <td className="py-1.5 pr-3 text-muted">{k}</td>
                      <td className="break-all py-1.5 font-mono text-[12px]">{v}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Section>
        </div>
      )}

      <Section
        title="Files"
        aside={<span className="eyebrow">{assets.data?.length ?? 0} files</span>}
        note={remote ? "Every upload and output is copied to S3 automatically. Evicting frees volume space; a job on an evicted file restores it first (SHA-256 verified)." : undefined}
      >
        {assets.data && assets.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-[13px]">
              <thead>
                <tr className="eyebrow border-b border-line text-left">
                  <th className="py-2 font-normal">File</th>
                  <th className="py-2 text-right font-normal">Size</th>
                  <th className="py-2 font-normal">Cloud copy</th>
                  <th className="py-2 font-normal">S3 version</th>
                  <th className="py-2 font-normal">Local copy</th>
                  <th className="py-2" />
                </tr>
              </thead>
              <tbody>
                {assets.data.map((a) => (
                  <AssetRow key={a.id} a={a} remote={remote} onChanged={() => (assets.refresh(), status.refresh())} />
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{assets.loading ? "Loading…" : "No files yet."}</Empty>
        )}
        <p className="mt-3 flex items-center gap-1 font-mono text-[11px] text-muted">
          <RotateCcw size={11} aria-hidden /> Deleting a file in RenderGrid soft-deletes its S3 copy; versioning keeps it recoverable for 7 days.
        </p>
      </Section>
    </>
  );
}
