"""Download a pinned speech model into the rg-models volume (needs internet once).

    ./scripts/fetch-model.sh            (runs: python -m rendergrid.speech.fetch --dest /models-rw)

Files are streamed to a temporary name, hashed, checked against the published SHA-256 where one
exists, and only then moved into place; a manifest records every file's size and hash. Workers
mount the volume read-only and never need the network."""

import argparse
import hashlib
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from rendergrid.speech.catalog import MANIFEST, MODELS, ModelSpec, installed, model_dir

BASE_URL = "https://huggingface.co"


class FetchError(Exception):
    pass


def fetch(spec: ModelSpec, root: Path, client: httpx.Client | None = None, log=print) -> dict:
    if installed(root, spec.name):
        log(f"{spec.name} is already installed in {model_dir(root, spec.name)}")
        return json.loads((model_dir(root, spec.name) / MANIFEST).read_text())
    dest = model_dir(root, spec.name)
    tmp = dest.with_name(dest.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    http = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30, read=120))
    files = {}
    try:
        for name in spec.files:
            url = f"{BASE_URL}/{spec.repo}/resolve/{spec.revision}/{name}"
            h, size = hashlib.sha256(), 0
            with http.stream("GET", url) as r:
                if r.status_code != 200:
                    raise FetchError(f"{name}: HTTP {r.status_code}")
                with (tmp / name).open("wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                        h.update(chunk)
                        size += len(chunk)
            digest = h.hexdigest()
            want = spec.sha256.get(name)
            if want and digest != want:
                raise FetchError(f"{name}: SHA-256 {digest} does not match the published {want}")
            files[name] = {"size": size, "sha256": digest, "verified_against_published": bool(want)}
            log(f"  {name}: {size:,} bytes, sha256 {digest[:16]}…{' (matches published hash)' if want else ''}")
        manifest = {"model": spec.name, "repo": spec.repo, "revision": spec.revision, "files": files,
                    "fetched_at": datetime.now(UTC).isoformat(), "languages": spec.languages}
        (tmp / MANIFEST).write_text(json.dumps(manifest, indent=1))
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
        return manifest
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        if client is None:
            http.close()


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m rendergrid.speech.fetch")
    ap.add_argument("--model", default="base", choices=sorted(MODELS))
    ap.add_argument("--dest", default="/models-rw", type=Path)
    args = ap.parse_args()
    spec = MODELS[args.model]
    print(f"Fetching {spec.repo}@{spec.revision[:12]} (~{spec.size_bytes / 1e6:.0f} MB) into {args.dest}")
    try:
        m = fetch(spec, args.dest)
    except (FetchError, httpx.HTTPError) as exc:
        sys.exit(f"fetch failed: {exc}")
    print(f"installed {m['model']} ({sum(f['size'] for f in m['files'].values()):,} bytes)")


if __name__ == "__main__":
    main()
