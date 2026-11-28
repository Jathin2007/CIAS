import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.config import get_settings
from rendergrid.security.deps import Caller, ensure_owner, limited, require
from rendergrid.db import get_db
from rendergrid.models import MediaAsset
from rendergrid.schemas import MediaDetail, MediaOut
from rendergrid.services.media import MediaInUse, MediaRejected, delete_asset, ingest_upload

router = APIRouter(prefix="/media", tags=["media"])


def get_asset(db: Session, asset_id: uuid.UUID) -> MediaAsset:
    asset = db.get(MediaAsset, asset_id)
    if asset is None:
        raise HTTPException(404, "Media not found")
    return asset


@router.post("", response_model=MediaDetail, status_code=201)
def upload(request: Request, file: UploadFile, caller: Caller = Depends(require("operator")),
           _l: Caller = Depends(limited("upload", "upload_rate_per_10min", 600)), db: Session = Depends(get_db)):
    settings = get_settings()
    # Early reject on declared size (multipart overhead allowance: 1 MB).
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes + 1024 * 1024:
        raise HTTPException(413, f"File exceeds the {settings.max_upload_mb} MB upload limit")
    try:
        return ingest_upload(db, file.file, file.filename, owner_id=caller.user_id)
    except MediaRejected as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    finally:
        file.file.close()


@router.get("", response_model=list[MediaOut])
def list_media(kind: Literal["upload", "output"] | None = "upload", limit: int = 100,
               db: Session = Depends(get_db)):
    stmt = select(MediaAsset).order_by(MediaAsset.created_at.desc()).limit(min(max(limit, 1), 500))
    if kind:
        stmt = stmt.where(MediaAsset.kind == kind)
    return list(db.scalars(stmt))


@router.get("/{asset_id}", response_model=MediaDetail)
def media_detail(asset_id: uuid.UUID, db: Session = Depends(get_db)):
    return get_asset(db, asset_id)


def _filename(asset: MediaAsset) -> str:
    if asset.kind == "output":
        return f"rendergrid-{asset.id.hex[:8]}{Path(asset.stored_path).suffix}"
    return asset.original_filename


def _presign(asset: MediaAsset, attachment: bool):
    """A short-lived S3 URL for this exact object version, or None in local mode / not yet synced."""
    from rendergrid.cloud.object_store import get_store

    if asset.sync_status != "synced" or not asset.object_key:
        return None
    try:
        store = get_store()
        if not store.remote:
            return None
        return store.presign_get(asset.object_key, _filename(asset), asset.content_type, asset.object_version,
                                 attachment=attachment)
    except Exception:  # broker or AWS unavailable → fall back to the local copy (never fail the download)
        return None


@router.get("/{asset_id}/content")
def media_content(asset_id: uuid.UUID, download: bool = False, db: Session = Depends(get_db)):
    """Stream the file (HTTP Range supported). In hybrid mode, downloads — and any file whose
    local copy was evicted — redirect to a presigned S3 URL valid for a few minutes."""
    asset = get_asset(db, asset_id)
    path = storage.resolve(asset.stored_path)
    local_ok = asset.local_present and path.is_file()
    if download or not local_ok:
        signed = _presign(asset, attachment=download)
        if signed:
            return RedirectResponse(signed[0], status_code=307, headers={"Cache-Control": "no-store"})
    if not local_ok:
        raise HTTPException(410, "File is not on the local volume and no S3 copy is available")
    return FileResponse(path, media_type=asset.content_type, filename=_filename(asset),
                        content_disposition_type="attachment" if download else "inline")


@router.get("/{asset_id}/link")
def media_link(asset_id: uuid.UUID, db: Session = Depends(get_db)):
    """Where a download will come from: a presigned S3 URL (hybrid) or the API (local)."""
    asset = get_asset(db, asset_id)
    signed = _presign(asset, attachment=True)
    if signed:
        return {"source": "s3-presigned", "url": signed[0], "expires_at": signed[1], "version_id": asset.object_version}
    return {"source": "api", "url": f"/api/v1/media/{asset.id}/content?download=true", "expires_at": None}


@router.delete("/{asset_id}", status_code=204)
def delete_media(asset_id: uuid.UUID, caller: Caller = Depends(require("operator")), db: Session = Depends(get_db)):
    asset = get_asset(db, asset_id)
    ensure_owner(caller, asset.owner_id, "file")
    try:
        delete_asset(db, asset)
    except MediaInUse as exc:
        raise HTTPException(409, str(exc)) from exc
