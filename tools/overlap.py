"""Which kernel memory counters nest inside each other? Measured, not documented.

The board must tile MemTotal, so a counter that is already inside another one cannot get
its own region. This probe perturbs one thing at a time and watches which counters move
by the same amount.

Usage: python tools/overlap.py
"""

from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, "src")

from ramform.platforms.linux import _read, parse_meminfo, parse_vmstat  # noqa: E402

MIB = 2**20
WATCH_MEM = ("KernelStack", "PageTables", "Percpu", "SUnreclaim", "SReclaimable", "Slab",
             "AnonPages", "MemTotal", "MemAvailable")
WATCH_VM = ("nr_kernel_stack", "nr_page_table_pages", "nr_sec_page_table_pages",
            "nr_slab_unreclaimable", "nr_slab_reclaimable", "nr_anon_pages",
            "nr_percpu_embedded", "nr_percpu_chunk", "nr_percpu_known")


def snap() -> dict[str, float]:
    mi = parse_meminfo(_read("/proc/meminfo"))
    vs = parse_vmstat(_read("/proc/vmstat"), os.sysconf("SC_PAGE_SIZE"))
    out: dict[str, float] = {}
    for k in WATCH_MEM:
        if k in mi:
            out["meminfo:" + k] = mi[k] / MIB
    for k in WATCH_VM:
        if k in vs:
            out["vmstat:" + k] = vs[k] / MIB
    return out


def show(label: str, before: dict[str, float]) -> None:
    print(f"\n{label}")
    for key, val in before.items():
        now = snap().get(key, val)
        delta = now - val
        if abs(delta) > 0.05:
            print(f"    {key:34} {val:9.1f} -> {now:9.1f}  d {delta:+8.1f} MiB")
        else:
            print(f"    {key:34} {val:9.1f}    (unchanged)")


def hold_threads(n: int, hold_s: float, before: dict[str, float]) -> None:
    """Each thread costs the kernel a fixed stack allocation."""
    gate = threading.Event()

    def worker() -> None:
        gate.wait(hold_s)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    time.sleep(1.0)  # let all of them fault their stack in
    show(f"+{n} threads alive", before)
    gate.set()
    for t in threads:
        t.join(timeout=1.0)


def touch_mapping(gib: int) -> None:
    """Page tables grow with the number of mapped pages, not the bytes touched."""
    before = snap()
    length = gib * 1024**3
    try:
        buf = bytearray(length)
    except MemoryError:
        print(f"\ncannot allocate {gib} GiB, skipping the page-table probe")
        return
    buf[::4096] = b"\x01" * len(buf[::4096])
    time.sleep(0.5)
    show(f"+{gib} GiB of freshly touched anonymous memory", before)
    del buf


if __name__ == "__main__":
    hold_threads(400, 0.2, snap())
    touch_mapping(2)
    print("\nread the deltas: a counter that moves by the same amount as the thing being")
    print("added is the container, not an independent region.")
    print(f"\npage size here: {os.sysconf('SC_PAGE_SIZE')} bytes")
