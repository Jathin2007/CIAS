"""Natural language → workflow draft. The model drafts; the backend validates.

The draft is a candidate only: it passes through the same validation as a
hand-written workflow (services.workflows.plan), plus a deterministic cross-check
against the words of the request, and it runs only after the user approves it.
"""

from pydantic import ValidationError
from sqlalchemy.orm import Session

from rendergrid.ai import client
from rendergrid.ai.context import clean
from rendergrid.models import MediaAsset
from rendergrid.schemas import PARAMS_BY_TYPE
from rendergrid.services import workflows

MAX_PROMPT = 500

SYSTEM = """You convert a user's request into a RenderGrid workflow (JSON). Available operations:
- compress: re-encode the video as H.264/AAC MP4. Params: crf 18-36 (higher = smaller file; 28 normal, 31 for "small"),
  preset one of ultrafast, superfast, veryfast, faster, fast, medium, slow (veryfast is a good default),
  max_height one of 240, 360, 480, 720, 1080 — THIS is how to resize / convert resolution (e.g. "720p" → max_height 720),
  audio_bitrate_k one of 64, 96, 128, 160.
- trim: keep the part from start_s to end_s seconds (re-encoded). Params: start_s, end_s.
- extract_audio: save only the audio track. Params: format "m4a" or "mp3", bitrate_k one of 64, 96, 128, 160, 192.
- thumbnail: save ONE still JPEG image at at_s seconds. Params: at_s, width 320, 640 or 1280. It does NOT resize videos.
- transcribe: speech to text with the local Whisper model; writes a transcript and SRT/VTT subtitle files, NOT a
  video. Params: language "auto" (default) or a code such as "en", "hi", "te".
- subtitles: burn subtitles (from speech) into the video picture; output is a video. Params: language "auto",
  font_size 16, 20, 24 or 28, crf 18-36. Use it when the user asks for subtitles or captions ON the video.
  If they only want a subtitle FILE or a transcript, use transcribe.
- convert: change the container/codec. Params: format "webm", "mkv", "mov", "mp4_hevc" or "gif" (GIF keeps 15 s),
  max_height (optional), quality "high", "balanced" or "small".
- watermark: draw a short text on the video. Params: text (≤60 chars), position top_left/top_right/bottom_left/
  bottom_right/center, font_size 18/24/32/40/48, opacity 0.2–1.0.
- hls: adaptive streaming renditions. Params: renditions (up to 3 of 240,360,480,720,1080), segment_seconds 2–10.
- short: a short video from the best moments. Params: max_seconds 6–60, clip_seconds 2–10, vertical true/false,
  subtitles true/false.
- scenes: detect scene cuts (a report). Params: threshold 4–50.  highlights: pick the best moments (a report).
  Params: count 1–8, clip_seconds 2–15.
- unsupported: anything else (merging several videos, image/logo overlays, translation, upscaling…). Add one step
  with op "unsupported" and "requested" saying what was asked. Never substitute another operation.
Rules:
- Each step has a short lowercase id (s1, s2…) and an input: "source" (the uploaded video) or the id of an earlier step
  whose output it processes (e.g. compress the trimmed clip → input "s1").
- Combine resizing and compression into ONE compress step.
- Only include operations the user asked for. Use as few steps as possible.
- mode: "economy" if the user wants minimum resources / cheap / not urgent; "turbo" if fast / urgent; otherwise "balanced".
- note: one short sentence saying why the step exists."""

EXAMPLE_USER = 'Video: 95.0 s, 1920x1080, has audio.\nRequest: "Cut the first 30 seconds, make it 480p and save a thumbnail at 5 seconds"'
EXAMPLE_ASSISTANT = ('{"name":"Clip, 480p, thumbnail","mode":"balanced","steps":['
                     '{"id":"s1","op":"trim","input":"source","params":{"start_s":0,"end_s":30},"note":"Keep the first 30 seconds.","requested":""},'
                     '{"id":"s2","op":"compress","input":"s1","params":{"max_height":480,"crf":28,"preset":"veryfast"},"note":"Resize the clip to 480p.","requested":""},'
                     '{"id":"s3","op":"thumbnail","input":"source","params":{"at_s":5,"width":640},"note":"Still image at 5 s.","requested":""}]}')

