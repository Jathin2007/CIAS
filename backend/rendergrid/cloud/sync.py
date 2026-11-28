"""Hybrid storage: keep S3 in step with the volume, and manage local copies.

`python -m rendergrid.cloud.sync` runs the storage-sync service (hybrid mode only): it uploads
pending uploads and outputs to S3 with checksum verification, retries failures with backoff,
and recovers uploads interrupted by a crash. The API calls `evict_local` / `restore_local`
to free or refill disk space for assets that are safely in S3.
"""

import logging
import signal
import threading
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.cloud.object_store import StoreError, get_store
from rendergrid.config import get_settings
from rendergrid.db import SessionLocal
from rendergrid.models import Job, MediaAsset
from rendergrid.services.jobs import now

log = logging.getLogger("rendergrid.sync")
MAX_ATTEMPTS = 5


class StorageActionError(Exception):
    pass


def _claim(db: Session) -> MediaAsset | None:
    """Take one asset to upload (row lock, so two syncers never upload the same file)."""
    retry_before = now() - timedelta(seconds=30)
    asset = db.scalars(
        select(MediaAsset)
        .where(or_(MediaAsset.sync_status == "pending",
                   (MediaAsset.sync_status == "failed") & (MediaAsset.sync_attempts < MAX_ATTEMPTS)
                   & (MediaAsset.synced_at.is_(None) | (MediaAsset.synced_at < retry_before))),
               MediaAsset.local_present.is_(True))
        .order_by(MediaAsset.created_at).limit(1).with_for_update(skip_locked=True)
    ).first()
    if asset is None:
        db.rollback()
        return None
    asset.sync_status, asset.sync_attempts = "syncing", asset.sync_attempts + 1
    asset.synced_at = now()  # doubles as "last attempt" until success
    db.commit()
    return asset


def sync_one(db: Session) -> MediaAsset | None:
    store = get_store()
    if not store.remote:
        return None
    asset = _claim(db)
    if asset is None:
        return None
    path = storage.resolve(asset.stored_path)
    try:
        if not path.is_file():
            raise StoreError("local file is missing")
        obj = store.put_file(path, store.key_for(asset.stored_path), asset.sha256, asset.content_type)
        asset.sync_status, asset.sync_error = "synced", None
        asset.object_key, asset.object_version, asset.object_etag = obj.key, obj.version_id, obj.etag
        asset.object_checksum, asset.synced_at = obj.checksum, now()
        log.info("synced %s (%d bytes, version %s)", obj.key, obj.size, obj.version_id)
    except StoreError as exc:
        asset.sync_status, asset.sync_error = "failed", str(exc)[:1000]
        log.warning("sync of %s failed (attempt %d): %s", asset.id, asset.sync_attempts, exc)
    db.commit()
    return asset


def recover_stuck(db: Session, older_than_s: int = 600) -> int:
    """Uploads interrupted by a crash go back to pending (uploads are idempotent per key)."""
    res = db.execute(update(MediaAsset).where(MediaAsset.sync_status == "syncing",
                                              MediaAsset.synced_at < now() - timedelta(seconds=older_than_s))
                     .values(sync_status="pending"))
    db.commit()
    return res.rowcount


def _assert_remote_copy(asset: MediaAsset) -> None:
    if not get_store().remote:
        raise StorageActionError("Local mode has no remote copy")
    if asset.sync_status != "synced" or not asset.object_key:
        raise StorageActionError("This file is not (yet) safely stored in S3")


def evict_local(db: Session, asset: MediaAsset) -> MediaAsset:
    """Free disk space: delete the volume copy of a file that is verified in S3."""
    _assert_remote_copy(asset)
    in_use = db.scalar(select(Job.id).where(
        or_(Job.input_asset_id == asset.id, Job.output_asset_id == asset.id),
        Job.status.in_(("queued", "running", "paused"))).limit(1))
    if in_use:
        raise StorageActionError("An active job uses this file")
    if asset.local_present:
        storage.resolve(asset.stored_path).unlink(missing_ok=True)
        asset.local_present = False
        db.commit()
    return asset


def restore_local(db: Session, asset: MediaAsset) -> MediaAsset:
    """Download the S3 copy back to the volume (SHA-256 verified) so FFmpeg can read it."""
    if asset.local_present and storage.resolve(asset.stored_path).is_file():
        return asset
    _assert_remote_copy(asset)
    get_store().download(asset.object_key, storage.resolve(asset.stored_path), asset.sha256, asset.object_version)
    asset.local_present = True
    db.commit()
    return asset


def delete_remote(asset: MediaAsset) -> str | None:
    """Soft-delete the S3 copy when an asset is deleted (recoverable for 7 days via versioning)."""
    if not asset.object_key or not get_store().remote:
        return None
    try:
        return get_store().delete(asset.object_key)
    except StoreError as exc:
        log.warning("could not delete %s from S3: %s", asset.object_key, exc)
        return None


def counts(db: Session) -> dict:
    from sqlalchemy import func
    rows = db.execute(select(MediaAsset.sync_status, func.count(), func.coalesce(func.sum(MediaAsset.size_bytes), 0))
                      .group_by(MediaAsset.sync_status)).all()
    evicted = db.scalar(select(func.count()).where(MediaAsset.local_present.is_(False)))
    return {"by_status": {s: {"files": n, "bytes": int(b)} for s, n, b in rows}, "evicted_local_copies": evicted}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("botocore").setLevel(logging.WARNING)
    s = get_settings()
    if s.storage_mode != "s3":
        log.info("storage mode is %r; nothing to sync. Exiting.", s.storage_mode)
        return
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("storage sync started: s3://%s/%s", s.s3_bucket, s.s3_prefix)
    while not stop.is_set():
        try:
            with SessionLocal() as db:
                recover_stuck(db)
                while not stop.is_set() and sync_one(db) is not None:
                    pass
        except Exception:
            log.exception("sync loop error; backing off")
            stop.wait(10)
        stop.wait(s.storage_sync_interval_seconds)


if __name__ == "__main__":
    main()

