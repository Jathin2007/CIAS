"""Hybrid storage against moto's in-process S3/STS emulator (no real AWS, no cost).
Real-AWS verification is done separately (see docs/phase-5a-report.md)."""

import hashlib
import uuid
from urllib.parse import parse_qs, urlparse

import boto3
import pytest
from moto import mock_aws

from rendergrid.cloud import object_store as obs
from rendergrid.cloud import sync
from rendergrid.cloud.object_store import IntegrityError, S3ObjectStore, StoreError
from rendergrid.config import get_settings
from rendergrid.models import MediaAsset
from rendergrid.worker import Worker

BUCKET = "rg-test-bucket"


@pytest.fixture
def s3_mode(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "storage_mode", "s3")
    monkeypatch.setattr(s, "s3_bucket", BUCKET)
    monkeypatch.setattr(s, "multipart_threshold_mb", 5)
    with mock_aws():
        client = boto3.client("s3", region_name="ap-southeast-2", config=obs.S3_CONFIG)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        store = S3ObjectStore(client, BUCKET, "app/", sts=boto3.client("sts", region_name="ap-southeast-2"))
        monkeypatch.setattr(obs, "_store", store)
        yield store
    obs.reset_store()


def upload(client, path, name="clip.mp4"):
    with path.open("rb") as f:
        r = client.post("/api/v1/media", files={"file": (name, f, "video/mp4")})
    assert r.status_code == 201, r.text
    return r.json()


def sync_all(db):
    n = 0
    while sync.sync_one(db) is not None:
        n += 1
    return n


def test_local_mode_never_touches_aws(client, sample_video, monkeypatch):
    obs.reset_store()

    def boom():
        raise AssertionError("AWS must not be used in local mode")

    monkeypatch.setattr("rendergrid.cloud.credentials.session", boom)
    a = upload(client, sample_video)
    assert a["sync_status"] == "local_only"
    st = client.get("/api/v1/storage/status").json()
    assert st["mode"] == "local" and st["provider"]["provider"] == "local"
    assert client.post("/api/v1/storage/diagnostics/round-trip").status_code == 409
    assert client.get(f"/api/v1/media/{a['id']}/link").json()["source"] == "api"
    assert client.get(f"/api/v1/media/{a['id']}/content", params={"download": True}).status_code == 200


def test_put_and_download_verify_integrity(s3_mode, tmp_path):
    f = tmp_path / "small.bin"
    f.write_bytes(b"x" * 1000)
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    obj = s3_mode.put_file(f, "app/uploads/t/small.bin", digest, "application/octet-stream")
    assert obj.version_id and obj.size == 1000 and "-" not in (obj.checksum or "")
    out = tmp_path / "back.bin"
    s3_mode.download("app/uploads/t/small.bin", out, digest)
    assert out.read_bytes() == f.read_bytes()
    # Tampered object (same key, new content) → download refuses it.
    s3_mode.s3.put_object(Bucket=BUCKET, Key="app/uploads/t/small.bin", Body=b"tampered")
    with pytest.raises(IntegrityError):
        s3_mode.download("app/uploads/t/small.bin", tmp_path / "bad.bin", digest)
    assert not (tmp_path / "bad.bin").exists()
    # The original version is still retrievable by version id.
    s3_mode.download("app/uploads/t/small.bin", tmp_path / "v1.bin", digest, version_id=obj.version_id)


def test_multipart_upload_for_large_files(s3_mode, tmp_path):
    f = tmp_path / "big.bin"
    f.write_bytes(b"\x01" * (6 * 1024 * 1024))  # above the 5 MB threshold → multipart
    obj = s3_mode.put_file(f, "app/uploads/t/big.bin", hashlib.sha256(f.read_bytes()).hexdigest(), "video/mp4")
    assert obj.size == 6 * 1024 * 1024
    assert obj.etag.endswith("-2")  # S3 multipart ETag: <md5-of-md5s>-<part count>


def test_keys_cannot_escape_the_app_prefix(s3_mode, tmp_path):
    with pytest.raises(StoreError):
        s3_mode.key_for("../secrets.txt")
    with pytest.raises(StoreError):
        s3_mode.versions("tests/rendergrid-test.txt")
    with pytest.raises(StoreError):
        s3_mode.presign_get("other/x.mp4", "x.mp4", "video/mp4")


