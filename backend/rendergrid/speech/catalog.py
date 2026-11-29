"""The speech models RenderGrid knows how to fetch, pinned to an exact repository revision.
Only the files listed are downloaded; the large weights file is checked against the SHA-256
Hugging Face publishes for it, and every file's hash is recorded in a manifest."""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelSpec:
    name: str
    repo: str
    revision: str            # immutable commit of the model repository
    files: tuple[str, ...]
    sha256: dict[str, str]   # published hashes (LFS files)
    size_bytes: int
    languages: str


MODELS = {
    "base": ModelSpec(
        name="base", repo="Systran/faster-whisper-base",
        revision="ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        files=("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"),
        sha256={"model.bin": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"},
        size_bytes=147_900_000, languages="multilingual (99 languages, auto-detected)"),
}

MANIFEST = "manifest.json"


def model_dir(root: Path, name: str) -> Path:
    return root / "whisper" / name


def installed(root: Path, name: str) -> dict | None:
    """The manifest of an installed, complete model — or None."""
    d = model_dir(root, name)
    try:
        m = json.loads((d / MANIFEST).read_text())
    except (OSError, ValueError):
        return None
    spec = MODELS.get(name)
    if spec is None or m.get("revision") != spec.revision:
        return None
    for f in spec.files:
        info = m.get("files", {}).get(f)
        p = d / f
        if not info or not p.is_file() or p.stat().st_size != info["size"]:
            return None
    return m
