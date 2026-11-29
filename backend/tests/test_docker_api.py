"""The controller's Docker client: hardened template and ownership guard.
Uses an in-memory fake Docker API — no real containers are touched."""

import json

import httpx
import pytest

from rendergrid.orchestration import docker_api
from rendergrid.orchestration.docker_api import DockerAPI, NotManaged, worker_template

MANAGED = {"com.rendergrid.role": "media-worker", "com.rendergrid.managed-by": "controller",
           "com.rendergrid.project": "rendergrid"}
OTHER = {"com.docker.compose.project": "steward-main"}
IDS = {"a" * 64: MANAGED, "b" * 64: OTHER}


def fake_docker(calls):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        cid = req.url.path.split("/")[2] if req.url.path.startswith("/containers/") else None
        if req.method == "GET" and req.url.path == "/containers/json":
            return httpx.Response(200, json=[{"Id": k, "Labels": v, "State": "running"} for k, v in IDS.items()])
        if req.method == "GET" and req.url.path.endswith("/json"):
            return httpx.Response(200, json={"Config": {"Labels": IDS.get(cid, {})}})
        if req.method == "POST" and req.url.path == "/containers/create":
            calls.append(("BODY", json.loads(req.content)))
            return httpx.Response(201, json={"Id": "c" * 64})
        return httpx.Response(204)
    return handler


@pytest.fixture
def api():
    calls = []
    d = DockerAPI(base_url="http://docker-proxy")
    d.http = httpx.Client(base_url="http://docker-proxy", transport=httpx.MockTransport(fake_docker(calls)))
    return d, calls


def test_worker_template_is_hardened(monkeypatch):
    monkeypatch.setenv("RG_DATABASE_URL", "postgresql+psycopg://x@db/rg")
    monkeypatch.setenv("SOME_UNRELATED_SECRET", "do-not-leak")
    t = worker_template("abc123")
    hc = t["HostConfig"]
    assert hc["Privileged"] is False and hc["CapDrop"] == ["ALL"] and hc["ReadonlyRootfs"] is True
    assert "no-new-privileges" in hc["SecurityOpt"] and hc["PidsLimit"] == 256
    assert hc["Memory"] == hc["MemorySwap"] and hc["NanoCpus"] > 0
    assert hc["RestartPolicy"] == {"Name": "no"}
    assert hc["Mounts"] == [{"Type": "volume", "Source": "rendergrid_rg-media", "Target": "/data"},
                            {"Type": "volume", "Source": "rendergrid_rg-models", "Target": "/models", "ReadOnly": True}]
    assert "Binds" not in hc  # no host paths
    assert t["User"] == "10001"
    assert all(t["Labels"][k] == v for k, v in MANAGED.items())
    assert t["Labels"]["com.docker.compose.project"] == ""  # inherited compose labels neutralised
    env = "\n".join(t["Env"])
    assert "RG_DATABASE_URL=" in env and "do-not-leak" not in env


def test_lists_only_rendergrid_containers(api):
    d, _ = api
    assert [c["Id"][0] for c in d.list_workers()] == ["a"]


def test_refuses_to_touch_containers_it_does_not_manage(api):
    d, calls = api
    for op in (d.stop, d.kill, d.remove):
        with pytest.raises(NotManaged):
            op("b" * 64)
    assert not any(m in ("POST", "DELETE") for m, _ in calls)  # nothing mutating was sent


def test_manages_its_own_workers(api):
    d, calls = api
    cid, name = d.create_worker()
    assert name.startswith("rendergrid-mw-")
    d.stop("a" * 64, 5)
    d.remove("a" * 64)
    paths = [p for m, p in calls if m in ("POST", "DELETE")]
    assert paths == ["/containers/create", f"/containers/{'c' * 64}/start",
                     f"/containers/{'a' * 64}/stop", f"/containers/{'a' * 64}"]


def test_rejects_malformed_container_ids(api):
    d, _ = api
    with pytest.raises(ValueError):
        d.inspect("../../images/json")


def test_module_exposes_no_generic_request_method():
    public = {n for n in dir(DockerAPI) if not n.startswith("_")}
    assert public == {"ping", "info", "list_rendergrid", "list_workers", "inspect", "inspect_self", "stats",
                      "create_worker", "stop", "kill", "remove", "pause", "unpause"}  # pause: Chaos Lab
    assert not hasattr(docker_api, "subprocess")


def test_chaos_pause_only_touches_managed_workers(api):
    d, calls = api
    d.pause("a" * 64)
    d.unpause("a" * 64)
    assert ("POST", f"/containers/{'a' * 64}/pause") in calls and ("POST", f"/containers/{'a' * 64}/unpause") in calls
    with pytest.raises(NotManaged):
        d.pause("b" * 64)  # another project's container: refused before any POST
    assert ("POST", f"/containers/{'b' * 64}/pause") not in calls


def test_stale_controller_follows_the_rebuilt_worker_image(monkeypatch):
    """Found live: after rebuilding only the API image, the controller (still on the old build)
    treated every freshly created worker as outdated and replaced it in a loop."""
    from rendergrid.orchestration import controller as ctl

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/json"):
            return httpx.Response(200, json={"Image": "sha256:new", "Config": {"Labels": MANAGED}})
        return httpx.Response(204)

    c = ctl.Controller()
    c.docker.http = httpx.Client(base_url="http://docker-proxy", transport=httpx.MockTransport(handler))
    events = []
    monkeypatch.setattr(c, "event", lambda kind, msg, *a, **k: events.append(kind))
    c.image_id = c.own_image = "sha256:old"
    c.track_image("a" * 64)
    c.track_image("a" * 64)
    assert c.image_id == "sha256:new"                 # new workers define the current build
    assert events == ["controller_outdated"]          # said once, with what to do
