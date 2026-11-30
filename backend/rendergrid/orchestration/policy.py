"""Scaling and health decisions — a pure function of observed state.

Every controller tick builds a `ClusterView` from Docker, Redis heartbeats and
Postgres, then calls `decide()`. Keeping the decision free of I/O makes every
rule (hysteresis, cooldowns, resource guards, never draining a busy worker)
unit-testable.

Rules
-----
* desired = clamp(demand, min, max), with max ≤ HARD_MAX_WORKERS (3).
  demand  = Σ over active jobs of min(job.max_parallel, running + runnable tasks).
  With autoscale off, desired = min (a pinned pool size).
* Scale up: one worker per tick, at most every `scale_up_cooldown`, and only if
  the VM keeps `vm_memory_reserve` free after adding a worker and CPU is not
  saturated. Replacing workers below `min` is never blocked (self-healing first).
* Scale down (hysteresis): only after the surplus has lasted `scale_down_delay`
  and no scaling happened within `scale_down_cooldown`; then drain ONE idle
  worker (newest first). Busy workers are never chosen.
* Health: a container that exited is removed (failure unless it was draining);
  a running worker past its start grace whose heartbeat the controller has seen
  missing for `heartbeat_grace` seconds is killed and replaced (a single missed
  observation, e.g. right after the Mac wakes from sleep, is not enough); a draining worker that has not exited after `drain_timeout` while
  idle is stopped.
"""

from dataclasses import dataclass, field, replace
from datetime import datetime

from rendergrid.models import HARD_MAX_WORKERS


@dataclass(frozen=True)
class WorkerView:
    container_id: str
    name: str
    state: str                      # docker state: running, exited, dead, created, ...
    created_at: datetime
    heartbeat: dict | None = None   # Redis worker hash, if alive
    draining: bool = False
    drain_requested_at: datetime | None = None
    exit_code: int | None = None
    oom_killed: bool = False
    missing_for: float = 0.0        # seconds the controller has observed no heartbeat (across ticks)
    outdated: bool = False          # running an older image than the controller (code was rebuilt)

    @property
    def busy(self) -> bool:
        return bool(self.heartbeat and self.heartbeat.get("current_task"))


@dataclass(frozen=True)
class Policy:
    autoscale: bool = True
    min_workers: int = 1
    max_workers: int = HARD_MAX_WORKERS


@dataclass(frozen=True)
class Resources:
    vm_mem_total: int | None = None
    vm_mem_available: int | None = None
    vm_cpu_pct: float | None = None


@dataclass(frozen=True)
class Timing:
    scale_up_cooldown: float = 5.0
    scale_down_delay: float = 30.0
    scale_down_cooldown: float = 30.0
    start_grace: float = 45.0
    heartbeat_grace: float = 20.0   # a heartbeat must be missing this long before a kill
    drain_timeout: float = 120.0
    worker_memory: int = 1024 ** 3
    vm_memory_reserve: int = 1536 * 1024 ** 2
    cpu_saturation_pct: float = 90.0


@dataclass(frozen=True)
class Memory:
    """Controller state carried between ticks."""
    last_scale_at: datetime | None = None
    surplus_since: datetime | None = None


@dataclass(frozen=True)
class Action:
    kind: str          # create | drain | stop | kill | remove | block | hold
    reason: str
    container_id: str | None = None
    worker_id: str | None = None
    event: str = ""    # cluster event kind to record ("" = do not record)


@dataclass
class Decision:
    desired: int
    active: int
    actions: list[Action] = field(default_factory=list)
    memory: Memory = field(default_factory=Memory)
    summary: str = ""


def _age(now: datetime, t: datetime | None) -> float:
    return (now - t).total_seconds() if t else float("inf")


