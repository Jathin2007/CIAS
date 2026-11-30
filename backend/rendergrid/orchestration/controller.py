"""RenderGrid infrastructure controller.

Run with:  python -m rendergrid.orchestration.controller

Every tick (default 5 s):
  1. observe   — managed worker containers (Docker), heartbeats (Redis), demand and
                 policy (Postgres), VM CPU/memory (/proc), per-container stats (Docker)
  2. escalate  — segmented jobs predicted to miss their deadline get parallelism 3
  3. decide    — orchestration.policy.decide (pure function)
  4. act       — create / drain / stop / kill / remove, each recorded as a cluster event
  5. publish   — state to Redis for the API, samples to Postgres for charts
"""

import logging
import signal
import threading
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from rendergrid import queue
from rendergrid.config import get_settings
from rendergrid.db import SessionLocal
from rendergrid.models import ChaosExperiment, ClusterEvent, ClusterPolicy, MetricSample
from rendergrid.orchestration import metrics as m
from rendergrid.orchestration.docker_api import DockerAPI, DockerError, NotManaged
from rendergrid.orchestration.policy import Memory, Policy, Resources, Timing, WorkerView, decide
from rendergrid.services import jobs as job_svc
from rendergrid.services import anomalies, benchmarks, prediction, scheduling, workflows
from rendergrid.services import chaos as chaos_svc

log = logging.getLogger("rendergrid.controller")
DRAINING_KEY = "rg:controller:draining"   # hash container_id -> ISO time of drain request
HOST_UNAVAILABLE = ("macOS host CPU/memory are not observable from inside Docker; "
                    "figures shown are for the Docker Desktop VM and individual containers.")


def utcnow() -> datetime:
    return datetime.now(UTC)


