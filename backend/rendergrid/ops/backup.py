"""Database backups in S3 (hybrid mode), through the same least-privilege app role and checksum
discipline as media: SHA-256 verified by S3 on upload, stored as metadata, re-hashed on download.

    python -m rendergrid.ops.backup upload /backups/<name>.dump
    python -m rendergrid.ops.backup list
    python -m rendergrid.ops.backup download <name>.dump /backups/<name>.dump
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from rendergrid.cloud.object_store import S3ObjectStore, StoreError, get_store

SUBDIR = "backups/postgres/"
NAME = re.compile(r"^rendergrid-\d{8}T\d{6}Z\.dump$")


def _store() -> S3ObjectStore:
    store = get_store()
    if not isinstance(store, S3ObjectStore):
        sys.exit("S3 is not configured (RG_STORAGE_MODE=local); backups stay in ./backups only")
    return store


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def upload(path: Path) -> dict:
    if not NAME.match(path.name):
        sys.exit(f"unexpected backup name {path.name!r}")
    store = _store()
    digest = sha256(path)
    obj = store.put_file(path, f"{store.prefix}{SUBDIR}{path.name}", digest, "application/octet-stream")
    return {"key": obj.key, "version_id": obj.version_id, "bytes": obj.size, "sha256": digest,
            "s3_checksum_verified": bool(obj.checksum)}


def listing() -> list[dict]:
    store = _store()
    out = []
    for o in store.list_objects(SUBDIR):
        head = store.s3.head_object(Bucket=store.bucket, Key=o["key"])
        out.append({"name": o["key"].rsplit("/", 1)[1], "bytes": o.get("size"), "modified": str(o.get("modified")),
                    "sha256": (head.get("Metadata") or {}).get("sha256"), "version_id": head.get("VersionId")})
    return sorted(out, key=lambda x: x["name"])


def download(name: str, dest: Path) -> dict:
    if not NAME.match(name):
        sys.exit(f"unexpected backup name {name!r}")
    store = _store()
    key = f"{store.prefix}{SUBDIR}{name}"
    head = store.s3.head_object(Bucket=store.bucket, Key=key)
    digest = (head.get("Metadata") or {}).get("sha256")
    if not digest:
        sys.exit("the S3 object has no recorded SHA-256; refusing to restore an unverifiable backup")
    store.download(key, dest, digest)       # raises IntegrityError on any mismatch
    return {"name": name, "bytes": dest.stat().st_size, "sha256": digest, "verified": True}


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m rendergrid.ops.backup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("upload")
    u.add_argument("path", type=Path)
    sub.add_parser("list")
    d = sub.add_parser("download")
    d.add_argument("name")
    d.add_argument("dest", type=Path)
    a = ap.parse_args()
    try:
        out = upload(a.path) if a.cmd == "upload" else listing() if a.cmd == "list" else download(a.name, a.dest)
    except StoreError as exc:
        sys.exit(f"S3 error: {exc}")
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
