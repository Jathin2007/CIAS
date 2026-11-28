"""FastAPI dependencies: who is calling, what their role allows, and whether they own the object.

Every router except /health is mounted behind ``current_user`` (see api/main.py); routes that
change state add ``require("operator")`` or ``require("admin")``.

CSRF: browser sessions ride in a cookie, which other pages on localhost (other ports are the same
*site*) could make the browser send. A state-changing cookie request therefore needs the
``X-RenderGrid-Request`` header — which a cross-origin page cannot set without passing CORS — and,
when the browser sends an Origin, one from ``cors_origins``. Bearer-token requests are not ambient
and need neither.
"""

import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.db import get_db
from rendergrid.models import ROLES
from rendergrid.security import ratelimit, sessions

CSRF_HEADER = "x-rendergrid-request"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Caller:
    user_id: uuid.UUID
    username: str
    role: str
    session_id: uuid.UUID
    via: str  # cookie | bearer

    def has(self, role: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(role)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _token(request: Request) -> tuple[str, str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), "bearer"
    return request.cookies.get(sessions.COOKIE, ""), "cookie"


def current_user(request: Request, db: Session = Depends(get_db)) -> Caller:
    token, via = _token(request)
    found = sessions.lookup(db, token)
    if found is None:
        raise HTTPException(401, "Sign in required", headers={"WWW-Authenticate": "Bearer"})
    sess, user = found
    caller = Caller(user.id, user.username, user.role, sess.id, via)
    request.state.caller = caller  # read by the audit middleware
    if via == "cookie" and request.method not in SAFE_METHODS:
        origin = request.headers.get("origin")
        if request.headers.get(CSRF_HEADER) != "1" or (origin and origin not in get_settings().cors_origins):
            raise HTTPException(403, "Cross-site request refused")
    if request.method not in SAFE_METHODS:
        _limit(f"write:{user.id}", get_settings().write_rate_per_minute, 60)
    return caller


def _limit(bucket: str, limit: int, window: int) -> None:
    try:
        ratelimit.hit(queue.get_redis(), bucket, limit, window)
    except ratelimit.RateLimited as exc:
        raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.retry_after)}) from exc


def require(role: str):
    assert role in ROLES

    def dep(caller: Caller = Depends(current_user)) -> Caller:
        if not caller.has(role):
            raise HTTPException(403, f"This needs the {role} role; you are signed in as {caller.role}")
        return caller

    return dep


def limited(name: str, setting: str, window: int):
    """Per-user limit for expensive endpoints (uploads, AI)."""

    def dep(caller: Caller = Depends(current_user)) -> Caller:
        _limit(f"{name}:{caller.user_id}", getattr(get_settings(), setting), window)
        return caller

    return dep


def ensure_owner(caller: Caller, owner_id: uuid.UUID | None, what: str) -> None:
    """Operators change only what they created; admins change anything (incl. pre-auth rows)."""
    if caller.has("admin") or (owner_id is not None and owner_id == caller.user_id):
        return
    raise HTTPException(403, f"Only the owner of this {what} or an admin can change it")