def parse_ts(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


class Controller:
    def __init__(self):
        self.s = get_settings()
        self.docker = DockerAPI()
        self.r = queue.get_redis()
        self.stop = threading.Event()
        self.mem = Memory()
        self.timing = Timing(
            scale_up_cooldown=self.s.scale_up_cooldown_seconds, scale_down_delay=self.s.scale_down_delay_seconds,
            scale_down_cooldown=self.s.scale_down_cooldown_seconds, start_grace=self.s.worker_start_grace_seconds,
            drain_timeout=self.s.drain_timeout_seconds, worker_memory=self.s.worker_memory_bytes,
            vm_memory_reserve=self.s.vm_memory_reserve_bytes, cpu_saturation_pct=self.s.cpu_saturation_pct)
        self.prev_vm_cpu: m.CpuTimes | None = None
        self.cpu_window: deque[float] = deque(maxlen=3)
        self.prev_stats: dict[str, dict] = {}
        self.last_block: tuple[str, float] = ("", 0.0)
        self.last_prune = 0.0
        self.started_at = utcnow()
        self.missing_since: dict[str, datetime] = {}   # container id → first tick without a heartbeat
        # The build new workers get. Starts as the controller's own image and follows the image each
        # newly created worker actually runs (the worker_image tag can be rebuilt while the controller
        # keeps running an older build; comparing with our own image then replaced every new worker).
        self.image_id: str | None = None
        self.own_image: str | None = None
        self.warned_stale = False
        self.last_tick: float | None = None
        self._host_facts: dict | None = None

    # ---- events -------------------------------------------------------------------
    def event(self, kind: str, message: str, container: str | None = None, **data) -> None:
        log.info("%s: %s", kind, message)
        with SessionLocal() as db:
            db.add(ClusterEvent(kind=kind, container=container, message=message, data=data))
            db.commit()

    # ---- observe --------------------------------------------------------------------
    def load_policy(self) -> Policy:
        with SessionLocal() as db:
            p = db.get(ClusterPolicy, 1)
            if p is None:
                p = ClusterPolicy(id=1)
                db.add(p)
                db.commit()
            return Policy(autoscale=p.autoscale, min_workers=p.min_workers, max_workers=p.max_workers)

    def observe_workers(self) -> tuple[list[WorkerView], list[dict]]:
        containers = self.docker.list_rendergrid()
        heartbeats = {hb.get("container") or hb.get("hostname"): hb for hb in queue.list_workers(self.r)}
        draining = self.r.hgetall(DRAINING_KEY)
        views = []
        for c in containers:
            labels = c.get("Labels") or {}
            if labels.get("com.rendergrid.managed-by") != "controller":
                continue
            cid = c["Id"]
            exit_code, oom = None, False
            if c["State"] in ("exited", "dead"):
                try:
                    st = self.docker.inspect(cid).get("State") or {}
                    exit_code, oom = st.get("ExitCode"), bool(st.get("OOMKilled"))
                except DockerError:
                    pass
            hb = heartbeats.get(cid[:12])
            state = "running" if c["State"] == "paused" else c["State"]  # frozen = hung, not stopped
            if hb is not None or state != "running":
                self.missing_since.pop(cid, None)
            else:
                self.missing_since.setdefault(cid, utcnow())
            outdated = bool(self.image_id and c.get("ImageID") and c["ImageID"] != self.image_id)
            # Switching RG_QUEUE_MODE needs workers with different networks/credentials: replace them too.
            outdated |= labels.get("com.rendergrid.dispatch", "local") != self.s.queue_mode
            views.append(WorkerView(
                container_id=cid, name=(c.get("Names") or ["/?"])[0].lstrip("/"), state=state,
                created_at=datetime.fromtimestamp(c["Created"], UTC), heartbeat=heartbeats.get(cid[:12]),
                draining=cid in draining, drain_requested_at=parse_ts(draining.get(cid)),
                exit_code=exit_code, oom_killed=oom, outdated=outdated,
                missing_for=(utcnow() - self.missing_since[cid]).total_seconds() if cid in self.missing_since else 0.0))
        return views, containers

    def observe_resources(self) -> Resources:
        vm_mem = m.read_vm_memory()
        cur = m.read_vm_cpu()
        pct = m.cpu_percent(self.prev_vm_cpu, cur)
        self.prev_vm_cpu = cur
        if pct is not None:
            self.cpu_window.append(pct)
        avg = round(sum(self.cpu_window) / len(self.cpu_window), 1) if self.cpu_window else None
        return Resources(vm_mem_total=vm_mem[0] if vm_mem else None,
                         vm_mem_available=vm_mem[1] if vm_mem else None, vm_cpu_pct=avg)

    def container_stats(self, containers: list[dict]) -> dict[str, dict]:
        out = {}
        for c in containers:
            if c["State"] != "running":
                continue
            cid = c["Id"]
            try:
                st = self.docker.stats(cid)
            except DockerError:
                continue
            cpu = m.container_cpu_percent(self.prev_stats.get(cid), st)
            used, limit = m.container_memory(st)
            self.prev_stats[cid] = st
            labels = c.get("Labels") or {}
            out[cid] = {"name": (c.get("Names") or ["/?"])[0].lstrip("/"),
                        "service": labels.get("com.docker.compose.service") or labels.get("com.rendergrid.role"),
                        "cpu_pct": cpu, "mem_bytes": used, "mem_limit": limit}
        alive = {c["Id"] for c in containers}
        self.prev_stats = {k: v for k, v in self.prev_stats.items() if k in alive}
        return out

    # ---- act --------------------------------------------------------------------------
    def execute(self, actions, decision, demand: int) -> None:
        ctx = {"desired": decision.desired, "active": decision.active, "demand": demand}
        for a in actions:
            try:
                if a.kind == "create":
                    cid, name = self.docker.create_worker()
                    self.track_image(cid)
                    self.event("scale_up", f"Started {name}: {a.reason}", cid[:12], **ctx)
                elif a.kind == "drain":
                    queue.request_drain(self.r, a.worker_id)
                    self.r.hset(DRAINING_KEY, a.container_id, utcnow().isoformat())
                    self.event(a.event or "scale_down", f"Draining {a.worker_id}: {a.reason}", a.container_id[:12], **ctx)
                elif a.kind == "remove":
                    self.docker.remove(a.container_id)
                    self.r.hdel(DRAINING_KEY, a.container_id)
                    self.event(a.event, a.reason, a.container_id[:12], **ctx)
                    if a.event == "worker_failed":
                        self.release(a.container_id, "died (container exited)")
                elif a.kind == "kill":
                    try:
                        self.docker.unpause(a.container_id)  # a frozen (hung) container must thaw to die
                    except DockerError:
                        pass
                    self.docker.kill(a.container_id)
                    self.docker.remove(a.container_id)
                    self.event(a.event, f"{a.reason}; killed and removed", a.container_id[:12], **ctx)
                    self.release(a.container_id, "was unhealthy and was replaced")
                elif a.kind == "stop":
                    self.docker.stop(a.container_id, 30)
                    self.event(a.event, a.reason, a.container_id[:12], **ctx)
                elif a.kind == "block":
                    last_reason, last_t = self.last_block
                    if a.reason != last_reason or time.monotonic() - last_t > 60:
                        self.event("scale_blocked", f"Scale-up blocked: {a.reason}", **ctx)
                        self.last_block = (a.reason, time.monotonic())
            except NotManaged as exc:
                self.event("controller_refused", str(exc), a.container_id[:12] if a.container_id else None)
            except (DockerError, OSError) as exc:
                self.event("controller_error", f"{a.kind} failed: {exc}",
                           a.container_id[:12] if a.container_id else None)

    def track_image(self, cid: str) -> None:
        """New workers run whatever the worker_image tag points at now: that is the current build."""
        try:
            image = self.docker.inspect(cid).get("Image")
        except DockerError:
            return
        if not image or image == self.image_id:
            return
        self.image_id = image
        if self.own_image and image != self.own_image and not self.warned_stale:
            self.warned_stale = True
            self.event("controller_outdated", "The worker image was rebuilt but this controller still runs the "
                       "previous build; workers follow the new build. Run ./scripts/start.sh to update the controller.")

    def release(self, container_id: str, why: str) -> None:
        """Recover a dead worker's tasks now rather than after its lease expires."""
        with SessionLocal() as db:
            out = job_svc.release_dead_worker(db, self.r, container_id, why)
        if out["requeued"] or out["dead"]:
            self.event("tasks_recovered", f"Recovered {len(out['requeued'])} task(s) from dead worker "
                       f"{container_id[:12]} without waiting for lease expiry"
                       + (f"; {len(out['dead'])} dead-lettered" if out["dead"] else ""),
                       container_id[:12], requeued=out["requeued"], dead=out["dead"])

    # ---- publish -----------------------------------------------------------------------
    def publish(self, policy, decision, demand, runnable, running, res, workers, stats) -> None:
        ts = utcnow()
        wviews = []
        for w in workers:
            hb = w.heartbeat or {}
            st = stats.get(w.container_id, {})
            health = ("draining" if w.draining else "healthy" if hb else
                      "starting" if (ts - w.created_at).total_seconds() < self.timing.start_grace else "unhealthy")
            if w.state != "running":
                health = "stopped"
            wviews.append({
                "container": w.container_id[:12], "name": w.name, "state": w.state, "health": health,
                "worker_id": hb.get("id"), "activity": hb.get("state"), "current_task": hb.get("current_task") or None,
                "current_kind": hb.get("current_kind") or None, "current_job": hb.get("current_job") or None,
                "tasks_completed": int(hb.get("tasks_completed", 0) or 0), "tasks_failed": int(hb.get("tasks_failed", 0) or 0),
                "created_at": w.created_at.isoformat(), "cpu_pct": st.get("cpu_pct"), "mem_bytes": st.get("mem_bytes"),
                "mem_limit": st.get("mem_limit")})
        holds = [a.reason for a in decision.actions if a.kind in ("hold", "block")]
        state = {
            "ts": ts.isoformat(), "controller": {"started_at": self.started_at.isoformat(),
                                                 "tick_seconds": self.s.controller_tick_seconds},
            "policy": {"autoscale": policy.autoscale, "min_workers": policy.min_workers, "max_workers": policy.max_workers},
            "desired": decision.desired, "active": decision.active, "demand": demand,
            "forecast": getattr(self, "last_forecast", None),
            "runnable_tasks": runnable, "running_tasks": running, "summary": decision.summary, "holding": holds,
            "workers": wviews,
            "containers": sorted(stats.values(), key=lambda c: c["name"]),
            "vm": {"mem_total": res.vm_mem_total, "mem_available": res.vm_mem_available, "cpu_pct": res.vm_cpu_pct},
            "host": {"available": False, "reason": HOST_UNAVAILABLE},
        }
        queue.publish_cluster_state(self.r, state, ttl=int(self.s.controller_tick_seconds * 4))

        with SessionLocal() as db:
            if res.vm_mem_total:
                db.add(MetricSample(scope="vm", name="docker-vm", cpu_pct=res.vm_cpu_pct,
                                    mem_bytes=res.vm_mem_total - (res.vm_mem_available or 0), mem_limit=res.vm_mem_total))
            for c in stats.values():
                db.add(MetricSample(scope="container", name=c["name"], cpu_pct=c["cpu_pct"],
                                    mem_bytes=c["mem_bytes"], mem_limit=c["mem_limit"], data={"service": c["service"]}))
            db.add(MetricSample(scope="cluster", name="workers", data={
                "desired": decision.desired, "active": decision.active, "demand": demand,
                "runnable": runnable, "running": running}))
            if time.monotonic() - self.last_prune > 60:
                db.execute(delete(MetricSample).where(
                    MetricSample.ts < ts - timedelta(hours=self.s.metrics_retention_hours)))
                self.last_prune = time.monotonic()
            db.commit()

    # ---- laboratory (Phase 5) -------------------------------------------------------------
    def laboratory(self, workers: list[WorkerView]) -> None:
        """Drive the Benchmark Lab and Chaos Lab. Failures here never stop scaling or recovery."""
        live = [w for w in workers if w.state == "running" and w.heartbeat and not w.draining]
        try:
            with SessionLocal() as db:
                benchmarks.advance(db, self.r, healthy=len(live),
                                   busy=sum(1 for w in live if w.heartbeat.get("state") == "busy"),
                                   environment=self.host_facts())
        except Exception as exc:  # noqa: BLE001
            log.exception("benchmark step failed")
            self.event("controller_error", f"benchmark step failed: {exc.__class__.__name__}: {exc}"[:500])
        try:
            self.chaos(workers)
        except Exception as exc:  # noqa: BLE001
            log.exception("chaos step failed")
            self.event("controller_error", f"chaos step failed: {exc.__class__.__name__}: {exc}"[:500])

    def host_facts(self) -> dict:
        if self._host_facts is None:
            try:
                info = self.docker.info()
                self._host_facts = {"docker_vm_cpus": info.get("NCPU"), "docker_vm_memory_bytes": info.get("MemTotal"),
                                    "docker_version": info.get("ServerVersion"), "arch": info.get("Architecture")}
            except DockerError:
                self._host_facts = {}
        return self._host_facts

    def chaos(self, workers: list[WorkerView]) -> None:
        with SessionLocal() as db:
            chaos_svc.expire_requests(db)
            views = [{"container_id": w.container_id, "state": w.state, "draining": w.draining,
                      "heartbeat": w.heartbeat} for w in workers]
            for exp in db.scalars(select(ChaosExperiment).where(ChaosExperiment.status == "requested")).all():
                target = chaos_svc.pick_target(exp, views)
                if target is None:
                    continue
                cid = target["container_id"]
                try:
                    if exp.kind == "worker_kill":
                        self.docker.kill(cid)
                    else:
                        self.docker.pause(cid)
                except (NotManaged, DockerError) as exc:
                    exp.status, exp.error, exp.finished_at = "failed", f"injection refused: {exc}", utcnow()
                    db.commit()
                    continue
                chaos_svc.record_injection(db, exp, target)
            for exp in db.scalars(select(ChaosExperiment).where(ChaosExperiment.status == "injected")).all():
                chaos_svc.observe(db, exp)

    # ---- loop -------------------------------------------------------------------------
    def tick(self) -> None:
        mono = time.monotonic()
        gap = mono - self.last_tick if self.last_tick is not None else 0.0
        self.last_tick = mono
        if gap > 3 * self.s.controller_tick_seconds:
            # The host probably slept (the Docker VM was frozen). Heartbeat keys expired while
            # nothing could run; give workers a fresh grace period instead of killing them.
            self.missing_since.clear()
            self.event("controller_resumed", f"Controller resumed after a {gap:.0f}s gap (host sleep or "
                       "VM pause?); heartbeat timers reset", gap_seconds=round(gap, 1))
        policy = self.load_policy()
        workers, containers = self.observe_workers()
        with SessionLocal() as db:
            for job_id, old, new in scheduling.escalate_at_risk(db):
                self.event("deadline_escalated", f"Job {str(job_id)[:8]}: deadline at risk, parallelism {old} → {new}")
            need, runnable, running = scheduling.demand(db)
            workflows.advance_all(db, self.r)  # safety net: settle runs whose steps ended
        res = self.observe_resources()
        with SessionLocal() as db:
            fc = prediction.forecast(db)
        self.last_forecast = fc
        decision = decide(utcnow(), policy, workers, need, res, self.mem, self.timing, forecast=fc["workers"])
        self.mem = decision.memory
        self.execute(decision.actions, decision, need)
        stats = self.container_stats(containers)
        self.publish(policy, decision, need, runnable, running, res, workers, stats)
        self.laboratory(workers)
        try:
            with SessionLocal() as db:
                idle = sum(1 for w in workers if w.state == "running" and w.heartbeat and w.heartbeat.get("state") == "idle")
                for a in anomalies.scan(db, res.vm_mem_available, idle):
                    self.event("anomaly", f"{a.severity}: {a.message}", data_kind=a.kind)
        except Exception as exc:  # noqa: BLE001
            log.exception("anomaly scan failed")
            self.event("controller_error", f"anomaly scan failed: {exc.__class__.__name__}: {exc}"[:500])

    def run(self) -> None:
        log.info("controller starting; docker via %s", self.s.docker_url)
        while not self.stop.is_set() and not self.docker.ping():
            log.warning("docker proxy not reachable yet; retrying")
            self.stop.wait(2)
        try:  # our own container runs the current build; workers on any other image are outdated
            import socket
            self.image_id = self.own_image = self.docker.inspect_self(socket.gethostname()).get("Image")
        except (DockerError, ValueError) as exc:
            log.warning("could not determine own image (%s); rolling updates disabled", exc)
        adopted = len([c for c in self.docker.list_workers() if c["State"] == "running"])
        self.event("controller_started", f"Controller started; adopted {adopted} running worker(s)", adopted=adopted)
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.tick()
            except Exception as exc:  # keep the control loop alive; record why
                log.exception("tick failed")
                try:
                    self.event("controller_error", f"tick failed: {exc.__class__.__name__}: {exc}"[:500])
                except Exception:
                    pass
            self.stop.wait(max(0.5, self.s.controller_tick_seconds - (time.monotonic() - started)))
        log.info("controller stopped (workers keep running and are adopted on restart)")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per Docker call is noise
    c = Controller()
    signal.signal(signal.SIGTERM, lambda *_: c.stop.set())
    signal.signal(signal.SIGINT, lambda *_: c.stop.set())
    c.run()


if __name__ == "__main__":
    main()
