"use client";

import { Play } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { api, type Media } from "@/lib/api";
import { defaultParams, OP_TITLES, OpParams, PredictionNote, type OpKind } from "./op-params";
import { Button, ErrorNote } from "./ui";

const sel = "border border-sand bg-surface px-2 py-1 font-mono text-[12.5px]";
const NEEDS_AUDIO: OpKind[] = ["extract_audio"];

/** Every non-compress operation, with allowlisted parameters and a measured time prediction. */
export function OperationsForm({ asset, onCreated }: { asset: Media; onCreated: () => void }) {
  const dur = asset.duration_s ?? 0;
  const [op, setOp] = useState<OpKind>("convert");
  const [params, setParams] = useState<Record<string, unknown>>(defaultParams("convert", dur));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [made, setMade] = useState<string | null>(null);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const j = await api.createJobRaw({ type: op, input_asset_id: asset.id, params });
      setMade(j.id);
      onCreated();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="border-t border-line pt-4">
      <div className="eyebrow mb-2">Other operations</div>
      <div className="flex flex-wrap items-center gap-3 text-[13px]">
        <select
          className={sel}
          value={op}
          aria-label="Operation"
          onChange={(e) => {
            const o = e.target.value as OpKind;
            setOp(o);
            setParams(defaultParams(o, dur));
          }}
        >
          {(Object.keys(OP_TITLES) as OpKind[]).map((o) => (
            <option key={o} value={o} disabled={NEEDS_AUDIO.includes(o) && !asset.audio_codec}>
              {OP_TITLES[o]}
              {NEEDS_AUDIO.includes(o) && !asset.audio_codec ? " (no audio)" : ""}
            </option>
          ))}
        </select>
        <OpParams op={op} params={params} onChange={setParams} duration={dur} />
        <Button onClick={submit} disabled={busy}>
          <Play size={13} aria-hidden /> {busy ? "Starting…" : "Run"}
        </Button>
      </div>
      <div className="mt-2">
        <PredictionNote op={op} assetId={asset.id} params={params} />
      </div>
      <p className="mt-1 font-mono text-[11px] text-muted">
        Transcription and subtitles are in the{" "}
        <Link className="underline" href="/workspace">
          AI Workspace
        </Link>
        ; quality analysis is on a finished job&apos;s page.
      </p>
      {made && (
        <p className="mt-1 text-[12.5px] text-sage">
          Started —{" "}
          <Link className="underline" href={`/jobs/${made}`}>
            follow the job
          </Link>
          .
        </p>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}
