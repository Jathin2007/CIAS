"""Account administration from the terminal (no API, no browser needed):

    docker compose exec api python -m rendergrid.manage create-user admin --role admin
    docker compose exec api python -m rendergrid.manage reset-password admin
    docker compose exec api python -m rendergrid.manage list-users
    docker compose exec api python -m rendergrid.manage issue-token admin   # for scripts/*.sh

Passwords are read with getpass (or RG_NEW_PASSWORD for non-interactive use) — never from argv,
which other processes can see.
"""

import argparse
import getpass
import os
import sys

from sqlalchemy import select

from rendergrid.db import SessionLocal
from rendergrid.models import ROLES, User
from rendergrid.security import audit, sessions, users


def _password() -> str:
    if os.environ.get("RG_NEW_PASSWORD"):
        return os.environ["RG_NEW_PASSWORD"]
    a = getpass.getpass("Password (12+ characters): ")
    if a != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match")
    return a


def _user(db, name: str) -> User:
    u = db.scalar(select(User).where(User.username == name.strip().lower()))
    if u is None:
        sys.exit(f"No user named {name!r}")
    return u


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m rendergrid.manage")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("username")
    c.add_argument("--role", choices=ROLES, default="viewer")
    r = sub.add_parser("reset-password")
    r.add_argument("username")
    t = sub.add_parser("issue-token", help="print a script token (Bearer) for this user")
    t.add_argument("username")
    sub.add_parser("list-users")
    args = ap.parse_args()

    with SessionLocal() as db:
        try:
            if args.cmd == "create-user":
                u = users.create(db, args.username, _password(), args.role)
                audit.record("cli.create-user", "ok", user_id=u.id, username=u.username, role=u.role)
                print(f"created {u.username} ({u.role})")
            elif args.cmd == "reset-password":
                u = _user(db, args.username)
                users.set_password(db, u, _password())
                audit.record("cli.reset-password", "ok", user_id=u.id, username=u.username)
                print(f"password reset for {u.username}; their sessions were signed out")
            elif args.cmd == "issue-token":
                u = _user(db, args.username)
                token, _ = sessions.create(db, u, script=True)
                audit.record("cli.issue-token", "ok", user_id=u.id, username=u.username)
                print(token)
            else:
                for u in db.scalars(select(User).order_by(User.created_at)):
                    print(f"{u.username:24} {u.role:9} {'disabled' if u.disabled else 'active':9} last login {u.last_login_at}")
        except users.UserError as exc:
            sys.exit(str(exc))


if __name__ == "__main__":
    main()
