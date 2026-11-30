"use client";

import { CheckCircle2, Download, Languages, MessageSquareText, Mic, Search as SearchIcon, Sparkles, Subtitles, XCircle } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { useCan } from "@/components/auth";
import { Button, Empty, ErrorNote, PageHeader, ProgressBar, Section } from "@/components/ui";
import {
  api,
  contentUrl,
  opsApi,
  type SearchResult,
  SPEECH_LANGUAGES,
  speechApi,
  type SpeechLanguage,
  type TranscriptAnswer,
  type TranscriptRow,
  type TranscriptSummary,
} from "@/lib/api";
import { dateTime, duration, shortId } from "@/lib/format";
import { usePoll } from "@/lib/use-poll";

const sel = "border border-sand bg-surface px-2 py-1.5 font-mono text-[12.5px]";
const mmss = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

function Quality({ t }: { t: TranscriptRow }) {
  const q = t.quality || {};
  if (q.low_confidence || q.language_supported_well === false)
    return (
      <p className="mt-2 border-l-2 border-ochre bg-surface px-3 py-2 text-[12.5px]">
        Low confidence: language <span className="font-mono">{t.language}</span> (p={t.language_probability.toFixed(2)}), mean log-probability{" "}
        <span className="font-mono">{q.mean_logprob ?? "—"}</span>
        {q.dropped_segments ? `, ${q.dropped_segments} segment(s) dropped as likely hallucinations` : ""}.{" "}
        {q.language_supported_well === false && `The installed ${t.model} model is measured as reliable for English only; other languages need a larger model.`}
      </p>
    );
  return null;
}

