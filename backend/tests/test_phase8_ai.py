"""Phase 8 AI media: transcript search and subtitle translation (fake model for determinism;
the live behaviour with qwen2.5:3b is measured in the Phase 8 report)."""

import uuid

from conftest import new_client
from rendergrid import storage
from rendergrid.models import MediaAsset, Transcript
from rendergrid.speech import search as s_svc
from rendergrid.speech.translate import script_ratio
from test_ai import FakeOllama  # noqa: F401
from test_ai import ollama  # noqa: F401

V1 = "/api/v1"
SEGS = [{"start": 0.0, "end": 4.0, "text": "Welcome to the platform."},
        {"start": 4.0, "end": 9.0, "text": "Each worker has one gigabyte of memory."},
        {"start": 9.0, "end": 14.0, "text": "If the worker crashes its task is released."},
        {"start": 14.0, "end": 19.0, "text": "Videos can be stored in a private bucket."}]


def transcript(db, client, sample_video) -> Transcript:
    with sample_video.open("rb") as f:
        a = client.post(f"{V1}/media", files={"file": ("talk.mp4", f, "video/mp4")}).json()
    rel = f"jobs/{uuid.uuid4()}"
    storage.resolve(rel).mkdir(parents=True)
    t = Transcript(asset_id=uuid.UUID(a["id"]), language="en", language_probability=0.99, duration_s=19.0, model="base",
                   segments=SEGS, text=" ".join(s["text"] for s in SEGS), word_count=30, processing_s=2.0, files_rel=rel)
    db.add(t)
    db.commit()
    return t


def test_bm25_ranks_exact_words_without_any_model(client, db, sample_video):
    transcript(db, client, sample_video)
    r = client.get(f"{V1}/search", params={"q": "gigabyte memory", "ai": "false"}).json()
    assert r["stages"] == ["bm25"] and "gigabyte" in r["results"][0]["text"]
    assert "no embedding model" in r["method"]
    assert client.get(f"{V1}/search", params={"q": "x"}).status_code == 422


def test_expansion_and_yes_no_check_find_meaning_not_just_words(client, db, sample_video, ollama):  # noqa: F811
    transcript(db, client, sample_video)
    ollama.structured = [{"terms": ["crash", "crashes", "error"], "paraphrase": "what if something breaks"}] + \
                        [{"relevant": i == 0} for i in range(8)]
    r = client.get(f"{V1}/search", params={"q": "what happens after a failure"}).json()
    assert r["stages"] == ["bm25", "expansion", "rerank"] and r["judged_relevant"] == 1
    assert "crashes" in r["results"][0]["text"] and r["results"][0]["ai_relevant"] is True
    assert all(c["lexical_score"] > 0 or c.get("ai_relevant") for c in r["results"])  # padding the model rejected is gone


def test_search_degrades_to_keywords_when_the_model_is_down(client, db, sample_video, ollama):  # noqa: F811
    transcript(db, client, sample_video)
    ollama.down = True
    r = client.get(f"{V1}/search", params={"q": "private bucket"}).json()
    assert r["stages"] == ["bm25"] and r["ai_error"] and "bucket" in r["results"][0]["text"]


def test_translation_keeps_timings_and_checks_the_script(client, db, sample_video, ollama):  # noqa: F811
    t = transcript(db, client, sample_video)
    ollama.structured = [{f"line{i + 1}": f"Línea número {i + 1} traducida" for i in range(4)}]
    r = client.post(f"{V1}/ai/transcripts/{t.id}/translate", json={"target": "es"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert [(s["start"], s["end"]) for s in out["segments"]] == [(s["start"], s["end"]) for s in SEGS]
    assert out["language"] == "es" and out["quality"]["low_confidence"] is False
    srt = client.get(f"{V1}/transcripts/{out['id']}/download?format=srt").text
    assert srt.startswith("1\n00:00:00,000 --> 00:00:04,000\nLínea número 1")
    # A chunk with a missing line falls back to line-by-line translation.
    ollama.structured = [{"line1": "uno", "line2": "", "line3": "tres", "line4": "cuatro"}] * 2 + \
                        [{"translation": f"bonjour {i}"} for i in range(4)]
    r = client.post(f"{V1}/ai/transcripts/{t.id}/translate", json={"target": "fr"}).json()
    assert [s["text"] for s in r["segments"]] == [f"bonjour {i}" for i in range(4)]
    # A model that cannot produce a line: nothing is saved.
    before = db.query(Transcript).count()
    ollama.structured = [{"line1": ""}] * 2 + [{"translation": ""}] * 2
    bad = client.post(f"{V1}/ai/transcripts/{t.id}/translate", json={"target": "de"})
    assert bad.status_code == 422 and db.query(Transcript).count() == before
    assert client.post(f"{V1}/ai/transcripts/{t.id}/translate", json={"target": "en"}).status_code == 422
    with new_client("viewer-t", "viewer") as v:
        assert v.post(f"{V1}/ai/transcripts/{t.id}/translate", json={"target": "es"}).status_code == 403


def test_script_ratio_flags_half_translated_text():
    assert script_ratio("यदि काम रुक जाता है", "hi") > 0.95
    assert script_ratio("यह S3 bucket storage है", "hi") < 0.6
    assert script_ratio("Si el contenedor se cae", "es") == 1.0


def test_invented_commentary_is_removed_or_redone(client, db, sample_video, ollama):  # noqa: F811
    t = transcript(db, client, sample_video)
    ollama.structured = [{"line1": "Bienvenido a la plataforma. Nota: 'plataforma' puede significar sistema.",
                          "line2": "Cada trabajador tiene un gigabyte de memoria.",
                          "line3": "Si el trabajador falla, su tarea se libera. " * 6,     # padded: redone alone
                          "line4": "Los vídeos se pueden guardar en un bucket privado."},
                         {"translation": "Si el trabajador falla, su tarea se libera."}]
    out = client.post(f"{V1}/ai/transcripts/{t.id}/translate", json={"target": "es"}).json()
    texts = [s["text"] for s in out["segments"]]
    assert texts[0] == "Bienvenido a la plataforma." and texts[2] == "Si el trabajador falla, su tarea se libera."
