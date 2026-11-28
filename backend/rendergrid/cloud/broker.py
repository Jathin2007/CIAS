"""AWS credential broker — the only RenderGrid process that can see the owner's AWS session.

Runs in its own container (compose profile `aws`) with ~/.aws mounted READ-ONLY. It
assumes least-privilege roles and hands their short-lived credentials (≤ 1 h) out by
bearer token: the app token (API, cloud-agent) gets `rendergrid-app`; the worker token
(SQS-mode workers only) gets `rendergrid-worker`, which can only consume the task queue. It never returns the source session, never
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
_cached: dict[str, dict] = {}
REFRESH_MARGIN = timedelta(minutes=10)


def _role_for(authorization: str) -> str | None:
    """Map a bearer token to the role it may obtain (constant-time comparisons)."""
    s = get_settings()
    for token, role in ((s.aws_broker_token, s.aws_app_role_arn), (s.aws_worker_broker_token, s.aws_worker_role_arn)):
        if token and role and hmac.compare_digest(authorization, f"Bearer {token}"):
            return role
    return None


def _assume(role_arn: str) -> dict:
    s = get_settings()
    sts = boto3.Session(region_name=s.aws_region).client("sts")  # source: AWS_PROFILE (owner's session)
    name = role_arn.rsplit("/", 1)[-1]
    resp = sts.assume_role(RoleArn=role_arn, RoleSessionName=name, DurationSeconds=s.aws_session_seconds)
    c = resp["Credentials"]
    log.info("assumed %s until %s", name, c["Expiration"].isoformat())
    return {"Version": 1, "AccessKeyId": c["AccessKeyId"], "SecretAccessKey": c["SecretAccessKey"],
            "SessionToken": c["SessionToken"], "Expiration": c["Expiration"].astimezone(UTC).isoformat()}


def credentials(role_arn: str) -> dict:
    """Cached role credentials, refreshed 10 minutes before they expire. If that early refresh
    fails (found live: a network outage, then failed `aws login` token refreshes), keep serving
    the still-valid credentials instead of failing every caller; only an expired set is an error."""
    with _lock:
        c = _cached.get(role_arn)
        left = datetime.fromisoformat(c["Expiration"]) - datetime.now(UTC) if c else None
        if c is not None and left >= REFRESH_MARGIN:
            return c
        try:
            c = _cached[role_arn] = _assume(role_arn)
        except Exception:
            if c is not None and left > timedelta(seconds=60):
                log.warning("refresh failed; serving cached credentials for %s (%d s left)",
                            role_arn.rsplit("/", 1)[-1], int(left.total_seconds()))
                return c
            raise
        return c


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/credentials")
def get_credentials(authorization: str = Header("")):
    role = _role_for(authorization)
    if role is None:
        raise HTTPException(401, "invalid broker token")
    try:
        return credentials(role)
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
