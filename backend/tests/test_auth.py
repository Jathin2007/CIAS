"""Phase 5 security: sign-in, sessions, roles, ownership, CSRF guard, rate limits, audit log."""

import os
import subprocess
import uuid
from datetime import timedelta

from sqlalchemy import select, update

from conftest import PROD_SCRYPT, TEST_PASSWORD, make_user, new_client
from rendergrid.db import SessionLocal
from rendergrid.models import AIAction, AuditEvent, AuthSession, Job, User
from rendergrid.security import passwords, sessions
from rendergrid.worker import Worker

V1 = "/api/v1"


def upload(c, path):
    with path.open("rb") as f:
        return c.post(f"{V1}/media", files={"file": ("clip.mp4", f, "video/mp4")})


def audit(action_prefix: str = "") -> list[AuditEvent]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEvent).where(AuditEvent.action.startswith(action_prefix))
                               .order_by(AuditEvent.id)))


# ---- sign-in -----------------------------------------------------------------------------

def test_everything_but_health_and_sign_in_needs_a_session(anon):
    assert anon.get(f"{V1}/health").status_code == 200
    assert anon.get(f"{V1}/auth/status").json() == {"users_exist": False, "bootstrap": "./scripts/create-admin.sh"}
    for path in ("/system/overview", "/media", "/jobs", "/cluster", "/storage/status", "/queue/status",
                 "/ai/status", "/workflows", "/auth/me", "/audit"):
        assert anon.get(f"{V1}{path}").status_code == 401, path


