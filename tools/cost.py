"""Measure the collector's own cost. SPEC.md §2.4 makes this a product requirement:
a memory tool must not be the thing eating memory."""

from __future__ import annotations

import resource
import sys
import time

sys.path.insert(0, "src")

from ramform.platforms.linux import LinuxMemorySource  # noqa: E402


def self_rss_kib() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def main(ticks: int = 10, budget_ms: float = 5.0, interval: float = 0.0, prime: bool = True) -> int:
    src = LinuxMemorySource(budget_ms=budget_ms)
    durations: list[float] = []
    costs = []
    for i in range(ticks):
        t0 = time.perf_counter()
        snap = src.capture()
        durations.append((time.perf_counter() - t0) * 1000)
        costs.append(src.cost)
        if i == 0:
            print(f"first tick produced {len(snap.apps)} app rows")
        time.sleep(interval)
    cpu = sum(durations) / 1000
    med = sorted(durations)[len(durations) // 2]
    scans = [c for c in costs if c.scan_ms > 1]
    sweeps = [c.sweep_ms for c in costs]
    print("per-tick ms: " + " ".join(f"{d:.0f}" for d in durations))
    print(f"PID scans: {len(scans)} in {ticks} ticks, "
          f"{sum(c.scan_ms for c in scans) / max(len(scans), 1):.1f} ms each")
    print(f"smaps sweep ms/tick: max {max(sweeps):.1f} median "
          f"{sorted(sweeps)[len(sweeps) // 2]:.1f}, {sum(c.swept for c in costs)} processes read, "
          f"{costs[-1].queued} left in the queue")
    measured = sum(1 for row in src._rows.values() if row.measured)
    print(f"attribution coverage: {measured} of {len(src._rows)} rows have a summed PSS measurement")
    if prime:
        src2 = LinuxMemorySource(budget_ms=budget_ms)
        t0 = time.perf_counter()
        src2.prime()
        prime_ms = (time.perf_counter() - t0) * 1000
        done = sum(1 for r in src2._rows.values() if r.measured)
        print(f"one-shot prime: {prime_ms:.0f} ms, {done} of {len(src2._rows)} rows measured")
    print(f"grouping ms/tick: {sum(c.group_ms for c in costs) / ticks:.2f}")
    print(f"capture ms: min {min(durations):.1f} median {med:.1f} max {max(durations):.1f}")
    print(f"peak RSS of collector process: {self_rss_kib() / 1024:.1f} MiB")
    wall = ticks * interval if interval else cpu
    print(f"approx CPU share at {1 / max(interval, 0.001):.0f} Hz: {cpu / wall * 100:.2f}% "
          f"({cpu / ticks * 1000:.1f} ms of work per tick)")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    raise SystemExit(main(*(int(a) if a.isdigit() else float(a) for a in args)))
