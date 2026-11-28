import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from rendergrid import storage
from rendergrid.config import get_settings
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
def upload(request: Request, file: UploadFile, db: Session = Depends(get_db)):
    settings = get_settings()
    # Early reject on declared size (multipart overhead allowance: 1 MB).
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes + 1024 * 1024:
        raise HTTPException(413, f"File exceeds the {settings.max_upload_mb} MB upload limit")
    try:
        return ingest_upload(db, file.file, file.filename)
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


@router.get("/{asset_id}/content")
def media_content(asset_id: uuid.UUID, download: bool = False, db: Session = Depends(get_db)):
    """Stream the file. Supports HTTP Range requests (used by the video player)."""
    asset = get_asset(db, asset_id)
    path = storage.resolve(asset.stored_path)
    if not path.is_file():
        raise HTTPException(410, "File is missing from storage")
    if asset.kind == "output":
        filename = f"rendergrid-{asset.id.hex[:8]}{Path(asset.stored_path).suffix}"
    else:
        filename = asset.original_filename
    return FileResponse(
        path, media_type=asset.content_type, filename=filename,
        content_disposition_type="attachment" if download else "inline",
    )


@router.delete("/{asset_id}", status_code=204)
def delete_media(asset_id: uuid.UUID, db: Session = Depends(get_db)):
    asset = get_asset(db, asset_id)
    try:
        delete_asset(db, asset)
    except MediaInUse as exc:
        raise HTTPException(409, str(exc)) from exc
