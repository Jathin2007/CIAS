"""rendergrid-object-verifier — runs in AWS Lambda on every object RenderGrid writes under app/.

Independent integrity check, outside RenderGrid: stream the object, compute its SHA-256 and
compare it with the hash RenderGrid recorded in the object's metadata at upload. Publishes
CloudWatch metrics (namespace RenderGrid) and one JSON log line per object. Read-only on S3.
"""

import hashlib
import json
import os
import urllib.parse

import boto3
from botocore.exceptions import ClientError

s3 = boto3.client("s3")
cw = boto3.client("cloudwatch")
NAMESPACE = os.environ.get("METRIC_NAMESPACE", "RenderGrid")


def _area(key: str) -> str:
    parts = key.split("/")
    return parts[1] if len(parts) > 2 else "other"     # app/<uploads|jobs|backups|tmp>/...


def verify(bucket: str, key: str, version: str | None) -> dict:
    args = {"Bucket": bucket, "Key": key, **({"VersionId": version} if version else {})}
    try:
        obj = s3.get_object(**args)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "NoSuchVersion", "404"):
            return {"key": key, "result": "skipped", "reason": "deleted before it could be verified"}
        raise
    want = (obj.get("Metadata") or {}).get("sha256")
    h, size = hashlib.sha256(), 0
    for chunk in obj["Body"].iter_chunks(1 << 20):
        h.update(chunk)
        size += len(chunk)
    if not want:
        return {"key": key, "result": "skipped", "reason": "no sha256 metadata", "bytes": size}
    ok = h.hexdigest() == want
    return {"key": key, "result": "verified" if ok else "mismatch", "bytes": size,
            "sha256": h.hexdigest(), "expected": want, "version_id": version}


def handler(event, _context):
    results = []
    for rec in event.get("Records", []):
        bucket = rec["s3"]["bucket"]["name"]
        key = urllib.parse.unquote_plus(rec["s3"]["object"]["key"])
        if not key.startswith("app/"):
            continue
        r = verify(bucket, key, rec["s3"]["object"].get("versionId"))
        print(json.dumps(r))
        results.append(r)
        r["area"] = _area(key)
        # No dimensions: each dimension value would be a separately billed custom metric, and the
        # CloudWatch free tier covers 10 (RenderGrid uses 7: these 4 + 3 published by the app).
        metric = {"verified": "ObjectsVerified", "mismatch": "ObjectsMismatched", "skipped": "ObjectsSkipped"}[r["result"]]
        data = [{"MetricName": metric, "Value": 1, "Unit": "Count"}]
        if r["result"] == "verified":
            data.append({"MetricName": "VerifiedBytes", "Value": r["bytes"], "Unit": "Bytes"})
        cw.put_metric_data(Namespace=NAMESPACE, MetricData=data)
    return {"checked": len(results), "results": results}