PARAM_PROPS = {
    "crf": {"type": "integer"}, "preset": {"type": "string"}, "max_height": {"type": "integer"},
    "audio_bitrate_k": {"type": "integer"}, "start_s": {"type": "number"}, "end_s": {"type": "number"},
    "format": {"type": "string"}, "bitrate_k": {"type": "integer"}, "at_s": {"type": "number"}, "width": {"type": "integer"},
}
SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "mode": {"type": "string", "enum": ["economy", "balanced", "turbo"]},
        "steps": {"type": "array", "minItems": 1, "maxItems": workflows.MAX_STEPS, "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "op": {"type": "string", "enum": [*workflows.SUPPORTED_OPS, "unsupported"]},
                "input": {"type": "string"},
                "params": {"type": "object", "properties": PARAM_PROPS},
                "note": {"type": "string"},
                "requested": {"type": "string"},
            },
            "required": ["id", "op", "input", "params", "note", "requested"],
        }},
    },
    "required": ["name", "mode", "steps"],
}


def _tidy(raw: dict) -> tuple[dict, list[dict]]:
    """Drop parameters that do not belong to a step's operation (a small model often
    mixes them up) and report each removal, instead of failing the whole draft."""
    notes = []
    for i, step in enumerate(raw.get("steps") or []):
        if not isinstance(step, dict):
            continue
        step["id"] = clean(str(step.get("id") or f"s{i + 1}"), 16).lower().replace(" ", "_") or f"s{i + 1}"
        step["note"] = clean(step.get("note"), 200)
        step["requested"] = clean(step.get("requested"), 120)
        model = PARAMS_BY_TYPE.get(step.get("op"))
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        if model is None:
            step["params"] = {}
            continue
        allowed = set(model.model_fields)
        dropped = sorted(k for k in params if k not in allowed)
        step["params"] = {k: v for k, v in params.items() if k in allowed}
        if dropped:
            notes.append({"step": step["id"], "message": f"Ignored parameter(s) {', '.join(dropped)} not used by {step['op']}"})
    raw["name"] = clean(raw.get("name") or "Workflow", 80) or "Workflow"
    return raw, notes


def draft(db: Session, prompt: str, asset: MediaAsset) -> dict:
    prompt = clean(prompt, MAX_PROMPT)
    facts = (f"Video: {asset.duration_s or 0:.1f} s, {asset.width}x{asset.height}, "
             f"{'has audio' if asset.audio_codec else 'no audio'}.")
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": EXAMPLE_USER}, {"role": "assistant", "content": EXAMPLE_ASSISTANT},
            {"role": "user", "content": f'{facts}\nRequest: "{prompt}"'}]
    raw, row = client.chat_json("workflow", msgs, SCHEMA, num_predict=700, temperature=0.1,
                                data={"prompt": prompt, "asset_id": str(asset.id)})
    raw, tidy_notes = _tidy(raw)
    try:
        wf = workflows.WorkflowIn.model_validate(raw)
    except ValidationError as exc:
        return {"interaction_id": str(row.id), "latency_ms": row.latency_ms, "raw": raw, "workflow": None,
                "validation": {"valid": False, "warnings": [],
                               "errors": [{"step": None, "message": f"Draft does not match the workflow schema: "
                                                                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}"}
                                          for e in exc.errors()[:5]]},
                "estimate": None}
    result = workflows.plan(db, wf, asset, prompt=prompt)
    result["validation"]["warnings"] = tidy_notes + result["validation"]["warnings"]
    return {"interaction_id": str(row.id), "latency_ms": row.latency_ms, "model": row.model, **result}
