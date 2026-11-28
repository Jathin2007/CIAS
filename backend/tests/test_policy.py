"""Controller decision rules (pure function, no Docker)."""

from datetime import UTC, datetime, timedelta

from rendergrid.orchestration.policy import Memory, Policy, Resources, Timing, WorkerView, decide

T0 = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
GiB = 1024 ** 3
PLENTY = Resources(vm_mem_total=8 * GiB, vm_mem_available=6 * GiB, vm_cpu_pct=20.0)


def w(n, busy=False, age=120, hb=True, state="running", draining=False, drain_age=None, **kw):
    return WorkerView(
        container_id=f"{n:012x}" * 2, name=f"mw-{n}", state=state, created_at=T0 - timedelta(seconds=age),
        heartbeat=({"id": f"w{n}", "current_task": "t" if busy else ""} if hb else None),
        draining=draining, drain_requested_at=(T0 - timedelta(seconds=drain_age)) if drain_age else None, **kw)


def kinds(d):
    return [a.kind for a in d.actions]


def test_scales_up_one_worker_per_tick_to_demand():
    d = decide(T0, Policy(), [w(1, busy=True)], demand=3, res=PLENTY, mem=Memory())
    assert d.desired == 3 and kinds(d) == ["create"]
    # next tick within the cooldown: hold
    d2 = decide(T0 + timedelta(seconds=2), Policy(), [w(1, busy=True), w(2, age=1, hb=False)],
                demand=3, res=PLENTY, mem=d.memory)
    assert kinds(d2) == ["hold"]


def test_hard_cap_of_three_workers():
    d = decide(T0, Policy(max_workers=3), [w(1), w(2), w(3)], demand=10, res=PLENTY, mem=Memory())
    assert d.desired == 3 and "create" not in kinds(d)


def test_memory_guard_blocks_scale_up_above_minimum():
    tight = Resources(vm_mem_total=8 * GiB, vm_mem_available=2 * GiB, vm_cpu_pct=10)
    d = decide(T0, Policy(), [w(1, busy=True)], demand=2, res=tight, mem=Memory())
    assert kinds(d) == ["block"] and "VM memory" in d.actions[0].reason


def test_cpu_guard_blocks_scale_up():
    hot = Resources(vm_mem_total=8 * GiB, vm_mem_available=6 * GiB, vm_cpu_pct=95)
    d = decide(T0, Policy(), [w(1, busy=True)], demand=2, res=hot, mem=Memory())
    assert kinds(d) == ["block"] and "CPU" in d.actions[0].reason


def test_replacing_below_minimum_is_never_blocked():
    tight = Resources(vm_mem_total=8 * GiB, vm_mem_available=1 * GiB, vm_cpu_pct=99)
    d = decide(T0, Policy(min_workers=1), [], demand=0, res=tight,
               mem=Memory(last_scale_at=T0 - timedelta(seconds=1)))
    assert kinds(d) == ["create"] and "below minimum" in d.actions[0].reason


def test_scale_down_waits_for_hysteresis_then_drains_newest_idle_worker():
    workers = [w(1, age=300), w(2, age=100), w(3, busy=True, age=50)]
    d = decide(T0, Policy(), workers, demand=1, res=PLENTY, mem=Memory())
    assert kinds(d) == ["hold"]  # surplus just started
    later = T0 + timedelta(seconds=31)
    d2 = decide(later, Policy(), workers, demand=1, res=PLENTY, mem=d.memory)
    assert kinds(d2) == ["drain"]
    assert d2.actions[0].worker_id == "w2"  # newest *idle* worker, never the busy w3


def test_scale_down_never_drains_busy_workers():
    workers = [w(1, busy=True), w(2, busy=True)]
    mem = Memory(surplus_since=T0 - timedelta(seconds=60))
    d = decide(T0, Policy(), workers, demand=1, res=PLENTY, mem=mem)
    assert kinds(d) == ["hold"] and "busy" in d.actions[0].reason


def test_scale_down_respects_cooldown_after_scaling():
    mem = Memory(surplus_since=T0 - timedelta(seconds=60), last_scale_at=T0 - timedelta(seconds=10))
    d = decide(T0, Policy(), [w(1), w(2)], demand=1, res=PLENTY, mem=mem)
    assert kinds(d) == ["hold"] and "cooldown" in d.actions[0].reason


def test_autoscale_off_pins_pool_to_minimum():
    d = decide(T0, Policy(autoscale=False, min_workers=2, max_workers=3), [w(1)], demand=0, res=PLENTY, mem=Memory())
    assert d.desired == 2 and kinds(d) == ["create"]


def test_exited_worker_is_removed_and_replaced_in_the_same_tick():
    d = decide(T0, Policy(min_workers=1), [w(1, state="exited", exit_code=137, oom_killed=True)],
               demand=0, res=PLENTY, mem=Memory())
    assert kinds(d) == ["remove", "create"]
    assert d.actions[0].event == "worker_failed" and "OOM" in d.actions[0].reason


def test_drained_worker_exit_is_not_a_failure():
    d = decide(T0, Policy(), [w(1), w(2, state="exited", draining=True, exit_code=0)],
               demand=1, res=PLENTY, mem=Memory())
    assert d.actions[0].event == "worker_removed"


def test_worker_without_heartbeat_is_killed_after_grace_only():
    young = decide(T0, Policy(), [w(1, hb=False, age=10)], demand=1, res=PLENTY, mem=Memory())
    assert "kill" not in kinds(young)
    blip = decide(T0, Policy(), [w(1, hb=False, age=60, missing_for=5)], demand=1, res=PLENTY, mem=Memory())
    assert "kill" not in kinds(blip)  # e.g. just after the Mac wakes: one missed observation is not enough
    old = decide(T0, Policy(), [w(1, hb=False, age=60, missing_for=25)], demand=1, res=PLENTY, mem=Memory())
    assert kinds(old)[0] == "kill" and old.actions[0].event == "worker_unhealthy"
    assert "create" in kinds(old)  # replaced immediately (below minimum)


def test_stuck_drain_is_stopped_after_timeout():
    d = decide(T0, Policy(), [w(1), w(2, draining=True, drain_age=200)], demand=1, res=PLENTY,
               mem=Memory(), t=Timing(drain_timeout=120))
    assert "stop" in kinds(d)


def test_rolling_update_drains_one_idle_outdated_worker_at_a_time():
    workers = [w(1, age=300, outdated=True), w(2, age=200, outdated=True, busy=True), w(3, age=100)]
    d = decide(T0, Policy(), workers, demand=3, res=PLENTY, mem=Memory())
    drains = [a for a in d.actions if a.kind == "drain"]
    assert len(drains) == 1 and drains[0].worker_id == "w1" and drains[0].event == "worker_outdated"
    # the busy outdated worker is left alone; while a drain is in progress, no second one starts
    d2 = decide(T0, Policy(), [w(1, draining=True, drain_age=5, outdated=True), *workers[1:]], demand=3,
                res=PLENTY, mem=Memory())
    assert not [a for a in d2.actions if a.kind == "drain"]