def test_login_logout_and_generic_failure_message(anon):
    make_user("alice", "operator")
    wrong = anon.post(f"{V1}/auth/login", json={"username": "alice", "password": "nope nope nope"})
    unknown = anon.post(f"{V1}/auth/login", json={"username": "mallory", "password": "nope nope nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()  # does not reveal which usernames exist
    ok = anon.post(f"{V1}/auth/login", json={"username": "ALICE ", "password": TEST_PASSWORD})
    assert ok.status_code == 200 and ok.json()["role"] == "operator"
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert anon.get(f"{V1}/auth/me").json()["username"] == "alice"
    assert anon.post(f"{V1}/auth/logout").status_code == 200
    assert anon.get(f"{V1}/auth/me").status_code == 401
    outcomes = [(e.username, e.outcome) for e in audit("auth.login")]
    assert outcomes == [("alice", "denied"), ("mallory", "denied"), ("alice", "ok")]
    assert all("password" not in str(e.detail) for e in audit())


def test_repeated_failures_lock_the_username(anon):
    make_user("bob", "viewer")
    for _ in range(5):
        assert anon.post(f"{V1}/auth/login", json={"username": "bob", "password": "x" * 12}).status_code == 401
    r = anon.post(f"{V1}/auth/login", json={"username": "bob", "password": TEST_PASSWORD})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0  # even the right password waits
    assert audit("auth.login")[-1].outcome == "limited"


def test_tokens_are_stored_hashed_and_expire(anon, db):
    make_user("carol", "viewer")
    anon.post(f"{V1}/auth/login", json={"username": "carol", "password": TEST_PASSWORD})
    token = anon.cookies.get(sessions.COOKIE)
    row = db.scalars(select(AuthSession)).one()
    assert token.startswith("rgs_") and row.token_hash == sessions.token_hash(token) and token not in row.token_hash
    db.execute(update(AuthSession).values(last_seen_at=sessions.now() - timedelta(hours=3)))  # idle too long
    db.commit()
    assert anon.get(f"{V1}/auth/me").status_code == 401


def test_password_change_signs_out_other_sessions(anon):
    make_user("dave", "operator")
    other = new_client()
    for c in (anon, other):
        c.post(f"{V1}/auth/login", json={"username": "dave", "password": TEST_PASSWORD})
    weak = anon.post(f"{V1}/auth/password", json={"current_password": TEST_PASSWORD, "new_password": "short"})
    assert weak.status_code == 422
    r = anon.post(f"{V1}/auth/password", json={"current_password": TEST_PASSWORD, "new_password": "a much longer passphrase"})
    assert r.status_code == 200
    assert anon.get(f"{V1}/auth/me").status_code == 200   # this browser got a fresh session
    assert other.get(f"{V1}/auth/me").status_code == 401  # the other one is signed out


# ---- CSRF guard --------------------------------------------------------------------------

def test_cookie_writes_need_the_guard_header_and_our_origin(client):
    body = {"autoscale": True, "min_workers": 1, "max_workers": 2}
    no_header = client.put(f"{V1}/cluster/policy", json=body, headers={"X-RenderGrid-Request": ""})
    foreign = client.put(f"{V1}/cluster/policy", json=body, headers={"Origin": "http://localhost:8080"})
    assert no_header.status_code == foreign.status_code == 403
    assert client.put(f"{V1}/cluster/policy", json=body, headers={"Origin": "http://localhost:3000"}).status_code == 200


def test_script_token_works_as_bearer_without_cookie_or_guard(anon, db):
    u = make_user("ops", "admin")
    token, _ = sessions.create(db, u, script=True)
    from fastapi.testclient import TestClient
    from rendergrid.api.main import app
    with TestClient(app) as bare:  # no guard header, no cookie
        h = {"Authorization": f"Bearer {token}"}
        assert bare.put(f"{V1}/cluster/policy", json={"autoscale": True, "min_workers": 1, "max_workers": 3},
                        headers=h).status_code == 200
        assert bare.get(f"{V1}/auth/me", headers={"Authorization": "Bearer rgt_forged"}).status_code == 401
    assert audit("PUT /cluster/policy")[-1].detail.get("via") == "bearer"


# ---- roles and ownership -----------------------------------------------------------------

def test_viewer_reads_but_cannot_change_anything(client, sample_video):
    asset = upload(client, sample_video).json()
    with new_client("vera", "viewer") as v:
        assert v.get(f"{V1}/jobs").status_code == 200 and v.get(f"{V1}/media").status_code == 200
        assert upload(v, sample_video).status_code == 403
        assert v.post(f"{V1}/jobs", json={"input_asset_id": asset["id"], "params": {}}).status_code == 403
        assert v.delete(f"{V1}/media/{asset['id']}").status_code == 403
        assert v.get(f"{V1}/audit").status_code == 403
    denied = [e for e in audit() if e.outcome == "denied" and e.username == "vera"]
    assert {e.action for e in denied} >= {"POST /media", "POST /jobs", "DELETE /media/{asset_id}", "GET /audit"}


def test_operators_change_only_their_own_work(client, sample_video):
    with new_client("olga", "operator") as a, new_client("omar", "operator") as b:
        asset = upload(a, sample_video).json()
        job = a.post(f"{V1}/jobs", json={"input_asset_id": asset["id"], "params": {"crf": 32, "max_height": 240}}).json()
        assert b.post(f"{V1}/jobs/{job['id']}/pause").status_code == 403
        assert b.delete(f"{V1}/media/{asset['id']}").status_code == 403
        assert b.get(f"{V1}/jobs/{job['id']}").status_code == 200           # reading is shared
        assert b.put(f"{V1}/cluster/policy", json={"autoscale": True, "min_workers": 1, "max_workers": 3}).status_code == 403
        assert a.post(f"{V1}/jobs/{job['id']}/pause").status_code == 200
        assert client.post(f"{V1}/jobs/{job['id']}/resume").status_code == 200  # admin may act on anything
    Worker(worker_id="w").drain()
    with SessionLocal() as db:
        j = db.get(Job, uuid.UUID(job["id"]))
        assert j.status == "completed" and j.owner_id is not None
        assert j.output_asset.owner_id == j.owner_id                          # outputs inherit the owner
    ev = audit("POST /jobs/{job_id}/pause")
    assert [(e.username, e.outcome, e.target) for e in ev] == [
        ("omar", "denied", f"job_id={job['id']}"), ("olga", "ok", f"job_id={job['id']}")]


def test_ai_approval_needs_the_permission_of_the_change(client, db):
    act = AIAction(type="set_worker_policy", payload={"autoscale": True, "min_workers": 1, "max_workers": 2},
                   summary="s", reason="r")
    db.add(act)
    db.commit()
    with new_client("otto", "operator") as op:
        assert op.post(f"{V1}/ai/actions/{act.id}/approve").status_code == 403
    r = client.post(f"{V1}/ai/actions/{act.id}/approve")
    assert r.status_code == 200 and r.json()["status"] == "executed"
    db.refresh(act)
    assert db.get(User, act.decided_by).username == "admin"


# ---- account administration --------------------------------------------------------------

def test_admin_manages_accounts_but_never_removes_the_last_admin(client):
    me = client.get(f"{V1}/auth/me").json()
    assert client.put(f"{V1}/auth/users/{me['id']}", json={"role": "viewer"}).status_code == 409
    assert client.put(f"{V1}/auth/users/{me['id']}", json={"disabled": True}).status_code == 409
    weak = client.post(f"{V1}/auth/users", json={"username": "eve", "password": "eve-password-1", "role": "operator"})
    assert weak.status_code == 422 and "username" in weak.json()["detail"]
    eve = client.post(f"{V1}/auth/users", json={"username": "eve", "password": TEST_PASSWORD, "role": "operator"}).json()
    with new_client() as e:
        e.post(f"{V1}/auth/login", json={"username": "eve", "password": TEST_PASSWORD})
        assert e.get(f"{V1}/auth/me").status_code == 200
        client.put(f"{V1}/auth/users/{eve['id']}", json={"disabled": True})
        assert e.get(f"{V1}/auth/me").status_code == 401                     # disabling signs her out
    names = [u["username"] for u in client.get(f"{V1}/auth/users").json()]
    assert names == ["admin", "eve"] and "password_hash" not in str(client.get(f"{V1}/auth/users").json())


def test_cli_creates_users_without_password_on_the_command_line():
    env = {**os.environ, "RG_NEW_PASSWORD": TEST_PASSWORD}
    out = subprocess.run(["python", "-m", "rendergrid.manage", "create-user", "cli-admin", "--role", "admin"],
                         env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    tok = subprocess.run(["python", "-m", "rendergrid.manage", "issue-token", "cli-admin"], env=env,
                         capture_output=True, text=True).stdout.strip()
    assert tok.startswith("rgt_")
    from fastapi.testclient import TestClient
    from rendergrid.api.main import app
    with TestClient(app) as bare:
        assert bare.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()["role"] == "admin"


# ---- limits and hashing ------------------------------------------------------------------

def test_upload_rate_limit(client, sample_video, monkeypatch):
    from rendergrid.config import get_settings
    monkeypatch.setattr(get_settings(), "upload_rate_per_10min", 1)
    assert upload(client, sample_video).status_code == 201
    r = upload(client, sample_video)
    assert r.status_code == 429 and "retry-after" in r.headers
    assert audit("POST /media")[-1].outcome == "limited"


def test_password_hashing_and_policy():
    stored = passwords.hash_password("a passphrase that is long")
    assert passwords.verify_password("a passphrase that is long", stored)
    assert not passwords.verify_password("a passphrase that is lonG", stored)
    assert not passwords.verify_password("anything", "garbage")
    n, r, p = PROD_SCRYPT
    assert (n, r, p) == (2 ** 15, 8, 3)  # OWASP-equivalent production cost
    assert passwords.DUMMY_HASH.startswith(f"scrypt${n}${r}${p}$")
    for bad, name in (("short", ""), ("x" * 129, ""), ("my-name-is-grace", "grace"), ("aaaaaaaaaaaaaaab", "")):
        try:
            passwords.check_password_policy(bad, name)
            raise AssertionError(bad)
        except passwords.WeakPassword:
            pass
