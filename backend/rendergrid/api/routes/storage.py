"""Storage management: mode, diagnostics, usage, per-file sync state, local eviction/restore,
and S3 version recovery. Credentials never leave the backend; the frontend only ever receives
presigned URLs that expire within minutes."""

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.cloud import sync
from rendergrid.cloud.credentials import CredentialsUnavailable
from rendergrid.cloud.object_store import StoreError, get_store
from rendergrid.config import get_settings
from rendergrid.security.deps import Caller, ensure_owner, require
from rendergrid.db import get_db
from rendergrid.models import MediaAsset

router = APIRouter(prefix="/storage", tags=["storage"])


def _store_or_503():
    try:
        return get_store()
    except (CredentialsUnavailable, StoreError) as exc:
        raise HTTPException(503, f"Cloud storage unavailable: {exc}") from exc


def _asset(db: Session, asset_id: uuid.UUID, caller: Caller | None = None) -> MediaAsset:
    a = db.get(MediaAsset, asset_id)
    if a is None:
        raise HTTPException(404, "File not found")
    if caller is not None:  # changing a file: owner or admin
        ensure_owner(caller, a.owner_id, "file")
    return a


@router.get("/status")
def status(db: Session = Depends(get_db)):
    s = get_settings()
    out = {"mode": s.storage_mode, "local_volume": storage.disk_usage(), "sync": sync.counts(db)}
    if s.storage_mode != "s3":
        out["provider"] = {"provider": "local", "note": "Local mode: files live only on the Docker volume; "
                                                        "no AWS connection is made."}
        return out
    out["provider"] = {"provider": "s3", "bucket": s.s3_bucket, "prefix": s.s3_prefix, "region": s.aws_region}
    try:
        out["usage"] = get_store().usage()
    except (CredentialsUnavailable, StoreError) as exc:
        out["provider"]["error"] = str(exc)
    out["credentials"] = {"source": "credential broker (restricted role, short-lived)",
                          "role": s.aws_app_role_arn.split("/")[-1] if s.aws_app_role_arn else "rendergrid-app"}
    return out


_diag_cache: tuple[float, dict] | None = None
DIAG_TTL = 60.0


@router.get("/diagnostics")
def diagnostics(refresh: bool = False):
    """Identity and bucket configuration checks (7 AWS calls), cached for a minute."""
    global _diag_cache
    if get_settings().storage_mode != "s3":
        return {"provider": "local", "checks": {}}
    if not refresh and _diag_cache and time.monotonic() - _diag_cache[0] < DIAG_TTL:
        return {**_diag_cache[1], "cached": True}
    result = _store_or_503().describe()
    _diag_cache = (time.monotonic(), result)
    return {**result, "cached": False}


@router.post("/diagnostics/round-trip")
def round_trip(_: Caller = Depends(require("admin"))):
    store = _store_or_503()
    if not store.remote:
        raise HTTPException(409, "Local mode: there is no cloud storage to test")
    return store.round_trip()


@router.get("/assets")
def assets(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(MediaAsset).order_by(MediaAsset.created_at.desc()).limit(min(max(limit, 1), 500))).all()
    return [{"id": str(a.id), "kind": a.kind, "name": a.original_filename or a.stored_path.split("/")[-1],
             "content_type": a.content_type, "size_bytes": a.size_bytes, "sha256": a.sha256,
             "sync_status": a.sync_status, "sync_error": a.sync_error, "sync_attempts": a.sync_attempts,
             "object_key": a.object_key, "object_version": a.object_version, "object_checksum": a.object_checksum,
             "synced_at": a.synced_at, "local_present": a.local_present, "created_at": a.created_at} for a in rows]


@router.post("/assets/{asset_id}/evict")
def evict(asset_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    try:
        a = sync.evict_local(db, _asset(db, asset_id, caller))
    except sync.StorageActionError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"id": str(a.id), "local_present": a.local_present}


@router.post("/assets/{asset_id}/restore-local")
def restore_local(asset_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    try:
        a = sync.restore_local(db, _asset(db, asset_id, caller))
    except (sync.StorageActionError, StoreError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"id": str(a.id), "local_present": a.local_present}


@router.post("/assets/{asset_id}/resync")
def resync(asset_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    a = _asset(db, asset_id, caller)
    if get_settings().storage_mode != "s3":
        raise HTTPException(409, "Local mode: nothing to sync")
    if a.sync_status not in ("failed", "local_only"):
        raise HTTPException(409, f"File is {a.sync_status}")
    a.sync_status, a.sync_attempts, a.sync_error = "pending", 0, None
    db.commit()
    return {"id": str(a.id), "sync_status": a.sync_status}


@router.get("/assets/{asset_id}/versions")
def versions(asset_id: uuid.UUID, db: Session = Depends(get_db)):
    a = _asset(db, asset_id)
    if not a.object_key:
        raise HTTPException(409, "This file has no S3 copy")
    try:
        return {"key": a.object_key, "current_version": a.object_version, "versions": _store_or_503().versions(a.object_key)}
    except StoreError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/assets/{asset_id}/versions/{version_id}/restore")
def restore_version(asset_id: uuid.UUID, version_id: str, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    """Recover a file (e.g. after an accidental delete marker) by making a version current again.
    The restored object must carry the same SHA-256 the database recorded."""
    a = _asset(db, asset_id, caller)
    if not a.object_key:
        raise HTTPException(409, "This file has no S3 copy")
    store = _store_or_503()
    try:
        known = {v["version_id"]: v for v in store.versions(a.object_key)}
        if version_id not in known or known[version_id]["delete_marker"]:
            raise HTTPException(404, "No such data version for this file")
        new_version = store.restore_version(a.object_key, version_id)
        head = store.s3.head_object(Bucket=store.bucket, Key=a.object_key)
        if (head.get("Metadata") or {}).get("sha256") != a.sha256:
            raise HTTPException(409, "Restored version does not match this file's recorded SHA-256")
    except StoreError as exc:
        raise HTTPException(502, str(exc)) from exc
    a.object_version, a.sync_status = new_version, "synced"
    db.commit()
    return {"id": str(a.id), "restored_from": version_id, "new_version": new_version}


@router.get("/objects")
def objects(sub: str = "", limit: int = 200, _: Caller = Depends(require("admin"))):
    """Browse the app prefix (only — the role cannot list anything else)."""
    store = _store_or_503()
    if not store.remote:
        raise HTTPException(409, "Local mode: there is no object store to browse")
    if ".." in sub or sub.startswith("/"):
        raise HTTPException(422, "Invalid prefix")
    try:
        return {"prefix": store.prefix + sub, "objects": store.list_objects(sub, limit)}
    except StoreError as exc:
        raise HTTPException(502, str(exc)) from exc
