"""Ollama client for the native macOS Ollama install.

* One model call at a time (process-wide semaphore): on a 16 GB laptop, parallel
  inference competes with transcoding for memory and the GPU.
* Bounded context (num_ctx 4096), bounded answers, a timeout and a keep-alive.
* Every call — successful, invalid, failed, busy or unreachable — is recorded in
  `ai_interactions` (latency, model load time, sizes, token count) for audit and
  for the AI-latency metric.
* Structured calls pass a JSON schema as Ollama's `format`, then the caller still
  validates the result with Pydantic. The model's output is never trusted as-is.
"""

import json
import threading
import time
from collections.abc import Iterator

import httpx

from rendergrid.config import get_settings
from rendergrid.db import SessionLocal
from rendergrid.models import AIInteraction


class AIError(Exception):
    status = "error"


class AIUnavailable(AIError):
    status = "unavailable"


class AIBusy(AIError):
    status = "busy"


class AIInvalidOutput(AIError):
    status = "invalid"


_slot = threading.BoundedSemaphore(1)
_transport: httpx.BaseTransport | None = None  # tests inject a fake Ollama here


def _http(timeout: float) -> httpx.Client:
    s = get_settings()
    return httpx.Client(base_url=s.ollama_url, timeout=httpx.Timeout(timeout, connect=3.0), transport=_transport)


def record(kind: str, status: str, *, latency_ms: float | None = None, load_ms: float | None = None,
           prompt_chars: int = 0, response_chars: int = 0, eval_count: int | None = None,
           error: str | None = None, data: dict | None = None, model: str | None = None) -> AIInteraction:
    with SessionLocal() as db:
        row = AIInteraction(kind=kind, model=model or get_settings().ollama_model, status=status,
                            latency_ms=latency_ms, load_ms=load_ms, prompt_chars=prompt_chars,
                            response_chars=response_chars, eval_count=eval_count, error=error, data=data or {})
        db.add(row)
        db.commit()
        db.refresh(row)
        return row


class Slot:
    """Context manager for the single AI slot."""

    def __enter__(self):
        if not _slot.acquire(timeout=get_settings().ai_queue_wait_seconds):
            raise AIBusy("The local model is busy with another request; try again shortly.")
        return self

    def __exit__(self, *exc):
        _slot.release()


def _body(messages: list[dict], *, fmt: dict | None, stream: bool, num_predict: int, temperature: float) -> dict:
    s = get_settings()
    body = {"model": s.ollama_model, "messages": messages, "stream": stream, "keep_alive": s.ai_keep_alive,
            "options": {"num_ctx": s.ai_num_ctx, "temperature": temperature, "num_predict": num_predict}}
    if fmt is not None:
        body["format"] = fmt
    return body


def _prompt_chars(messages: list[dict]) -> int:
    return sum(len(m.get("content", "")) for m in messages)


def chat_json(kind: str, messages: list[dict], schema: dict, *, num_predict: int = 600,
              temperature: float = 0.1, data: dict | None = None) -> tuple[dict, AIInteraction]:
    """Schema-constrained call. Returns (parsed JSON, interaction). Raises AIError subclasses."""
    started = time.perf_counter()
    try:
        with Slot(), _http(get_settings().ai_timeout_seconds) as http:
            r = http.post("/api/chat", json=_body(messages, fmt=schema, stream=False,
                                                    num_predict=num_predict, temperature=temperature))
            r.raise_for_status()
            body = r.json()
    except AIBusy as exc:
        record(kind, "busy", error=str(exc), prompt_chars=_prompt_chars(messages), data=data)
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        record(kind, "unavailable", error=exc.__class__.__name__, prompt_chars=_prompt_chars(messages), data=data)
        raise AIUnavailable("Ollama is not reachable; AI features are offline (media processing is unaffected).") from exc
    except (httpx.HTTPError, ValueError) as exc:
        record(kind, "error", error=f"{exc.__class__.__name__}: {exc}"[:500], prompt_chars=_prompt_chars(messages), data=data)
        raise AIError(f"The local model call failed: {exc.__class__.__name__}") from exc
    latency = (time.perf_counter() - started) * 1000
    content = (body.get("message") or {}).get("content", "")
    meta = dict(latency_ms=round(latency, 1), load_ms=round(body.get("load_duration", 0) / 1e6, 1),
                prompt_chars=_prompt_chars(messages), response_chars=len(content), eval_count=body.get("eval_count"))
    try:
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError("not a JSON object")
    except ValueError as exc:
        record(kind, "invalid", error=f"unparseable JSON: {exc}", data={**(data or {}), "raw": content[:1000]}, **meta)
        raise AIInvalidOutput("The model returned malformed JSON.") from exc
    row = record(kind, "ok", data={**(data or {}), "raw": content[:4000]}, **meta)
    return parsed, row


def chat_stream(kind: str, messages: list[dict], *, num_predict: int | None = None,
                temperature: float = 0.2, data: dict | None = None) -> Iterator[dict]:
    """Stream an answer. Yields {"token": str} items, then a final {"done": interaction}."""
    s = get_settings()
    started = time.perf_counter()
    text: list[str] = []
    final: dict = {}
    try:
        with Slot(), _http(s.ai_timeout_seconds) as http:
            with http.stream("POST", "/api/chat", json=_body(
                    messages, fmt=None, stream=True, num_predict=num_predict or s.ai_max_answer_tokens,
                    temperature=temperature)) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    piece = (chunk.get("message") or {}).get("content", "")
                    if piece:
                        text.append(piece)
                        yield {"token": piece}
                    if chunk.get("done"):
                        final = chunk
    except AIBusy as exc:
        record(kind, "busy", error=str(exc), prompt_chars=_prompt_chars(messages), data=data)
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        record(kind, "unavailable", error=exc.__class__.__name__, prompt_chars=_prompt_chars(messages), data=data)
        raise AIUnavailable("Ollama is not reachable; AI features are offline (media processing is unaffected).") from exc
    except (httpx.HTTPError, ValueError) as exc:
        record(kind, "error", error=f"{exc.__class__.__name__}: {exc}"[:500], prompt_chars=_prompt_chars(messages),
               response_chars=len("".join(text)), data=data)
        raise AIError(f"The local model call failed: {exc.__class__.__name__}") from exc
    answer = "".join(text)
    row = record(kind, "ok", latency_ms=round((time.perf_counter() - started) * 1000, 1),
                 load_ms=round(final.get("load_duration", 0) / 1e6, 1), prompt_chars=_prompt_chars(messages),
                 response_chars=len(answer), eval_count=final.get("eval_count"),
                 data={**(data or {}), "answer": answer[:4000]})
    yield {"done": row}


def get_json(path: str, timeout: float = 3.0) -> dict:
    try:
        with _http(timeout) as http:
            r = http.get(path)
            r.raise_for_status()
            return r.json()
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise AIUnavailable("Ollama is not reachable") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise AIError(f"Ollama request failed: {exc.__class__.__name__}") from exc


def unload(model: str) -> None:
    """Ask Ollama to free a model's memory now (keep_alive 0). Never deletes a model."""
    try:
        with _http(30.0) as http:
            http.post("/api/generate", json={"model": model, "keep_alive": 0}).raise_for_status()
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise AIUnavailable("Ollama is not reachable") from exc
