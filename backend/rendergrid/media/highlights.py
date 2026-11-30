"""Highlight scoring from measured signals — an explainable heuristic, not a learned model.

For every window of ``clip_seconds`` (starting each second) three signals are measured:
  audio   mean RMS level of the audio in the window (louder = livelier)
  cuts    sum of scene-change scores inside the window (visual activity)
  speech  words spoken per second in the window (only if the file was transcribed)
Each signal is standardised (z-score) across the whole video, combined with fixed weights, and the
best non-overlapping windows are kept. Every highlight records which signals made it stand out."""

import statistics

WEIGHTS = {"audio": 0.45, "cuts": 0.35, "speech": 0.20}


def _z(values: list[float]) -> list[float]:
    if len(values) < 2:
        return [0.0] * len(values)
    mu, sd = statistics.fmean(values), statistics.pstdev(values)
    return [0.0 if sd == 0 else (v - mu) / sd for v in values]


def score_windows(duration: float, scenes: list[dict], energy: list[float], segments: list[dict] | None,
                  clip_seconds: int, count: int) -> list[dict]:
    clip = max(1, int(clip_seconds))
    last = int(max(0.0, duration - clip))
    starts = list(range(0, last + 1)) or [0]
    feats: dict[str, list[float]] = {"audio": [], "cuts": [], "speech": []}
    for s in starts:
        e = energy[s:s + clip]
        feats["audio"].append(statistics.fmean(e) if e else -120.0)
        feats["cuts"].append(sum(c["score"] for c in scenes if s <= c["time_s"] < s + clip))
        if segments:
            words = 0.0
            for seg in segments:
                overlap = min(seg["end"], s + clip) - max(seg["start"], s)
                if overlap > 0:
                    length = max(seg["end"] - seg["start"], 0.1)
                    words += len(seg["text"].split()) * overlap / length
            feats["speech"].append(words / clip)
        else:
            feats["speech"].append(0.0)
    z = {k: _z(v) for k, v in feats.items()}
    used = {k: w for k, w in WEIGHTS.items() if any(z[k])}   # a flat signal carries no information
    total = sum(used.values()) or 1.0
    scored = []
    for i, s in enumerate(starts):
        score = sum(w * z[k][i] for k, w in used.items()) / total
        reasons = [k for k in used if z[k][i] >= 0.5]
        scored.append({"start": float(s), "end": float(min(duration, s + clip)), "score": round(score, 3),
                       "reasons": reasons, "audio_db": round(feats["audio"][i], 1),
                       "cut_score": round(feats["cuts"][i], 1), "words_per_s": round(feats["speech"][i], 2)})
    chosen: list[dict] = []
    for cand in sorted(scored, key=lambda c: -c["score"]):
        if all(cand["end"] + 1 <= c["start"] or cand["start"] >= c["end"] + 1 for c in chosen):
            chosen.append(cand)
        if len(chosen) >= count:
            break
    return sorted(chosen, key=lambda c: c["start"])


def retime(segments: list[dict], windows: list[dict]) -> list[dict]:
    """Map transcript segments into the timeline of the concatenated windows (for short videos)."""
    out, offset = [], 0.0
    for w in windows:
        for seg in segments:
            a, b = max(seg["start"], w["start"]), min(seg["end"], w["end"])
            if b - a >= 0.3:
                out.append({"start": round(offset + a - w["start"], 2), "end": round(offset + b - w["start"], 2),
                            "text": seg["text"]})
        offset += w["end"] - w["start"]
    return out
