"""boto3 sessions for the app, backed by the credential broker.

The app never reads AWS credentials from env vars or files. It asks the broker over
the internal network, and botocore refreshes them automatically before they expire.
"""

import threading

import boto3
import httpx
from botocore.credentials import RefreshableCredentials
from botocore.session import get_session

from rendergrid.config import get_settings


class CredentialsUnavailable(RuntimeError):
    pass


def _fetch() -> dict:
    s = get_settings()
    try:
        r = httpx.get(f"{s.aws_broker_url}/credentials", headers={"Authorization": f"Bearer {s.aws_broker_token}"},
                      timeout=10.0)
    except httpx.HTTPError as exc:
        raise CredentialsUnavailable(f"credential broker unreachable ({exc.__class__.__name__})") from exc
    if r.status_code != 200:
        detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
        raise CredentialsUnavailable(f"credential broker refused: {detail}")
    c = r.json()
    return {"access_key": c["AccessKeyId"], "secret_key": c["SecretAccessKey"], "token": c["SessionToken"],
            "expiry_time": c["Expiration"]}


_lock = threading.Lock()
_session: boto3.Session | None = None


def session() -> boto3.Session:
    """A boto3 session whose credentials refresh themselves through the broker."""
    global _session
    with _lock:
        if _session is None:
            creds = RefreshableCredentials.create_from_metadata(
                metadata=_fetch(), refresh_using=_fetch, method="rendergrid-broker")
            core = get_session()
            core._credentials = creds  # botocore's documented hook for custom refreshable credentials
            _session = boto3.Session(botocore_session=core, region_name=get_settings().aws_region)
        return _session


def reset() -> None:
    global _session
    with _lock:
        _session = None