function Start({ onStarted }: { onStarted: (jobId: string) => void }) {
  const media = usePoll(api.listMedia, 30000);
  const status = usePoll(speechApi.status, 60000);
  const canRun = useCan("operator");
  const [asset, setAsset] = useState("");
  const [lang, setLang] = useState<SpeechLanguage>("auto");
  const [font, setFont] = useState(20);
  const [error, setError] = useState<string | null>(null);
  const usable = (media.data ?? []).filter((m) => m.audio_codec);
  useEffect(() => {
    if (!asset && usable.length) setAsset(usable[0].id);
  }, [usable, asset]);

  const start = async (type: "transcribe" | "subtitles") => {
    setError(null);
    try {
      const params = type === "transcribe" ? { language: lang } : { language: lang, font_size: font };
      const job = await api.createJobRaw({ type, input_asset_id: asset, params });
      onStarted(job.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  const s = status.data;
  return (
    <Section
      title="Transcribe or subtitle a video"
      note={
        s
          ? s.installed
            ? `Local Whisper "${s.model}" (${s.languages}), beam ${s.beam_size}, up to ${s.max_minutes} min per file. Runs on a worker; nothing leaves this machine.`
            : undefined
          : undefined
      }
    >
      {s && !s.installed && (
        <p className="mb-4 border-l-2 border-ochre bg-surface px-3 py-2 text-[13px]">
          The speech model is not installed. Run <span className="font-mono">./scripts/fetch-model.sh</span> once (about 148 MB, needs internet); afterwards
          everything works offline.
        </p>
      )}
      <div className="flex flex-wrap items-end gap-3">
        <label>
          <span className="eyebrow block">Video with audio</span>
          <select className={`${sel} min-w-[300px]`} value={asset} onChange={(e) => setAsset(e.target.value)}>
            {usable.map((m) => (
              <option key={m.id} value={m.id}>
                {m.original_filename} · {duration(m.duration_s)}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span className="eyebrow block">Language</span>
          <select className={sel} value={lang} onChange={(e) => setLang(e.target.value as SpeechLanguage)}>
            {SPEECH_LANGUAGES.map((l) => (
              <option key={l}>{l}</option>
            ))}
          </select>
        </label>
        <Button onClick={() => start("transcribe")} disabled={!canRun || !asset || !s?.installed}>
          <Mic size={13} aria-hidden /> Transcribe
        </Button>
        <label>
          <span className="eyebrow block">Subtitle size</span>
          <select className={sel} value={font} onChange={(e) => setFont(Number(e.target.value))}>
            {[16, 20, 24, 28].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
        </label>
        <Button variant="secondary" onClick={() => start("subtitles")} disabled={!canRun || !asset || !s?.installed}>
          <Subtitles size={13} aria-hidden /> Burn subtitles into a copy
        </Button>
      </div>
      {!canRun && <p className="mt-2 font-mono text-[11px] text-muted">Starting jobs needs the operator role.</p>}
      <p className="mt-2 font-mono text-[11px] text-muted">
        Measured on this Mac with the base model: 30.8 s of English speech transcribed in 4.3 s on one worker (0.14× real time) and reliable;
        Hindi was detected correctly but written in the wrong script, so non-English results are flagged as low confidence.
      </p>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Section>
  );
}

function JobWatch({ jobId, onDone }: { jobId: string; onDone: (transcriptId: string | null) => void }) {
  const job = usePoll(() => api.job(jobId), 2000, [jobId]);
  const j = job.data;
  const done = useRef(false);
  useEffect(() => {
    if (!j || done.current || !["completed", "failed", "cancelled"].includes(j.status)) return;
    done.current = true;
    if (j.status === "completed" && j.type === "transcribe")
      speechApi.transcripts({ job_id: j.id }).then((r) => onDone(r[0]?.id ?? null));
    else onDone(null);
  }, [j, onDone]);
  if (!j) return null;
  return (
    <div className="mb-6 border border-line bg-surface p-3">
      <div className="mb-1.5 flex justify-between font-mono text-[12px]">
        <Link href={`/jobs/${j.id}`} className="hover:text-terracotta">
          {j.type} job {shortId(j.id)} · {j.status}
        </Link>
        <span>{Math.round(j.progress * 100)}%</span>
      </div>
      <ProgressBar value={j.progress} status={j.status} />
      {j.error && <ErrorNote>{j.error}</ErrorNote>}
      {j.status === "completed" && j.type === "subtitles" && j.output_asset && (
        <div className="mt-3">
          <video src={contentUrl(j.output_asset.id)} controls className="max-h-[320px] w-full bg-ink" />
          <a className="mt-1 inline-block text-[12.5px] text-terracotta underline" href={contentUrl(j.output_asset.id, true)}>
            Download the subtitled video
          </a>
        </div>
      )}
    </div>
  );
}

const TARGETS: Record<string, string> = { en: "English", hi: "Hindi", te: "Telugu", ta: "Tamil", es: "Spanish", fr: "French", de: "German", ja: "Japanese", zh: "Chinese", ar: "Arabic" };

function TranslateControl({ id, from, disabled, onDone }: { id: string; from: string; disabled: boolean; onDone: (tid: string) => void }) {
  const [target, setTarget] = useState(from === "en" ? "es" : "en");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  return (
    <span className="flex items-center gap-1.5">
      <select className={sel} value={target} onChange={(e) => setTarget(e.target.value)} aria-label="Translate to">
        {Object.entries(TARGETS)
          .filter(([k]) => k !== from)
          .map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
      </select>
      <Button
        variant="secondary"
        disabled={disabled || busy}
        onClick={async () => {
          setBusy(true);
          setErr(null);
          try {
            onDone((await opsApi.translate(id, target)).id);
          } catch (e) {
            setErr(e instanceof Error ? e.message : String(e));
          } finally {
            setBusy(false);
          }
        }}
      >
        <Languages size={13} aria-hidden /> {busy ? "Translating with the local model…" : "Translate"}
      </Button>
      {err && <span className="text-[12px] text-terracotta">{err}</span>}
    </span>
  );
}

function Search({ onOpen }: { onOpen: (transcriptId: string, at: number) => void }) {
  const [q, setQ] = useState("");
  const [ai, setAi] = useState(true);
  const [res, setRes] = useState<SearchResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const go = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      setRes(await opsApi.search(q, ai));
    } catch (x) {
      setErr(x instanceof Error ? x.message : String(x));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section title="Search everything that was said" note="Across every transcript. Keyword ranking always; with the local model, related words are added and each top passage gets a yes/no relevance check.">
      <form onSubmit={go} className="flex flex-wrap items-center gap-2">
        <input className="min-w-0 flex-1 border border-sand bg-surface px-3 py-1.5 text-[13.5px]" placeholder="e.g. how much memory does a worker get" maxLength={200} value={q} onChange={(e) => setQ(e.target.value)} />
        <label className="flex items-center gap-1 text-[12.5px]">
          <input type="checkbox" className="accent-terracotta" checked={ai} onChange={(e) => setAi(e.target.checked)} /> use local model
        </label>
        <Button type="submit" disabled={busy || q.trim().length < 2}>
          <SearchIcon size={13} aria-hidden /> {busy ? "Searching…" : "Search"}
        </Button>
      </form>
      {err && <ErrorNote>{err}</ErrorNote>}
      {res && (
        <div className="mt-3">
          <p className="font-mono text-[11px] text-muted">
            {res.method} · {res.passages_searched} passages · stages {res.stages.join(" → ")}
            {res.expansion ? ` · also searched: ${res.expansion.terms.join(", ")}` : ""}
            {res.ai_error ? ` · model unavailable: ${res.ai_error}` : ""}
          </p>
          {res.results.length === 0 ? (
            <Empty>Nothing relevant was found{res.judged_relevant === 0 ? " (the model judged every candidate unrelated)" : ""}.</Empty>
          ) : (
            <ul className="mt-2 space-y-1.5">
              {res.results.map((h, i) => (
                <li key={i}>
                  <button className="text-left text-[13.5px] hover:text-terracotta" onClick={() => onOpen(h.transcript_id, h.start)}>
                    <span className="font-mono text-[12px] text-terracotta">{mmss(h.start)}</span> {h.text}
                  </button>
                  <span className="font-mono text-[11px] text-muted">
                    {" "}
                    · {h.source} · {h.language} · keyword {h.lexical_score}
                    {h.ai_relevant != null ? ` · model: ${h.ai_relevant ? "relevant" : "not confirmed"}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Section>
  );
}

function TranscriptView({ id, seekTo, onTranslated }: { id: string; seekTo?: number; onTranslated: (tid: string) => void }) {
  const t = usePoll(() => speechApi.transcript(id), 60000, [id]);
  const canAsk = useCan("operator");
  const video = useRef<HTMLVideoElement>(null);
  const [now, setNow] = useState(0);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<TranscriptAnswer | null>(null);
  const [summary, setSummary] = useState<TranscriptSummary | null>(null);
  const [busy, setBusy] = useState<"ask" | "sum" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seek = (s: number) => {
    if (video.current) {
      video.current.currentTime = s;
      video.current.play().catch(() => {});
    }
  };
  const run = async (kind: "ask" | "sum") => {
    setBusy(kind);
    setError(null);
    try {
      if (kind === "ask") setAnswer(await speechApi.ask(id, question));
      else setSummary(await speechApi.summary(id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };
  const r = t.data;
  useEffect(() => {
    if (seekTo != null && video.current) {
      const v = video.current;
      const go = () => {
        v.currentTime = seekTo;
      };
      if (v.readyState >= 1) go();
      else v.addEventListener("loadedmetadata", go, { once: true });
    }
  }, [seekTo, r?.id]);
  if (t.error) return <ErrorNote>{t.error}</ErrorNote>;
  if (!r) return <Empty>Loading the transcript…</Empty>;
  return (
    <Section
      title={`Transcript ${shortId(r.id)}`}
      note={
        r.quality?.translated_from
          ? `${r.language} · ${r.segment_count} segments · ${r.word_count} words · machine-translated from ${String(r.quality.source_language)} by the local model (${r.model}); timings kept from the original`
          : `${r.language} (p=${r.language_probability.toFixed(2)}) · ${r.segment_count} segments · ${r.word_count} words · ${duration(r.duration_s)} of audio transcribed in ${r.processing_s.toFixed(1)} s (${r.realtime_factor?.toFixed(2)}× real time) · ${r.model}`
      }
      aside={
        <div className="flex flex-wrap items-center gap-1.5">
          <TranslateControl id={r.id} from={r.language} disabled={!canAsk || !r.segment_count} onDone={onTranslated} />
          {(["srt", "vtt", "txt", "json"] as const).map((f) => (
            <a key={f} href={speechApi.downloadUrl(r.id, f)} className="inline-flex items-center gap-1 border border-sand bg-surface px-2 py-1 font-mono text-[11.5px] hover:border-muted/60">
              <Download size={11} aria-hidden /> {f}
            </a>
          ))}
        </div>
      }
    >
      <Quality t={r} />
      <div className="mt-4 grid gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div>
          <video ref={video} src={contentUrl(r.asset_id)} controls className="w-full bg-ink" onTimeUpdate={(e) => setNow(e.currentTarget.currentTime)} />
          <div className="mt-4 space-y-3">
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" onClick={() => run("sum")} disabled={!canAsk || busy !== null || !r.segment_count}>
                <Sparkles size={13} aria-hidden /> {busy === "sum" ? "Summarising with the local model…" : "Summary and chapters"}
              </Button>
            </div>
            {summary && (
              <div className="border-l-2 border-sand pl-3 text-[13px]">
                <p>{summary.summary}</p>
                {summary.topics.length > 0 && <p className="mt-1 font-mono text-[11.5px] text-muted">{summary.topics.join(" · ")}</p>}
                <ol className="mt-2 space-y-0.5">
                  {summary.chapters.map((c) => (
                    <li key={c.seconds}>
                      <button className="font-mono text-[12px] text-terracotta hover:underline" onClick={() => seek(c.seconds)}>
                        {c.at}
                      </button>{" "}
                      {c.title}
                    </li>
                  ))}
                </ol>
                {summary.dropped_chapters && summary.dropped_chapters.length > 0 && (
                  <p className="mt-1 font-mono text-[11px] text-muted">
                    {summary.dropped_chapters.length} proposed chapter(s) rejected by the backend ({summary.dropped_chapters.map((d) => d.reason).join(", ")}).
                  </p>
                )}
                <p className="mt-1 font-mono text-[10.5px] text-muted">
                  {summary.model} · {((summary.latency_ms ?? 0) / 1000).toFixed(1)} s{summary.partial_context ? " · based on a sample of the transcript (too long for one call)" : ""}
                </p>
              </div>
            )}
            <form
              className="flex gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (question.trim().length >= 2) run("ask");
              }}
            >
              <input
                className="min-w-0 flex-1 border border-sand bg-surface px-3 py-1.5 text-[13.5px]"
                placeholder="Ask about what was said…"
                maxLength={400}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                disabled={!canAsk}
              />
              <Button type="submit" disabled={!canAsk || busy !== null || question.trim().length < 2 || !r.segment_count}>
                <MessageSquareText size={13} aria-hidden /> {busy === "ask" ? "Thinking…" : "Ask"}
              </Button>
            </form>
            {!canAsk && <p className="font-mono text-[11px] text-muted">Summaries and questions need the operator role.</p>}
            {answer && (
              <div className="border-l-2 border-sand pl-3 text-[13px]">
                <p className={answer.found ? "" : "text-muted"}>{answer.answer}</p>
                <ul className="mt-2 space-y-1">
                  {answer.citations.map((c, i) => (
                    <li key={i} className="flex items-start gap-1.5 text-[12.5px]">
                      {c.verified ? <CheckCircle2 size={13} className="mt-0.5 shrink-0 text-sage" aria-label="verified" /> : <XCircle size={13} className="mt-0.5 shrink-0 text-terracotta" aria-label="not verified" />}
                      <span>
                        {c.seconds != null ? (
                          <button className="font-mono text-terracotta hover:underline" onClick={() => seek(c.seconds!)}>
                            {c.at}
                          </button>
                        ) : (
                          <span className="font-mono">{c.at}</span>
                        )}{" "}
                        “{c.quote}”{!c.verified && c.reason && <span className="text-muted"> — {c.reason}</span>}
                      </span>
                    </li>
                  ))}
                </ul>
                <p className="mt-1 font-mono text-[10.5px] text-muted">
                  {answer.verified_citations ?? 0}/{answer.citations.length} citations found in the transcript · {answer.model} ·{" "}
                  {((answer.latency_ms ?? 0) / 1000).toFixed(1)} s{answer.partial_context ? ` · searched ${answer.segments_sent} of ${answer.segments_total} segments` : ""}
                </p>
              </div>
            )}
            {error && <ErrorNote>{error}</ErrorNote>}
          </div>
        </div>
        <ol className="max-h-[560px] space-y-px overflow-y-auto border-y border-line">
          {r.segments?.length ? (
            r.segments.map((s, i) => {
              const active = now >= s.start && now < s.end;
              return (
                <li key={i}>
                  <button onClick={() => seek(s.start)} className={`grid w-full grid-cols-[52px_1fr] gap-2 px-2 py-1.5 text-left text-[13.5px] ${active ? "bg-surface" : "hover:bg-surface/60"}`}>
                    <span className={`font-mono text-[11.5px] ${active ? "text-terracotta" : "text-muted"}`}>{mmss(s.start)}</span>
                    <span>{s.text}</span>
                  </button>
                </li>
              );
            })
          ) : (
            <Empty>No speech was detected.</Empty>
          )}
        </ol>
      </div>
    </Section>
  );
}

function Workspace() {
  const params = useSearchParams();
  const router = useRouter();
  const list = usePoll(() => speechApi.transcripts(), 10000);
  const [jobId, setJobId] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  // Arriving from a job page (?job=) or a direct link (?transcript=)
  useEffect(() => {
    const t = params.get("transcript");
    const j = params.get("job");
    if (t) setOpen(t);
    else if (j) speechApi.transcripts({ job_id: j }).then((r) => r[0] && setOpen(r[0].id));
  }, [params]);

  const selected = open ?? list.data?.[0]?.id ?? null;
  const [seek, setSeek] = useState<number | undefined>(undefined);
  return (
    <>
      <PageHeader
        index="11 — AI Workspace"
        title="What was said"
        lede="Local speech-to-text with Whisper, burned-in subtitles, and answers grounded in the transcript. The model runs on RenderGrid's own workers and the local Ollama model; citations are checked against the transcript before you see them."
      />
      <Search
        onOpen={(tid, at) => {
          setOpen(tid);
          setSeek(at);
        }}
      />
      <Start onStarted={(id) => setJobId(id)} />
      {jobId && (
        <JobWatch
          key={jobId}
          jobId={jobId}
          onDone={(tid) => {
            list.refresh();
            if (tid) {
              setOpen(tid);
              router.replace(`/workspace?transcript=${tid}`);
            }
          }}
        />
      )}
      <Section title="Transcripts">
        {list.error && <ErrorNote>{list.error}</ErrorNote>}
        {list.data && list.data.length === 0 && <Empty>No transcripts yet.</Empty>}
        <ul className="divide-y divide-line border-y border-line">
          {list.data?.map((t) => (
            <li key={t.id}>
              <button
                className={`flex w-full flex-wrap items-baseline gap-x-4 px-2 py-2 text-left text-[13px] hover:bg-surface ${selected === t.id ? "bg-surface" : ""}`}
                onClick={() => setOpen(t.id)}
              >
                <span className="font-medium">{t.source}</span>
                <span className="font-mono text-[12px] text-muted">
                  {t.language} · {t.segment_count} segments · {duration(t.duration_s)} · {dateTime(t.created_at)}
                </span>
                {t.quality?.low_confidence && <span className="font-mono text-[11px] text-ochre">low confidence</span>}
                <span className="w-full truncate text-[12.5px] text-muted">{t.preview}</span>
              </button>
            </li>
          ))}
        </ul>
      </Section>
      {selected && (
        <TranscriptView
          key={selected}
          id={selected}
          seekTo={seek}
          onTranslated={(tid) => {
            list.refresh();
            setOpen(tid);
            setSeek(undefined);
          }}
        />
      )}
    </>
  );
}

export default function WorkspacePage() {
  return (
    <Suspense>
      <Workspace />
    </Suspense>
  );
}
