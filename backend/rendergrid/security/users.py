"""Account management shared by the admin API and the command line (python -m rendergrid.manage)."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rendergrid.models import ROLES, User
from rendergrid.security import passwords, sessions


class UserError(ValueError):
    pass


def count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(User)) or 0


def _active_admins(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(User).where(User.role == "admin", User.disabled.is_(False))) or 0


def create(db: Session, username: str, password: str, role: str) -> User:
    try:
        name = passwords.normalise_username(username)
        passwords.check_password_policy(password, name)
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    if role not in ROLES:
        raise UserError(f"Role must be one of {', '.join(ROLES)}")
    if db.scalar(select(User).where(User.username == name)):
        raise UserError("That username is taken")
    u = User(username=name, password_hash=passwords.hash_password(password), role=role)
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def set_password(db: Session, user: User, password: str) -> None:
    try:
        passwords.check_password_policy(password, user.username)
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    user.password_hash = passwords.hash_password(password)
    user.password_changed_at = func.now()   # sessions created before this stop working
    db.commit()
    sessions.revoke_all(db, user.id)


def update(db: Session, user: User, *, role: str | None = None, disabled: bool | None = None) -> User:
    if role is not None and role not in ROLES:
        raise UserError(f"Role must be one of {', '.join(ROLES)}")
    losing_admin = user.role == "admin" and not user.disabled and (
        (role is not None and role != "admin") or disabled is True)
    if losing_admin and _active_admins(db) <= 1:
        raise UserError("This is the last active admin; create or promote another admin first")
    if role is not None:
        user.role = role
    if disabled is not None:
        user.disabled = disabled
    db.commit()
    if disabled:
        sessions.revoke_all(db, user.id)
    db.refresh(user)
    return user


def get(db: Session, user_id: uuid.UUID) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise UserError("User not found")
    return u


def public(u: User) -> dict:
    return {"id": str(u.id), "username": u.username, "role": u.role, "disabled": u.disabled,
            "created_at": u.created_at, "last_login_at": u.last_login_at, "password_changed_at": u.password_changed_at}