def test_upload_syncs_to_s3_and_downloads_are_presigned(client, db, s3_mode, sample_video):
    a = upload(client, sample_video)
    assert a["sync_status"] == "pending"
    assert sync_all(db) == 1
    db.expire_all()
    asset = db.get(MediaAsset, uuid.UUID(a["id"]))
    assert asset.sync_status == "synced" and asset.object_key == f"app/{asset.stored_path}"
    assert asset.object_version and asset.object_checksum
    r = client.get(f"/api/v1/media/{a['id']}/content", params={"download": True}, follow_redirects=False)
    assert r.status_code == 307
    url = urlparse(r.headers["location"])
    q = parse_qs(url.query)
    assert BUCKET in url.netloc + url.path and asset.object_key in url.path
    assert "X-Amz-Signature" in q and q["X-Amz-Expires"] == ["300"] and q["versionId"] == [asset.object_version]
    assert "attachment" in q["response-content-disposition"][0]
    # Playback with a local copy still streams from the API (Range support, no S3 egress).
    assert client.get(f"/api/v1/media/{a['id']}/content").status_code == 200
    assert client.get(f"/api/v1/media/{a['id']}/link").json()["source"] == "s3-presigned"


def test_failed_sync_is_recorded_and_retried(client, db, s3_mode, sample_video, monkeypatch):
    a = upload(client, sample_video)
    real = s3_mode.put_file
    monkeypatch.setattr(s3_mode, "put_file", lambda *x, **k: (_ for _ in ()).throw(StoreError("upload failed: SlowDown")))
    sync.sync_one(db)
    db.expire_all()
    asset = db.get(MediaAsset, uuid.UUID(a["id"]))
    assert asset.sync_status == "failed" and "SlowDown" in asset.sync_error and asset.sync_attempts == 1
    monkeypatch.setattr(s3_mode, "put_file", real)
    assert client.post(f"/api/v1/storage/assets/{a['id']}/resync").json()["sync_status"] == "pending"
    sync_all(db)
    db.expire_all()
    assert db.get(MediaAsset, uuid.UUID(a["id"])).sync_status == "synced"


def test_evict_restore_and_process_from_s3(client, db, s3_mode, sample_video):
    a = upload(client, sample_video)
    assert client.post(f"/api/v1/storage/assets/{a['id']}/evict").status_code == 409  # not in S3 yet
    sync_all(db)
    assert client.post(f"/api/v1/storage/assets/{a['id']}/evict").json()["local_present"] is False
    db.expire_all()
    path = get_settings().media_root / db.get(MediaAsset, uuid.UUID(a["id"])).stored_path
    assert not path.exists()
    # With no local copy, even inline playback goes to S3.
    assert client.get(f"/api/v1/media/{a['id']}/content", follow_redirects=False).status_code == 307
    # Creating a job restores the input from S3 (SHA-256 verified), then processes it.
    job = client.post("/api/v1/jobs", json={"input_asset_id": a["id"], "params": {"max_height": 240}}).json()
    assert path.exists()
    Worker(worker_id="w").drain()
    out = client.get(f"/api/v1/jobs/{job['id']}").json()["output_asset"]
    assert out["sync_status"] == "pending"  # worker outputs are queued for S3 too
    sync_all(db)
    assert client.get(f"/api/v1/media/{out['id']}").json()["sync_status"] == "synced"


def test_delete_is_soft_and_versions_can_be_restored(client, db, s3_mode, sample_video):
    a = upload(client, sample_video)
    sync_all(db)
    asset = db.get(MediaAsset, uuid.UUID(a["id"]))
    key, sha = asset.object_key, asset.sha256
    s3_mode.delete(key)  # e.g. an accidental delete: S3 adds a delete marker
    versions = client.get(f"/api/v1/storage/assets/{a['id']}/versions").json()["versions"]
    assert versions[0]["delete_marker"] and versions[0]["latest"]
    data_version = next(v["version_id"] for v in versions if not v["delete_marker"])
    r = client.post(f"/api/v1/storage/assets/{a['id']}/versions/{data_version}/restore").json()
    assert r["restored_from"] == data_version and r["new_version"] != data_version
    head = s3_mode.s3.head_object(Bucket=BUCKET, Key=key)
    assert head["Metadata"]["sha256"] == sha
    # Deleting the file in RenderGrid soft-deletes the S3 object as well.
    assert client.delete(f"/api/v1/media/{a['id']}").status_code == 204
    after = s3_mode.versions(key)
    assert after[0]["delete_marker"] and any(not v["delete_marker"] for v in after)


