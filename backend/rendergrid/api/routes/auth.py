"""Sign-in, sessions, accounts (admin) and the audit log (admin)."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.db import get_db
from rendergrid.models import AuditEvent, AuthSession, User
from rendergrid.security import audit, passwords, ratelimit, sessions, users
from rendergrid.security.deps import CSRF_HEADER, Caller, client_ip, current_user, require

router = APIRouter(prefix="/auth", tags=["auth"])
admin_router = APIRouter(tags=["auth"])

Role = Literal["viewer", "operator", "admin"]


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class UserIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    role: Role = "viewer"


class UserPatch(BaseModel):
    role: Role | None = None
    disabled: bool | None = None


class ResetIn(BaseModel):
    new_password: str = Field(min_length=1, max_length=256)


def _me(user: User, sess: AuthSession | None = None) -> dict:
    out = users.public(user)
    if sess is not None:
        out["session"] = {"id": str(sess.id), "expires_at": sess.expires_at}
    return out


def _set_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(sessions.COOKIE, token, max_age=s.session_ttl_hours * 3600, httponly=True,
                        samesite="strict", secure=s.cookie_secure, path="/")


@router.get("/status")
def status(db: Session = Depends(get_db)):
    """Public: lets the sign-in page explain how to create the first account."""
    return {"users_exist": users.count(db) > 0,
            "bootstrap": "./scripts/create-admin.sh"}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    s, r, ip = get_settings(), queue.get_redis(), client_ip(request)
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(403, "Cross-site request refused")
    name = body.username.strip().lower()[:32]
    try:
        ratelimit.hit(r, f"login-ip:{ip}", s.login_ip_max_attempts, s.login_window_seconds)
        if ratelimit.peek(r, f"login-fail:{name}", s.login_window_seconds) >= s.login_max_failures:
            raise ratelimit.RateLimited(s.login_window_seconds)
    except ratelimit.RateLimited as exc:
        audit.record("auth.login", "limited", username=name, ip=ip, status_code=429)
        raise HTTPException(429, "Too many sign-in attempts; wait a while and try again",
                            headers={"Retry-After": str(exc.retry_after)}) from exc

    user = db.scalar(select(User).where(User.username == name))
    ok = passwords.verify_password(body.password, user.password_hash if user else passwords.DUMMY_HASH)
    if not ok or user is None or user.disabled:
        ratelimit.hit(r, f"login-fail:{name}", 10 ** 6, s.login_window_seconds)
        audit.record("auth.login", "denied", user_id=user.id if user else None, username=name, ip=ip,
                     status_code=401, reason="disabled" if (ok and user and user.disabled) else "bad credentials")
        raise HTTPException(401, "Wrong username or password")   # same message either way

    ratelimit.clear(r, f"login-fail:{name}", s.login_window_seconds)
    if passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(body.password)
    user.last_login_at = sessions.now()
    db.commit()
    token, sess = sessions.create(db, user, client=request.headers.get("user-agent", ""), ip=ip)
    _set_cookie(response, token)
    audit.record("auth.login", "ok", user_id=user.id, username=user.username, ip=ip, status_code=200)
    return _me(user, sess)


@router.post("/logout")
def logout(response: Response, caller: Caller = Depends(current_user), db: Session = Depends(get_db)):
    sessions.revoke(db, caller.session_id)
    response.delete_cookie(sessions.COOKIE, path="/")
    return {"signed_out": True}


@router.get("/me")
def me(caller: Caller = Depends(current_user), db: Session = Depends(get_db)):
    return _me(users.get(db, caller.user_id), db.get(AuthSession, caller.session_id))


@router.post("/password")
def change_password(body: PasswordIn, request: Request, response: Response,
                    caller: Caller = Depends(current_user), db: Session = Depends(get_db)):
    user = users.get(db, caller.user_id)
    if not passwords.verify_password(body.current_password, user.password_hash):
        raise HTTPException(403, "Current password is wrong")
    try:
        users.set_password(db, user, body.new_password)  # signs out every session, this one included …
    except users.UserError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.refresh(user)
    if caller.via == "cookie":                            # … so the browser gets a fresh one
        token, _ = sessions.create(db, user, client=request.headers.get("user-agent", ""), ip=client_ip(request))
        _set_cookie(response, token)
    return {"changed": True}


@router.get("/sessions")
def my_sessions(caller: Caller = Depends(current_user), db: Session = Depends(get_db)):
    return _sessions(db, AuthSession.user_id == caller.user_id, caller)


def _sessions(db: Session, where, caller: Caller) -> list[dict]:
    t = sessions.now()
    rows = db.execute(select(AuthSession, User.username).join(User, User.id == AuthSession.user_id).where(where)
                      .where(AuthSession.revoked_at.is_(None), AuthSession.expires_at > t)
                      .order_by(AuthSession.last_seen_at.desc()).limit(100)).all()
    return [{"id": str(sess.id), "username": name, "client": sess.client, "ip": sess.ip,
             "created_at": sess.created_at, "last_seen_at": sess.last_seen_at, "expires_at": sess.expires_at,
             "current": sess.id == caller.session_id} for sess, name in rows]


@router.post("/sessions/{session_id}/revoke")
def revoke_session(session_id: uuid.UUID, caller: Caller = Depends(current_user), db: Session = Depends(get_db)):
    sess = db.get(AuthSession, session_id)
    if sess is None or (sess.user_id != caller.user_id and not caller.has("admin")):
        raise HTTPException(404, "Session not found")
    return {"revoked": sessions.revoke(db, session_id)}


# ---- admin ---------------------------------------------------------------------------------

@admin_router.get("/auth/users")
def list_users(_: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    return [users.public(u) for u in db.scalars(select(User).order_by(User.created_at))]


@admin_router.post("/auth/users", status_code=201)
def create_user(body: UserIn, _: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    try:
        return users.public(users.create(db, body.username, body.password, body.role))
    except users.UserError as exc:
        raise HTTPException(422, str(exc)) from exc


@admin_router.put("/auth/users/{user_id}")
def update_user(user_id: uuid.UUID, body: UserPatch, _: Caller = Depends(require("admin")),
                db: Session = Depends(get_db)):
    try:
        return users.public(users.update(db, users.get(db, user_id), role=body.role, disabled=body.disabled))
    except users.UserError as exc:
        raise HTTPException(409 if "last active admin" in str(exc) else 422, str(exc)) from exc


@admin_router.post("/auth/users/{user_id}/password")
def reset_password(user_id: uuid.UUID, body: ResetIn, _: Caller = Depends(require("admin")),
                   db: Session = Depends(get_db)):
    try:
        users.set_password(db, users.get(db, user_id), body.new_password)
    except users.UserError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"reset": True, "sessions_signed_out": True}


@admin_router.get("/auth/sessions/all")
def all_sessions(caller: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    return _sessions(db, True, caller)


@admin_router.get("/audit")
def audit_log(limit: int = 100, before_id: int | None = None, username: str | None = None,
              outcome: Literal["ok", "denied", "failed", "error", "limited"] | None = None,
              action: str | None = None, _: Caller = Depends(require("admin")), db: Session = Depends(get_db)):
    stmt = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(max(limit, 1), 500))
    if before_id:
        stmt = stmt.where(AuditEvent.id < before_id)
    if username:
        stmt = stmt.where(AuditEvent.username == username.strip().lower())
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    if action:
        stmt = stmt.where(AuditEvent.action.startswith(action[:96]))
    rows = db.scalars(stmt).all()
    since = sessions.now().replace(hour=0, minute=0, second=0, microsecond=0)
    counts = dict(db.execute(select(AuditEvent.outcome, func.count()).where(AuditEvent.ts >= since)
                             .group_by(AuditEvent.outcome)).all())
    return {"events": [{"id": e.id, "ts": e.ts, "username": e.username, "action": e.action, "target": e.target,
                        "outcome": e.outcome, "status_code": e.status_code, "ip": e.ip, "detail": e.detail}
                       for e in rows],
            "today": counts}

