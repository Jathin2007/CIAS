"""Resource measurements for the controller.

Scope matters and is reported explicitly:
* VM:        /proc/meminfo and /proc/stat read inside the controller container describe
             the whole Docker Desktop Linux VM (the kernel is shared), not macOS.
* Container: Docker stats API per RenderGrid container (cgroup CPU and memory).
* macOS host: not observable from a container; reported as unavailable.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class CpuTimes:
    busy: int
    total: int


def read_vm_memory(path: Path = Path("/proc/meminfo")) -> tuple[int, int] | None:
    """(total_bytes, available_bytes) of the Docker VM."""
    try:
        fields = {}
        for line in path.read_text().splitlines():
            key, _, rest = line.partition(":")
            fields[key] = int(rest.split()[0]) * 1024
        return fields["MemTotal"], fields["MemAvailable"]
    except (OSError, KeyError, ValueError, IndexError):
        return None


def read_vm_cpu(path: Path = Path("/proc/stat")) -> CpuTimes | None:
    try:
        parts = path.read_text().splitlines()[0].split()
        if parts[0] != "cpu":
            return None
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
        total = sum(vals[:8])  # exclude guest columns (already counted in user/nice)
        return CpuTimes(busy=total - idle, total=total)
    except (OSError, ValueError, IndexError):
        return None


def cpu_percent(prev: CpuTimes | None, cur: CpuTimes | None) -> float | None:
    """VM-wide CPU utilisation (0–100) between two /proc/stat readings."""
    if not prev or not cur or cur.total <= prev.total:
        return None
    return round(100.0 * (cur.busy - prev.busy) / (cur.total - prev.total), 1)


def container_cpu_percent(prev: dict | None, cur: dict) -> float | None:
    """Container CPU from two Docker one-shot stats samples, in % of one CPU × online CPUs
    (the same convention as `docker stats`: 200% = two full cores)."""
    if not prev:
        return None
    try:
        c1, c0 = cur["cpu_stats"], prev["cpu_stats"]
        d_cpu = c1["cpu_usage"]["total_usage"] - c0["cpu_usage"]["total_usage"]
        d_sys = c1["system_cpu_usage"] - c0["system_cpu_usage"]
        ncpu = c1.get("online_cpus") or len(c1["cpu_usage"].get("percpu_usage") or []) or 1
    except (KeyError, TypeError):
        return None
    if d_sys <= 0 or d_cpu < 0:
        return None
    return round(100.0 * d_cpu / d_sys * ncpu, 1)


def container_memory(stats: dict) -> tuple[int | None, int | None]:
    """(usage excluding page cache, limit) — matches `docker stats`."""
    m = stats.get("memory_stats") or {}
    usage = m.get("usage")
    if usage is None:
        return None, m.get("limit")
    s = m.get("stats") or {}
    cache = s.get("inactive_file", s.get("total_inactive_file", 0))
    return max(0, usage - cache), m.get("limit")
