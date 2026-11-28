import logging
import uuid
from pathlib import Path, PurePath
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.config import get_settings
from rendergrid.media.probe import ProbeError, ProbeResult, probe
from rendergrid.models import Job, MediaAsset

log = logging.getLogger(__name__)

CONTENT_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".webm": "video/webm", ".avi": "video/x-msvideo",
}


class MediaRejected(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class MediaInUse(Exception):
    pass


def display_name(filename: str | None) -> str:
    """Keep only a sanitised basename for display; it is never used as a path."""
    name = PurePath(filename or "upload").name
    name = "".join(c for c in name if c.isprintable() and c not in '\\/:*?"<>|').strip()
    return (name or "upload")[:200]


def apply_probe(asset: MediaAsset, result: ProbeResult) -> None:
    asset.duration_s = result.duration_s
    asset.width = result.width
    asset.height = result.height
    asset.fps = result.fps
    asset.video_codec = result.video_codec
    asset.audio_codec = result.audio_codec
    asset.bit_rate = result.bit_rate
    asset.format_name = result.format_name
    asset.probe = result.raw


def ingest_upload(db: Session, stream: BinaryIO, filename: str | None,
                  owner_id: uuid.UUID | None = None) -> MediaAsset:
    settings = get_settings()
    name = display_name(filename)
    ext = Path(name).suffix.lower()
    if ext not in settings.allowed_extensions:
        raise MediaRejected(415, f"Unsupported file type {ext or '(none)'}. "
                                 f"Allowed: {', '.join(settings.allowed_extensions)}")

    asset_id = uuid.uuid4()
    rel = storage.upload_rel_path(str(asset_id), ext)
    dest = storage.resolve(rel)
    try:
        size, digest = storage.copy_stream_with_hash(stream, dest, settings.max_upload_bytes)
        if size == 0:
            raise MediaRejected(422, "Uploaded file is empty")
        try:
            result = probe(dest)
        except ProbeError as exc:
            raise MediaRejected(422, f"Not a readable media file: {exc}") from exc
        if not result.has_video or not result.duration_s or result.duration_s <= 0:
            raise MediaRejected(422, "File contains no decodable video stream with a duration")
    except storage.UploadTooLarge as exc:
        storage.remove_tree(str(PurePath(rel).parent))
        raise MediaRejected(413, f"File exceeds the {settings.max_upload_mb} MB upload limit") from exc
    except BaseException:
        storage.remove_tree(str(PurePath(rel).parent))
        raise

    asset = MediaAsset(
        id=asset_id, kind="upload", original_filename=name, stored_path=rel,
        content_type=CONTENT_TYPES.get(ext, "application/octet-stream"),
        size_bytes=size, sha256=digest, owner_id=owner_id,
    )
    apply_probe(asset, result)
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return asset


def _downstream_jobs(db: Session, asset: MediaAsset) -> list[Job]:
    """Jobs that consume this asset, plus jobs consuming their outputs, recursively
    (workflows chain one job's output into the next job's input)."""
    found: list[Job] = []
    frontier = [asset.id]
    while frontier:
        batch = list(db.scalars(select(Job).where(Job.input_asset_id.in_(frontier))))
        found += batch
        frontier = [j.output_asset_id for j in batch if j.output_asset_id]
    return found


def delete_asset(db: Session, asset: MediaAsset) -> None:
    """Delete an asset and its files, together with every job derived from it (directly
    or through a chain of outputs) and their outputs. Refuses while any such job is active."""
    jobs = _downstream_jobs(db, asset)
    if any(j.status in ("queued", "running", "paused") for j in jobs):
        raise MediaInUse("A queued, running or paused job uses this file. Cancel it first.")
    if asset.kind == "output":
        owner = db.scalar(select(Job).where(Job.output_asset_id == asset.id))
        if owner is not None:
            owner.output_asset_id = None

    removed_assets = [asset] + [j.output_asset for j in jobs if j.output_asset is not None]
    dirs = [str(PurePath(asset.stored_path).parent)]
    for job in reversed(jobs):  # most downstream first
        dirs.append(storage.job_dir_rel(str(job.id)))
        out = job.output_asset
        db.delete(job)
        if out is not None:
            db.delete(out)
        db.flush()
    db.delete(asset)
    db.commit()
    for d in dirs:
        try:
            storage.remove_tree(d)
        except OSError:
            log.exception("failed to remove %s", d)
    # Hybrid mode: soft-delete the S3 copies too (versioning keeps them recoverable for 7 days).
    from rendergrid.cloud.sync import delete_remote
    for a in removed_assets:
        delete_remote(a)