def decide(now: datetime, policy: Policy, workers: list[WorkerView], demand: int,
           res: Resources, mem: Memory, t: Timing = Timing(), forecast: int = 0) -> Decision:
    """``forecast``: workers predicted to be needed shortly (Little's law on the recent arrival rate
    and measured task durations). It can raise the target ahead of demand and holds capacity that
    is about to be needed, but never exceeds the policy maximum."""
    actions: list[Action] = []

    # 1. Containers that are no longer running: record and remove.
    for w in workers:
        if w.state in ("exited", "dead") or (w.state == "created" and _age(now, w.created_at) > 30):
            if w.draining:
                actions.append(Action("remove", "drained worker exited", w.container_id, event="worker_removed"))
            else:
                why = "OOM-killed" if w.oom_killed else f"exited with code {w.exit_code}"
                actions.append(Action("remove", f"{w.name} {why} unexpectedly", w.container_id, event="worker_failed"))

    running = [w for w in workers if w.state == "running"]

    # 2. Health of running workers.
    healthy: list[WorkerView] = []
    for w in running:
        if w.heartbeat is None and _age(now, w.created_at) > t.start_grace and w.missing_for >= t.heartbeat_grace:
            actions.append(Action("kill", f"{w.name} has no heartbeat (started {int(_age(now, w.created_at))}s ago)",
                                  w.container_id, event="worker_unhealthy"))
            continue
        if w.draining:
            if _age(now, w.drain_requested_at) > t.drain_timeout and not w.busy:
                actions.append(Action("stop", f"{w.name} did not exit after drain request", w.container_id,
                                      event="worker_stopped"))
            continue
        healthy.append(w)

    # 2b. Rolling update: after a rebuild, replace workers still running the old image.
    #     Drain one idle outdated worker per tick; a busy one finishes its task first.
    #     It still counts as active until it exits, so capacity never drops below desired.
    outdated_idle = [w for w in healthy if w.outdated and not w.busy and w.heartbeat is not None]
    if outdated_idle and not any(w.draining for w in running):
        v = min(outdated_idle, key=lambda w: w.created_at)
        actions.append(Action("drain", "running an older image; replacing it with the current build",
                              v.container_id, v.heartbeat.get("id"), event="worker_outdated"))
        healthy = [w for w in healthy if w is not v]

    # 3. Desired size.
    hi = max(1, min(policy.max_workers, HARD_MAX_WORKERS))
    lo = max(0, min(policy.min_workers, hi))
    desired = max(lo, min(max(demand, forecast), hi)) if policy.autoscale else lo
    active = len(healthy)
    new_mem = mem

    # 4. Scale up (one per tick).
    if active < desired:
        new_mem = replace(new_mem, surplus_since=None)
        below_min = active < lo
        if _age(now, mem.last_scale_at) < t.scale_up_cooldown and not below_min:
            actions.append(Action("hold", "scale-up cooldown"))
        else:
            blocked = None if below_min else _resource_block(res, t)
            if blocked:
                actions.append(Action("block", blocked, event="scale_blocked"))
            else:
                why = (f"replacing capacity below minimum ({active}/{lo})" if below_min
                       else f"demand {demand} > {active} active worker(s)" if demand > active
                       else f"predicted demand {forecast} > {active} active worker(s) (pre-warming)")
                actions.append(Action("create", why, event="scale_up"))
                new_mem = replace(new_mem, last_scale_at=now)

    # 5. Scale down (hysteresis + cooldown, idle workers only).
    elif active > desired:
        since = mem.surplus_since or now
        new_mem = replace(new_mem, surplus_since=since)
        if _age(now, since) < t.scale_down_delay:
            actions.append(Action("hold", f"surplus for {int(_age(now, since))}s (< {int(t.scale_down_delay)}s)"))
        elif _age(now, mem.last_scale_at) < t.scale_down_cooldown:
            actions.append(Action("hold", "scale-down cooldown"))
        else:
            idle = [w for w in healthy if not w.busy and w.heartbeat is not None]
            if not idle:
                actions.append(Action("hold", "surplus, but every worker is busy"))
            else:
                victim = max(idle, key=lambda w: w.created_at)  # newest first
                actions.append(Action("drain", f"idle for {int(_age(now, since))}s; demand {demand} < {active}",
                                      victim.container_id, victim.heartbeat.get("id"), event="scale_down"))
                new_mem = Memory(last_scale_at=now, surplus_since=None)
    else:
        new_mem = replace(new_mem, surplus_since=None)

    summary = (f"desired {desired} (demand {demand}{f', forecast {forecast}' if forecast else ''}, "
               f"policy {lo}–{hi}{'' if policy.autoscale else ', pinned'}), active {active}")
    return Decision(desired=desired, active=active, actions=actions, memory=new_mem, summary=summary)


def _resource_block(res: Resources, t: Timing) -> str | None:
    if res.vm_mem_available is not None and res.vm_mem_available - t.worker_memory < t.vm_memory_reserve:
        return (f"VM memory: {res.vm_mem_available / 1024**3:.1f} GiB available; a new worker needs "
                f"{t.worker_memory / 1024**3:.1f} GiB plus a {t.vm_memory_reserve / 1024**3:.1f} GiB reserve")
    if res.vm_cpu_pct is not None and res.vm_cpu_pct >= t.cpu_saturation_pct:
        return f"VM CPU saturated at {res.vm_cpu_pct:.0f}% (another worker would only add contention)"
    return None
