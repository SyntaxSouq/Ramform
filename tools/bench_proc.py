"""Benchmark the three ways to rank processes by size on Linux.

Chose the collector's per-tick path from measurements, not from intuition: an earlier
"optimization" removed stat()+readlink() and changed nothing, because the real cost was
reading /proc/<pid>/status for every PID.
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, "src")

from ramform.platforms.linux import parse_status  # noqa: E402


def pids() -> list[int]:
    return [int(n) for n in os.listdir("/proc") if n.isdigit()]


def timeit(label: str, fn) -> tuple[float, int]:
    # One warm pass, then three measured passes.
    fn()
    best = float("inf")
    count = 0
    for _ in range(3):
        t0 = time.perf_counter()
        count = fn()
        best = min(best, time.perf_counter() - t0)
    print(f"  {label:34} {best * 1000:7.1f} ms   ({count} pids)")
    return best, count


def via_status_text() -> int:
    n = 0
    for pid in pids():
        try:
            with open(f"/proc/{pid}/status", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        st = parse_status(text)
        if st.get("RssAnon"):
            n += 1
    return n


def via_status_bytes() -> int:
    n = 0
    for pid in pids():
        try:
            fd = os.open(f"/proc/{pid}/status", os.O_RDONLY)
        except OSError:
            continue
        try:
            with open(fd, "rb", closefd=True) as fh:
                raw = fh.read()
        except OSError:
            continue
        # Only the leading lines matter for ranking; truncate the parse.
        if b"RssAnon:\t0 kB" in raw:
            continue
        n += 1
    return n


def stat_tail(pid: int) -> list[bytes]:
    """Fields after the parenthesised comm. `rss` is field 24 overall, index 21 here."""
    try:
        fd = os.open(f"/proc/{pid}/stat", os.O_RDONLY)
    except OSError:
        return []
    try:
        with open(fd, "rb", closefd=True) as fh:
            raw = fh.read()
    except OSError:
        return []
    return raw.rpartition(b") ")[2].split()


def rss_of(pid: int) -> int:
    tail = stat_tail(pid)
    return int(tail[21]) * os.sysconf("SC_PAGE_SIZE") if len(tail) > 21 else 0


def via_stat_bytes() -> int:
    """Single line, field 24 (rss) in pages. comm may contain spaces and brackets."""
    n = 0
    for pid in pids():
        if rss_of(pid) > 0:
            n += 1
    return n


def ranked(n: int = 40) -> list[int]:
    sized = [(rss_of(pid), pid) for pid in pids()]
    sized = [item for item in sized if item[0] > 0]
    sized.sort(reverse=True)
    return [pid for _, pid in sized[:n]]


def via_smaps_rollup(targets: list[int]) -> int:
    n = 0
    for pid in targets:
        try:
            fd = os.open(f"/proc/{pid}/smaps_rollup", os.O_RDONLY)
        except OSError:
            continue
        try:
            with open(fd, "rb", closefd=True) as fh:
                raw = fh.read()
        except OSError:
            continue
        if b"Pss:" in raw:
            n += 1
    return n


def via_status_bytes_top(targets: list[int]) -> int:
    n = 0
    for pid in targets:
        try:
            fd = os.open(f"/proc/{pid}/status", os.O_RDONLY)
        except OSError:
            continue
        with open(fd, "rb", closefd=True) as fh:
            if b"RssAnon:" in fh.read():
                n += 1
    return n


def rollup_spread(top: int = 20) -> None:
    """Distribution of one smaps_rollup read across the largest processes.

    This is the number the whole collection strategy is built around: if a single read of a
    big process already costs more than a frame, no per-tick budget can fix it and the limit
    has to go on the number of reads instead.
    """
    times = []
    for pid in ranked(top):
        t0 = time.perf_counter()
        if via_smaps_rollup([pid]):
            times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    if not times:
        print("no readable smaps_rollup, is this a Linux box with yama restrictions?")
        return
    print(f"\nsmaps_rollup over the {len(times)} largest processes (by real RSS):")
    print(f"  min {times[0]:6.2f} ms   p50 {times[len(times) // 2]:6.2f} ms   "
          f"max {times[-1]:6.2f} ms")
    print(f"  all of them back to back: {sum(times):6.1f} ms")
    print("  a read is atomic in the kernel: it cannot be interrupted mid-way, so the")
    print("  slowest single value above is the floor for a frame that names that process.")


def main(top: int = 40) -> int:
    rollup_spread(min(top, 20))
    targets = ranked(top)
    print(f"{len(pids())} processes; detail pass measured on the {len(targets)} largest")
    t_status_text, _ = timeit("status via text open() [current]", via_status_text)
    t_status_bytes, _ = timeit("status via bytes open()", via_status_bytes)
    t_stat, _ = timeit("stat via bytes (one line)", via_stat_bytes)
    t_rollup, _ = timeit(f"smaps_rollup for {len(targets)} pids", lambda: via_smaps_rollup(targets))
    t_detail, _ = timeit(f"status for {len(targets)} pids", lambda: via_status_bytes_top(targets))
    print(f"\ncurrent per tick      {t_status_text * 1000:6.1f} ms of ranking alone")
    print(f"cheapest full scan    {t_stat * 1000:6.1f} ms")
    print(f"detail pass ({len(targets)})   {(t_rollup + t_detail) * 1000:6.1f} ms")
    globals_ms = 0.6
    for proc_interval in (2.0, 4.0, 8.0):
        for sweep_interval in (2.0, 5.0):
            per_tick = globals_ms / 1000 + t_stat / proc_interval + (t_rollup + t_detail) / sweep_interval
            at_2hz = per_tick * 2 * 100  # % CPU
            print(f"  proc every {proc_interval:4.1f}s sweep every {sweep_interval:3.1f}s "
                  f"-> {per_tick * 1000:5.1f} ms/tick = {at_2hz:5.2f}% CPU at 2 Hz")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
