"""AWS credential broker — the only RenderGrid process that can see the owner's AWS session.

Runs in its own container (compose profile `aws`) with ~/.aws mounted READ-ONLY. It
assumes the least-privilege role `rendergrid-app` and hands its short-lived
credentials (≤ 1 h) to the API and the storage-sync service, which authenticate
with a random bearer token from .env. It never returns the source session, never
logs credentials, and has no published port.

    python -m rendergrid.cloud.broker
"""

import hmac
import logging
import threading
from datetime import UTC, datetime, timedelta

import boto3
import uvicorn
from fastapi import FastAPI, Header, HTTPException

from rendergrid.config import get_settings

log = logging.getLogger("rendergrid.broker")
app = FastAPI(title="RenderGrid AWS credential broker", docs_url=None, redoc_url=None, openapi_url=None)

_lock = threading.Lock()
_cached: dict | None = None
REFRESH_MARGIN = timedelta(minutes=10)


def _assume() -> dict:
    s = get_settings()
    if not s.aws_app_role_arn:
        raise RuntimeError("RG_AWS_APP_ROLE_ARN is not set")
    sts = boto3.Session(region_name=s.aws_region).client("sts")  # source: AWS_PROFILE (owner's session)
    resp = sts.assume_role(RoleArn=s.aws_app_role_arn, RoleSessionName="rendergrid-app",
                           DurationSeconds=s.aws_session_seconds)
    c = resp["Credentials"]
    log.info("assumed %s until %s", s.aws_app_role_arn.split("/")[-1], c["Expiration"].isoformat())
    return {"Version": 1, "AccessKeyId": c["AccessKeyId"], "SecretAccessKey": c["SecretAccessKey"],
            "SessionToken": c["SessionToken"], "Expiration": c["Expiration"].astimezone(UTC).isoformat()}


def credentials() -> dict:
    global _cached
    with _lock:
        if _cached is None or datetime.fromisoformat(_cached["Expiration"]) - datetime.now(UTC) < REFRESH_MARGIN:
            _cached = _assume()
        return _cached


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/credentials")
def get_credentials(authorization: str = Header("")):
    token = get_settings().aws_broker_token
    if not token or not hmac.compare_digest(authorization, f"Bearer {token}"):
        raise HTTPException(401, "invalid broker token")
    try:
        return credentials()
    except Exception as exc:  # never echo AWS error details that might include identifiers
        log.warning("could not assume the app role: %s", exc.__class__.__name__)
        raise HTTPException(503, f"cannot obtain AWS credentials ({exc.__class__.__name__}); "
                                 "if your `aws login` session expired, run `aws login --profile rendergrid` on the Mac") from exc


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("botocore").setLevel(logging.WARNING)
    uvicorn.run(app, host="0.0.0.0", port=8090, log_level="warning")


if __name__ == "__main__":
    main()
