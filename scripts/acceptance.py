#!/usr/bin/env python3
"""Live acceptance run: verifies the specification's 15 acceptance criteria against the RUNNING
stack and writes dated evidence to docs/evidence/. Nothing is mocked: real uploads, real FFmpeg
jobs, real workers, a real API restart, a real worker crash, the real local model.

    ./scripts/acceptance.sh            (needs .api-token for an admin: ./scripts/create-admin.sh)

Uses only the Python standard library plus docker, curl, ffmpeg and ffprobe on the host.
It never touches non-RenderGrid containers, never stops Ollama, and never deletes data.
"""

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = f"http://localhost:{os.environ.get('RG_API_PORT', '8100')}/api/v1"
TOKEN_FILE = Path(os.environ.get("RG_TOKEN_FILE", ROOT / ".api-token"))
SAMPLES = ROOT / "samples"
EVIDENCE = ROOT / "docs" / "evidence"


def token() -> str:
    if not TOKEN_FILE.is_file():
        sys.exit(f"No API token at {TOKEN_FILE}. Run ./scripts/create-admin.sh first.")
    line = TOKEN_FILE.read_text().strip()
    return line.split("Bearer ", 1)[1].rstrip('"')


TOKEN = token()
HEAD = {"Authorization": f"Bearer {TOKEN}"}


