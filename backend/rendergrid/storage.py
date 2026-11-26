"""Media storage helpers. Every on-disk path is built from server-generated IDs
and resolved against the media root; anything resolving outside it is rejected."""

import hashlib
import shutil
from pathlib import Path
from typing import BinaryIO

from rendergrid.config import get_settings

CHUNK = 1024 * 1024


class StoragePathError(ValueError):
    pass


class UploadTooLarge(Exception):
    pass


def media_root() -> Path:
    return get_settings().media_root.resolve()


def resolve(relative: str) -> Path:
    root = media_root()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise StoragePathError(f"path escapes media root: {relative!r}")
    return path


def upload_rel_path(asset_id: str, ext: str) -> str:
    return f"uploads/{asset_id}/source{ext}"


def job_dir_rel(job_id: str) -> str:
    return f"jobs/{job_id}"


def copy_stream_with_hash(src: BinaryIO, dest: Path, limit: int) -> tuple[int, str]:
    """Copy src → dest in chunks, enforcing a byte limit and computing SHA-256."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    with dest.open("wb") as out:
        while chunk := src.read(CHUNK):
            total += len(chunk)
            if total > limit:
                raise UploadTooLarge(total)
            digest.update(chunk)
            out.write(chunk)
    return total, digest.hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def remove_tree(relative_dir: str) -> None:
    """Delete a directory under the media root (never the root itself)."""
    path = resolve(relative_dir)
    if path.exists():
        shutil.rmtree(path)


def disk_usage() -> dict:
    usage = shutil.disk_usage(media_root())
    return {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free}
