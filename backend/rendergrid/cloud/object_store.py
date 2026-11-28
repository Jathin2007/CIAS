"""Object storage providers behind one interface.

* LocalObjectStore — local mode. The file on the Docker volume *is* the stored object; there is
  no second copy, no presigning (the API streams the file itself) and no versioning.
* S3ObjectStore — hybrid mode. A private, versioned S3 bucket holds the durable copy of every
  upload and output, under `app/` only (the IAM role cannot touch anything else).

Integrity: uploads ask S3 to verify a SHA-256 checksum (per part for multipart uploads) and also
store our whole-file SHA-256 as object metadata; after upload the object is re-read with HEAD and
compared. Downloads are re-hashed locally before use.
"""

import base64
import hashlib
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from rendergrid.config import get_settings


# SigV4 for every request and every presigned URL (botocore does not default presigning to V4),
# virtual-hosted addressing, bounded retries.
S3_CONFIG = Config(signature_version="s3v4", s3={"addressing_style": "virtual"},
                   retries={"max_attempts": 4, "mode": "standard"}, connect_timeout=5, read_timeout=60)


class StoreError(RuntimeError):
    pass


class IntegrityError(StoreError):
    pass


@dataclass
class StoredObject:
    key: str
    version_id: str | None
    etag: str | None
    checksum: str | None
    size: int