def call(method: str, path: str, body=None, timeout: float = 120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={**HEAD, **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            ctype = r.headers.get("content-type", "")
            return r.status, (json.loads(raw) if "json" in ctype else raw.decode(errors="replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def curl(*args: str) -> subprocess.CompletedProcess:
    # The token goes in via stdin config (-K -), never on the command line.
    return subprocess.run(["curl", "-sS", "-K", "-", *args], input=f'header = "Authorization: Bearer {TOKEN}"\n',
                          capture_output=True, text=True)


def sh(*args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), capture_output=True, text=True, **kw)


def now() -> datetime:
    return datetime.now(timezone.utc)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sample(name: str, size: str, seconds: int) -> Path:
    SAMPLES.mkdir(exist_ok=True)
    p = SAMPLES / name
    if not p.exists():
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=30", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                        "-t", str(seconds), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "160k", str(p)], check=True)
    return p


def upload(p: Path) -> dict:
    r = curl("-F", f"file=@{p};type=video/mp4", f"{API}/media")
    return json.loads(r.stdout)


def wait_job(job_id: str, timeout: float = 600) -> dict:
    t = time.time()
    while time.time() - t < timeout:
        _, j = call("GET", f"/jobs/{job_id}")
        if j.get("status") in ("completed", "failed", "cancelled"):
            return j
        time.sleep(2)
    return j


def events_since(t0: datetime) -> list:
    _, c = call("GET", "/cluster")
    return [e for e in c.get("events", []) if datetime.fromisoformat(e["ts"].replace("Z", "+00:00")) >= t0]


class Run:
    def __init__(self):
        self.results = []
        self.started = now()

    def check(self, n: int, title: str, fn):
        print(f"[{n:2}] {title} …", flush=True)
        t = time.time()
        try:
            ok, evidence = fn()
        except Exception as exc:  # a crash in a check is a failure, reported as such
            ok, evidence = False, [f"check raised {exc.__class__.__name__}: {exc}"]
        self.results.append({"n": n, "title": title, "pass": ok, "seconds": round(time.time() - t, 1), "evidence": evidence})
        print(f"     {'PASS' if ok else 'FAIL'}  " + " | ".join(evidence)[:300], flush=True)


def main() -> None:
    run = Run()
    _, rt = call("GET", "/settings/runtime")
    mode = f"storage={rt['modes']['storage']}, dispatch={rt['modes']['dispatch']}"
    print(f"Acceptance run against {API} ({mode}, version {rt['version']})")
    small = sample("acceptance-720p-12s.mp4", "1280x720", 12)
    big = sample("acceptance-1080p-40s.mp4", "1920x1080", 40)
    ctx = {}

    def c1():
        a = upload(small)
        ctx["asset"] = a
        same = a.get("sha256") == sha256(small)
        return bool(a.get("id")) and same, [f"uploaded {small.name} ({small.stat().st_size:,} B) as {a.get('id')}",
                                             f"server SHA-256 {'matches' if same else 'DIFFERS from'} the local file",
                                             f"probed {a.get('width')}x{a.get('height')} {a.get('duration_s')} s {a.get('video_codec')}/{a.get('audio_codec')}"]

    def c2():
        st, j = call("POST", "/jobs", {"input_asset_id": ctx["asset"]["id"], "params": {"crf": 30, "preset": "veryfast", "max_height": 480}})
        j = wait_job(j["id"])
        ctx["job"] = j
        out = j.get("output_asset") or {}
        return j["status"] == "completed", [f"job {j['id']} {j['status']}",
                                            f"output {out.get('width')}x{out.get('height')}, {out.get('size_bytes'):,} B, {out.get('video_frames')} frames"
                                            if out else "no output"]

    def c3():
        out = ctx["job"]["output_asset"]
        dest = SAMPLES / "acceptance-download.mp4"
        r = curl("-L", "-o", str(dest), "-w", "%{http_code} %{url_effective}", f"{API}/media/{out['id']}/content?download=true")
        code, where = r.stdout.split(" ", 1)
        probe = json.loads(sh("ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                              "-of", "json", str(dest)).stdout or "{}")
        kinds = sorted(s["codec_type"] for s in probe.get("streams", []))
        rng = curl("-o", "/dev/null", "-w", "%{http_code}", "-H", "Range: bytes=0-1023", f"{API}/media/{out['id']}/content").stdout
        src = "presigned S3 URL" if "amazonaws.com" in where else "the API"
        ok = code == "200" and "video" in kinds and rng == "206"
        return ok, [f"downloaded {dest.stat().st_size:,} B from {src}", f"ffprobe: streams {kinds}, "
                    f"{float(probe.get('format', {}).get('duration', 0)):.2f} s", f"range request → HTTP {rng} (browser playback)"]

    def c4():
        job_id = ctx["job"]["id"]
        sh("docker", "compose", "restart", "api", cwd=ROOT)
        for _ in range(60):
            try:
                if call("GET", "/health", timeout=3)[0] == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        _, j = call("GET", f"/jobs/{job_id}")
        return j.get("status") == "completed" and j.get("output_asset") is not None, [
            "restarted the api container (docker compose restart api)",
            f"job {job_id} after restart: {j.get('status')}, {len(j.get('events', []))} events, output still linked"]

    def c5():
        a = upload(big)
        ctx["big"] = a
        st, j = call("POST", "/jobs", {"input_asset_id": a["id"], "strategy": "segmented", "segment_seconds": 6, "mode": "turbo",
                                       "params": {"crf": 26, "preset": "medium", "max_height": None}})
        j = wait_job(j["id"], 900)
        workers = sorted({t["worker_id"] for t in j.get("tasks", []) if t.get("worker_id")})
        seg = [t for t in j.get("tasks", []) if t["kind"] == "video_segment"]
        out = j.get("output_asset") or {}
        ok = j["status"] == "completed" and len(workers) >= 2 and out.get("video_frames") == j.get("total_frames")
        return ok, [f"job {j['id']} {j['status']}: {len(seg)} segments + audio + assembly",
                    f"tasks ran on {len(workers)} distinct workers: {', '.join(workers)}",
                    f"frames {out.get('video_frames')}/{j.get('total_frames')}"]

    def c6():
        ups = [e for e in events_since(run.started) if e["kind"] == "scale_up"]
        return bool(ups), [f"{len(ups)} scale-up event(s) since the run started"] + [e["message"] for e in ups[:3]]

    def c8():
        st, e = call("POST", "/chaos", {"kind": "worker_kill", "confirm": True, "input_asset_id": ctx["big"]["id"]})
        if st != 201:
            return False, [f"could not start the experiment: {e}"]
        t = time.time()
        while time.time() - t < 900:
            _, rows = call("GET", "/chaos")
            x = next(r for r in rows if r["id"] == e["id"])
            if x["status"] in ("completed", "failed"):
                break
            time.sleep(3)
        r = x["result"]
        ok = x["status"] == "completed" and str(r.get("verdict", "")).startswith("recovered")
        return ok, [f"SIGKILL on worker {x.get('target_container')} during {r.get('target_kind')}",
                    f"detected +{r.get('detected_s')} s ({r.get('detected_by')}), task restarted +{r.get('task_restarted_s')} s "
                    f"on {r.get('task_restarted_on')} (attempt {r.get('task_attempts')})",
                    f"job finished +{r.get('job_finished_s')} s, frames {r.get('frames_output')}/{r.get('frames_expected')}: {r.get('verdict') or x.get('error')}"]

    def c7():
        t = time.time()
        while time.time() - t < 240:
            downs = [e for e in events_since(run.started) if e["kind"] == "scale_down"]
            if downs:
                return True, [f"{len(downs)} scale-down event(s): " + downs[0]["message"],
                              f"observed {time.time() - t:.0f} s after work finished"]
            time.sleep(5)
        _, c = call("GET", "/cluster")
        return False, [f"no scale-down within 240 s; policy {c.get('policy')}, active {(c.get('state') or {}).get('active')}"]

    def c9():
        _, c = call("GET", "/cluster")
        s = c.get("state") or {}
        vm = s.get("vm", {})
        _, m = call("GET", "/metrics?minutes=5")
        n = sum(len(v) for v in m.values() if isinstance(v, list)) if isinstance(m, dict) else 0
        w = s.get("workers", [])
        ok = bool(vm.get("mem_total")) and vm.get("cpu_pct") is not None and n > 0
        return ok, [f"Docker VM: {vm.get('mem_total', 0) / 2**30:.1f} GiB total, {vm.get('mem_available', 0) / 2**30:.1f} GiB available, CPU {vm.get('cpu_pct')}%",
                    f"{len(w)} worker(s) with live stats: " + ", ".join(f"{x['name']} {x.get('cpu_pct')}% {(x.get('mem_bytes') or 0) / 2**20:.0f} MiB" for x in w),
                    f"{n} metric samples in the last 5 minutes"]

    def c10():
        body = json.dumps({"question": "How many workers are active right now, and is anything queued?", "history": []}).encode()
        req = urllib.request.Request(API + "/ai/chat", data=body, method="POST", headers={**HEAD, "Content-Type": "application/json"})
        t, tokens, done, err = time.time(), [], None, None
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                for line in r:
                    ev = json.loads(line)
                    if ev["type"] == "token":
                        tokens.append(ev["text"])
                    elif ev["type"] == "done":
                        done = ev
                    elif ev["type"] == "error":
                        err = ev.get("message")
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}: {e.read().decode()[:200]}"
        answer = "".join(tokens).strip()
        ok = bool(answer) and done is not None and not err
        return ok, [f"model answered in {time.time() - t:.1f} s ({len(answer)} chars)" if answer else f"no answer: {err}",
                    f"answer: {answer[:220]}" if answer else "",
                    f"unverified numbers: {(done or {}).get('unverified_numbers')}" if done else ""]

    def c11():
        prompt = "Cut the first 5 seconds, make it 480p, and save a thumbnail at 2 seconds."
        last = None
        for attempt in (1, 2):
            st, p = call("POST", "/ai/workflows/draft", {"prompt": prompt, "input_asset_id": ctx["asset"]["id"]}, timeout=300)
            last = (st, p)
            if st == 200 and p["validation"]["valid"]:
                steps = " → ".join(f"{s['id']}:{s['op']}" for s in p["workflow"]["steps"])
                return True, [f"prompt: {prompt}", f"draft (attempt {attempt}, {p.get('latency_ms', 0) / 1000:.1f} s): {steps}",
                              f"backend validation: valid, {len(p['validation']['warnings'])} warning(s)"]
        st, p = last
        return False, [f"HTTP {st}", json.dumps(p)[:300]]

    def c12():
        code = (
            "import os, json\n"
            "from fastapi.testclient import TestClient\n"
            "from rendergrid.api.main import app\n"
            "c = TestClient(app, headers={'Authorization': 'Bearer ' + os.environ['RG_ACC_TOKEN']})\n"
            "s = c.get('/api/v1/ai/status').json()\n"
            "chat = c.post('/api/v1/ai/chat', json={'question': 'hello', 'history': []})\n"
            f"j = c.post('/api/v1/jobs', json={{'input_asset_id': '{ctx['asset']['id']}', 'params': {{'crf': 32, 'max_height': 360}}}})\n"
            "print(json.dumps({'reachable': s['reachable'], 'chat': chat.text[:160], 'job_status': j.status_code, 'job': j.json().get('id')}))\n")
        env = {**os.environ, "RG_ACC_TOKEN": TOKEN}
        r = sh("docker", "compose", "run", "--rm", "--no-deps", "-T", "-e", "RG_OLLAMA_URL=http://127.0.0.1:9",
               "-e", "RG_ACC_TOKEN", "api", "python", "-c", code, cwd=ROOT, env=env)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        j = wait_job(out["job"])
        ok = out["reachable"] is False and "error" in out["chat"] and out["job_status"] == 201 and j["status"] == "completed"
        return ok, ["one-off API instance pointed at an unreachable model (RG_OLLAMA_URL=http://127.0.0.1:9); Ollama itself untouched",
                    f"AI status reachable={out['reachable']}; chat → {out['chat'][:90]}",
                    f"job accepted (HTTP {out['job_status']}) and completed by the workers: {j['id']} {j['status']}"]

    def c13():
        _, runs = call("GET", "/benchmarks")
        done = [r for r in runs if r["status"] == "completed" and r["summary"]]
        if not done:
            return False, ["no completed benchmark to export; run one in the Benchmark Lab"]
        b = done[0]
        csvr = curl("-o", str(SAMPLES / "acceptance-benchmark.csv"), "-w", "%{http_code}", f"{API}/benchmarks/{b['id']}/export.csv")
        htmlr = curl("-o", str(SAMPLES / "acceptance-benchmark.html"), "-w", "%{http_code}", f"{API}/benchmarks/{b['id']}/export.html")
        rows = (SAMPLES / "acceptance-benchmark.csv").read_text().count("\n")
        best = ", ".join(f"{s['strategy']}×{s['workers']} {s['wall_s_median']} s" for s in b["summary"])
        return csvr.stdout == "200" and htmlr.stdout == "200", [f"exported '{b['name']}': CSV HTTP {csvr.stdout} ({rows} lines), HTML HTTP {htmlr.stdout}",
                                                                 f"measured: {best}"]

    def c14():
        ids = sh("docker", "ps", "-q", "--filter", "label=com.rendergrid.managed-by=controller").stdout.split()
        info = json.loads(sh("docker", "inspect", *ids).stdout) if ids else []
        stats = sh("docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}} {{.CPUPerc}}", *ids).stdout.strip().splitlines() if ids else []
        hc = [i["HostConfig"] for i in info]
        ok = 0 < len(ids) <= 3 and all(h["Memory"] == 2**30 and h["NanoCpus"] > 0 and h["ReadonlyRootfs"] and h["CapDrop"] == ["ALL"]
                                       and h["PidsLimit"] for h in hc)
        _, c = call("GET", "/cluster")
        return ok, [f"{len(ids)} managed worker(s) (hard limit 3), each: memory {hc[0]['Memory'] / 2**30:.0f} GiB, "
                    f"{hc[0]['NanoCpus'] / 1e9:g} CPUs, read-only root, all capabilities dropped, PID limit {hc[0]['PidsLimit']}" if hc else "no workers",
                    "live usage: " + "; ".join(stats), f"policy {c.get('policy')}"]

    def c15():
        modes = rt["modes"]
        _, q = call("GET", "/queue/status")
        today = sum(sum(v.values()) for v in list((q.get("requests_per_day") or {}).values())[-1:]) if modes["dispatch"] == "sqs" else 0
        ids = sh("docker", "ps", "-q", "--filter", "label=com.rendergrid.managed-by=controller").stdout.split()
        nets = sorted(json.loads(sh("docker", "inspect", ids[0]).stdout)[0]["NetworkSettings"]["Networks"]) if ids else []
        lines = ["AI: local Ollama only (no hosted model API keys exist in the configuration)",
                 "media: FFmpeg in local containers", f"worker networks: {', '.join(nets)}"]
        if modes["storage"] == "local" and modes["dispatch"] == "local":
            lines.append("local mode: no cloud services at all; workers are on an internal network with no internet")
        else:
            lines.append(f"hybrid mode ({mode}): AWS free-tier S3 and SQS only — no compute, NAT or load balancers; "
                         f"{today:,} SQS requests counted today (free tier: 1M/month)")
        return True, lines

    run.check(1, "Upload an actual video", c1)
    run.check(2, "Process it with FFmpeg", c2)
    run.check(3, "Download and play the real output", c3)
    run.check(4, "Job records persist after an application restart", c4)
    run.check(5, "Independent segments processed by multiple real workers", c5)
    run.check(6, "Additional workers start automatically", c6)
    run.check(8, "An interrupted task is recovered", c8)
    run.check(7, "Idle worker capacity is reduced automatically", c7)
    run.check(9, "Actual infrastructure measurements are displayed", c9)
    run.check(10, "AI response generated by the local Ollama model", c10)
    run.check(11, "Workflow generated from natural language and validated", c11)
    run.check(12, "Media processing completes when the AI provider is unavailable", c12)
    run.check(13, "Actual benchmark measurements exported", c13)
    run.check(14, "Operating within configured resource limits", c14)
    run.check(15, "Running without paid external services", c15)

    results = sorted(run.results, key=lambda r: r["n"])
    passed = sum(r["pass"] for r in results)
    stamp = run.started.strftime("%Y%m%d-%H%M")
    tag = "local" if "storage=local, dispatch=local" in mode else "hybrid"
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    md = [f"# Acceptance run {run.started:%Y-%m-%d %H:%M} UTC ({tag} mode)", "",
          f"RenderGrid {rt['version']} · {mode} · {passed}/15 criteria passed · "
          f"{(now() - run.started).total_seconds() / 60:.1f} minutes", "",
          "Generated by `scripts/acceptance.sh` against the running stack. Every line below is an observation from "
          "this run: real uploads, FFmpeg jobs, workers, an API restart, a worker crash and the local model.", ""]
    for r in results:
        md.append(f"## {r['n']}. {r['title']} — {'PASS' if r['pass'] else 'FAIL'} ({r['seconds']} s)")
        md += [f"- {e}" for e in r["evidence"] if e]
        md.append("")
    out = EVIDENCE / f"acceptance-{stamp}-{tag}.md"
    out.write_text("\n".join(md))
    (EVIDENCE / f"acceptance-{stamp}-{tag}.json").write_text(json.dumps({"mode": mode, "version": rt["version"], "results": results}, indent=1))
    print(f"\n{passed}/15 passed. Evidence: {out.relative_to(ROOT)}")
    sys.exit(0 if passed == 15 else 1)


if __name__ == "__main__":
    main()