def test_status_diagnostics_and_round_trip(client, db, s3_mode, sample_video):
    upload(client, sample_video)
    sync_all(db)
    st = client.get("/api/v1/storage/status").json()
    assert st["mode"] == "s3" and st["provider"]["bucket"] == BUCKET
    diag = client.get("/api/v1/storage/diagnostics", params={"refresh": True}).json()
    assert diag["checks"]["versioning"]["value"] == "Enabled" and diag["cached"] is False
    assert client.get("/api/v1/storage/diagnostics").json()["cached"] is True
    assert st["usage"]["current_objects"] == 1 and st["sync"]["by_status"]["synced"]["files"] == 1
    rt = client.post("/api/v1/storage/diagnostics/round-trip").json()
    assert rt["ok"] and rt["checksum_verified"] and rt["key"].startswith("app/tmp/diagnostics/")
    objs = client.get("/api/v1/storage/objects", params={"sub": "uploads/"}).json()["objects"]
    assert len(objs) == 1
    assert client.get("/api/v1/storage/objects", params={"sub": "../"}).status_code == 422


def test_broker_requires_token_and_caches_role_credentials(monkeypatch):
    from fastapi.testclient import TestClient

    from rendergrid.cloud import broker

    s = get_settings()
    monkeypatch.setattr(s, "aws_broker_token", "t0ken")
    monkeypatch.setattr(s, "aws_app_role_arn", "arn:aws:iam::123456789012:role/rendergrid/rendergrid-app")
    monkeypatch.setattr(broker, "_cached", {})
    monkeypatch.setattr(s, "aws_worker_broker_token", "w0rker")
    monkeypatch.setattr(s, "aws_worker_role_arn", "arn:aws:iam::123456789012:role/rendergrid/rendergrid-worker")
    with mock_aws():
        c = TestClient(broker.app)
        assert c.get("/credentials").status_code == 401
        assert c.get("/credentials", headers={"Authorization": "Bearer wrong"}).status_code == 401
        first = c.get("/credentials", headers={"Authorization": "Bearer t0ken"}).json()
        assert first["Version"] == 1 and first["AccessKeyId"] and first["SessionToken"] and first["Expiration"]
        again = c.get("/credentials", headers={"Authorization": "Bearer t0ken"}).json()
        assert again["AccessKeyId"] == first["AccessKeyId"]  # cached until 10 min before expiry
        worker = c.get("/credentials", headers={"Authorization": "Bearer w0rker"}).json()
        assert worker["AccessKeyId"] != first["AccessKeyId"]  # a different, consume-only role
        assert c.get("/openapi.json").status_code == 404     # no schema or docs exposed


def test_worker_template_carries_no_aws_settings(monkeypatch):
    from rendergrid.orchestration.docker_api import worker_template

    monkeypatch.setenv("RG_STORAGE_MODE", "s3")
    monkeypatch.setenv("RG_AWS_BROKER_TOKEN", "secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "nope")
    env = "\n".join(worker_template("x")["Env"])
    assert "RG_STORAGE_MODE=s3" in env and "secret" not in env and "nope" not in env


def test_broker_serves_valid_cached_credentials_when_a_refresh_fails(monkeypatch):
    """Found live during the Phase 7 acceptance run: a network outage made every refresh fail,
    and the broker refused callers although its cached credentials were still valid."""
    from datetime import UTC, datetime, timedelta

    from rendergrid.cloud import broker

    calls = []

    def assume(role):
        calls.append(role)
        if len(calls) > 1:
            raise RuntimeError("network down")
        return {"Expiration": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(), "AccessKeyId": "AKIATEST"}

    monkeypatch.setattr(broker, "_assume", assume)
    monkeypatch.setattr(broker, "_cached", {})
    first = broker.credentials("arn:aws:iam::000000000000:role/x")      # 5 min left: inside the refresh margin
    again = broker.credentials("arn:aws:iam::000000000000:role/x")      # refresh fails → still served
    assert again is first and len(calls) == 2
    broker._cached["arn:aws:iam::000000000000:role/x"]["Expiration"] = (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
    try:
        broker.credentials("arn:aws:iam::000000000000:role/x")          # about to expire → the error surfaces
        raise AssertionError("expected the refresh error")
    except RuntimeError:
        pass
