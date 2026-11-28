"""Opaque session tokens. The client holds a random 256-bit token; Postgres holds its SHA-256,
so a database leak does not yield usable sessions. Browser sessions live in an HttpOnly,
SameSite=Strict cookie; scripts send the same kind of token as a Bearer header."""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from rendergrid.config import get_settings
from rendergrid.models import AuthSession, User

COOKIE = "rg_session"
TOKEN_PREFIX = "rgs_"          # browser session
SCRIPT_PREFIX = "rgt_"         # script token (Bearer)
TOUCH_EVERY = timedelta(seconds=60)   # last_seen is written at most once a minute per session


def now() -> datetime:
    return datetime.now(timezone.utc)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(db: Session, user: User, *, client: str = "", ip: str = "", script: bool = False) -> tuple[str, AuthSession]:
    s = get_settings()
    token = (SCRIPT_PREFIX if script else TOKEN_PREFIX) + secrets.token_urlsafe(32)
    ttl = timedelta(days=s.api_token_days) if script else timedelta(hours=s.session_ttl_hours)
    row = AuthSession(token_hash=token_hash(token), user_id=user.id, expires_at=now() + ttl,
                      client=("script token" if script else client)[:160], ip=ip[:64])
    db.add(row)
    db.commit()
    return token, row


def lookup(db: Session, token: str) -> tuple[AuthSession, User] | None:
    """Valid, unexpired, unrevoked session of an enabled user — else None."""
    if not token or not token.startswith((TOKEN_PREFIX, SCRIPT_PREFIX)) or len(token) > 100:
        return None
    row = db.execute(select(AuthSession, User).join(User, User.id == AuthSession.user_id)
                     .where(AuthSession.token_hash == token_hash(token))).first()
    if row is None:
        return None
    sess, user = row
    t = now()
    idle = timedelta(minutes=get_settings().session_idle_minutes)
    is_script = sess.client == "script token"
    if (sess.revoked_at or user.disabled or sess.expires_at <= t
            or sess.created_at < user.password_changed_at
            or (not is_script and t - sess.last_seen_at > idle)):
        return None
    if t - sess.last_seen_at > TOUCH_EVERY:
        db.execute(update(AuthSession).where(AuthSession.id == sess.id).values(last_seen_at=t))
        db.commit()
    return sess, user


def revoke(db: Session, session_id: uuid.UUID) -> bool:
    n = db.execute(update(AuthSession).where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
                   .values(revoked_at=now())).rowcount
    db.commit()
    return bool(n)


def revoke_all(db: Session, user_id: uuid.UUID) -> int:
    n = db.execute(update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
                   .values(revoked_at=now())).rowcount
    db.commit()
    return n