def _b64_sha256(hex_digest: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_digest)).decode()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _err(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        e = exc.response.get("Error", {})
        return f"{e.get('Code', 'ClientError')}: {e.get('Message', '')}".strip(": ")
    return exc.__class__.__name__


class LocalObjectStore:
    kind = "local"
    remote = False

    def describe(self) -> dict:
        return {"provider": "local", "location": str(get_settings().media_root),
                "note": "Local mode: the Docker volume is the only copy. No versioning or presigned URLs."}


class S3ObjectStore:
    kind = "s3"
    remote = True

    def __init__(self, client, bucket: str, prefix: str, sts=None):
        if not bucket:
            raise StoreError("RG_S3_BUCKET is not set")
        if not prefix.endswith("/"):
            raise StoreError("RG_S3_PREFIX must end with '/'")
        self.s3, self.bucket, self.prefix, self.sts = client, bucket, prefix, sts
        mb = 1024 * 1024
        n = get_settings().multipart_threshold_mb
        self.transfer = TransferConfig(multipart_threshold=n * mb, multipart_chunksize=n * mb, max_concurrency=2)

    # -- keys ---------------------------------------------------------------------------
    def key_for(self, stored_path: str) -> str:
        """Object keys mirror the volume layout (built from server-generated UUIDs)."""
        if stored_path.startswith("/") or ".." in stored_path.split("/"):
            raise StoreError(f"unsafe path {stored_path!r}")
        return f"{self.prefix}{stored_path}"

    def _check(self, key: str) -> None:
        if not key.startswith(self.prefix) or ".." in key.split("/"):
            raise StoreError(f"key {key!r} is outside {self.prefix}")

    # -- objects ------------------------------------------------------------------------
    def put_file(self, path: Path, key: str, sha256_hex: str, content_type: str) -> StoredObject:
        self._check(key)
        size = path.stat().st_size
        try:
            self.s3.upload_file(str(path), self.bucket, key, Config=self.transfer, ExtraArgs={
                "ContentType": content_type, "ChecksumAlgorithm": "SHA256",
                "Metadata": {"sha256": sha256_hex}})
            head = self.s3.head_object(Bucket=self.bucket, Key=key, ChecksumMode="ENABLED")
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"upload failed: {_err(exc)}") from exc
        checksum = head.get("ChecksumSHA256")
        if head["ContentLength"] != size:
            raise IntegrityError(f"size mismatch after upload: {head['ContentLength']} != {size}")
        if (head.get("Metadata") or {}).get("sha256") != sha256_hex:
            raise IntegrityError("SHA-256 metadata mismatch after upload")
        multipart = size >= self.transfer.multipart_threshold or head.get("ChecksumType") == "COMPOSITE"
        # Single-part: S3's SHA-256 is the whole file's, so compare it directly. Multipart: S3's value
        # is a checksum of the part checksums (each part was verified by S3 on arrival), so integrity
        # rests on that plus the exact byte count and our whole-file SHA-256 in the object metadata.
        if checksum and not multipart and checksum != _b64_sha256(sha256_hex):
            raise IntegrityError("S3 SHA-256 checksum does not match the local file")
        return StoredObject(key, head.get("VersionId"), head.get("ETag", "").strip('"'), checksum, size)

    def download(self, key: str, dest: Path, sha256_hex: str, version_id: str | None = None) -> None:
        self._check(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:6]}.part")
        try:
            extra = {"VersionId": version_id} if version_id else None
            self.s3.download_file(self.bucket, key, str(tmp), ExtraArgs=extra, Config=self.transfer)
            if _sha256_file(tmp) != sha256_hex:
                raise IntegrityError("downloaded file does not match the recorded SHA-256")
            tmp.replace(dest)
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"download failed: {_err(exc)}") from exc
        finally:
            tmp.unlink(missing_ok=True)

    def presign_get(self, key: str, filename: str, content_type: str, version_id: str | None = None,
                    attachment: bool = True) -> tuple[str, datetime]:
        self._check(key)
        ttl = get_settings().presign_ttl_seconds
        safe = "".join(c for c in filename if c.isalnum() or c in "._- ")[:120] or "download"
        params = {"Bucket": self.bucket, "Key": key, "ResponseContentType": content_type,
                  "ResponseContentDisposition": f'{"attachment" if attachment else "inline"}; filename="{safe}"'}
        if version_id:
            params["VersionId"] = version_id
        url = self.s3.generate_presigned_url("get_object", Params=params, ExpiresIn=ttl)
        return url, datetime.fromtimestamp(time.time() + ttl, UTC)

    def delete(self, key: str) -> str | None:
        """Soft delete: with versioning this adds a delete marker; data stays recoverable."""
        self._check(key)
        try:
            return self.s3.delete_object(Bucket=self.bucket, Key=key).get("VersionId")
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"delete failed: {_err(exc)}") from exc

    def versions(self, key: str) -> list[dict]:
        self._check(key)
        try:
            r = self.s3.list_object_versions(Bucket=self.bucket, Prefix=key)
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"listing versions failed: {_err(exc)}") from exc
        out = [{"version_id": v["VersionId"], "latest": v["IsLatest"], "size": v["Size"], "modified": v["LastModified"],
                "etag": v.get("ETag", "").strip('"'), "delete_marker": False}
               for v in r.get("Versions", []) if v["Key"] == key]
        out += [{"version_id": m["VersionId"], "latest": m["IsLatest"], "size": 0, "modified": m["LastModified"],
                 "etag": None, "delete_marker": True} for m in r.get("DeleteMarkers", []) if m["Key"] == key]
        return sorted(out, key=lambda v: (v["latest"], v["modified"]), reverse=True)  # current first

    def restore_version(self, key: str, version_id: str) -> str | None:
        """Make an older version current again by copying it over the key (new version)."""
        self._check(key)
        try:
            r = self.s3.copy_object(Bucket=self.bucket, Key=key, ChecksumAlgorithm="SHA256",
                                    CopySource={"Bucket": self.bucket, "Key": key, "VersionId": version_id},
                                    MetadataDirective="COPY")
            return r.get("VersionId")
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"restore failed: {_err(exc)}") from exc

    def usage(self) -> dict:
        """Objects and bytes under the app prefix, current and noncurrent (paginated)."""
        cur_n = cur_b = old_n = old_b = markers = 0
        try:
            for page in self.s3.get_paginator("list_object_versions").paginate(Bucket=self.bucket, Prefix=self.prefix):
                for v in page.get("Versions", []):
                    if v["IsLatest"]:
                        cur_n, cur_b = cur_n + 1, cur_b + v["Size"]
                    else:
                        old_n, old_b = old_n + 1, old_b + v["Size"]
                markers += len(page.get("DeleteMarkers", []))
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"usage listing failed: {_err(exc)}") from exc
        return {"current_objects": cur_n, "current_bytes": cur_b, "noncurrent_versions": old_n,
                "noncurrent_bytes": old_b, "delete_markers": markers}

    def list_objects(self, sub: str = "", limit: int = 200) -> list[dict]:
        prefix = self.prefix + sub
        self._check(prefix)
        try:
            r = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=prefix, MaxKeys=min(limit, 1000))
        except (ClientError, BotoCoreError) as exc:
            raise StoreError(f"listing failed: {_err(exc)}") from exc
        return [{"key": o["Key"], "size": o["Size"], "modified": o["LastModified"], "etag": o.get("ETag", "").strip('"')}
                for o in r.get("Contents", [])]

    # -- diagnostics -------------------------------------------------------------------
    def describe(self) -> dict:
        """Read-only facts about identity and bucket configuration (each check isolated)."""
        out: dict = {"provider": "s3", "bucket": self.bucket, "prefix": self.prefix,
                     "region": get_settings().aws_region, "checks": {}}

        def check(name, fn):
            t = time.perf_counter()
            try:
                out["checks"][name] = {"ok": True, "value": fn(), "ms": round((time.perf_counter() - t) * 1000)}
            except (ClientError, BotoCoreError, StoreError, KeyError) as exc:
                out["checks"][name] = {"ok": False, "error": _err(exc), "ms": round((time.perf_counter() - t) * 1000)}

        if self.sts is not None:
            check("identity", lambda: self.sts.get_caller_identity()["Arn"].split(":")[-1])
        check("location", lambda: self.s3.get_bucket_location(Bucket=self.bucket).get("LocationConstraint"))
        check("versioning", lambda: self.s3.get_bucket_versioning(Bucket=self.bucket).get("Status", "Never enabled"))
        check("encryption", lambda: self.s3.get_bucket_encryption(Bucket=self.bucket)[
            "ServerSideEncryptionConfiguration"]["Rules"][0]["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"])
        check("public_access_block", lambda: all(self.s3.get_public_access_block(Bucket=self.bucket)[
            "PublicAccessBlockConfiguration"].values()))
        check("policy_is_public", lambda: self.s3.get_bucket_policy_status(Bucket=self.bucket)["PolicyStatus"]["IsPublic"])
        check("lifecycle_rules", lambda: [r["ID"] for r in self.s3.get_bucket_lifecycle_configuration(
            Bucket=self.bucket)["Rules"] if r["Status"] == "Enabled"])
        return out

    def round_trip(self) -> dict:
        """Live write → read → verify → delete of a tiny object under app/tmp/ (auto-expired)."""
        key = f"{self.prefix}tmp/diagnostics/{uuid.uuid4().hex}.txt"
        body = f"rendergrid diagnostics {datetime.now(UTC).isoformat()}\n".encode()
        digest = hashlib.sha256(body).hexdigest()
        steps, t = {}, time.perf_counter()
        try:
            put = self.s3.put_object(Bucket=self.bucket, Key=key, Body=body, ChecksumAlgorithm="SHA256",
                                     ContentType="text/plain")
            steps["put_ms"] = round((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            got = self.s3.get_object(Bucket=self.bucket, Key=key, ChecksumMode="ENABLED")
            data = got["Body"].read()
            steps["get_ms"] = round((time.perf_counter() - t) * 1000)
            ok = hashlib.sha256(data).hexdigest() == digest and got.get("ChecksumSHA256") == _b64_sha256(digest)
            t = time.perf_counter()
            self.s3.delete_object(Bucket=self.bucket, Key=key)
            steps["delete_ms"] = round((time.perf_counter() - t) * 1000)
            return {"ok": ok, "key": key, "bytes": len(body), "version_id": put.get("VersionId"),
                    "checksum_verified": ok, **steps}
        except (ClientError, BotoCoreError) as exc:
            return {"ok": False, "key": key, "error": _err(exc), **steps}


_store = None


def get_store():
    """The configured provider. In local mode no AWS code runs and nothing touches the network."""
    global _store
    if _store is None:
        s = get_settings()
        if s.storage_mode == "s3":
            from rendergrid.cloud.credentials import session
            sess = session()
            _store = S3ObjectStore(sess.client("s3", config=S3_CONFIG), s.s3_bucket, s.s3_prefix,
                                   sts=sess.client("sts"))
        else:
            _store = LocalObjectStore()
    return _store


def reset_store() -> None:
    global _store
    _store = None
