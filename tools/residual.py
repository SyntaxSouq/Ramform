"""Why the board's regions do not quite add up to MemTotal, measured.

Three questions, answered by experiment rather than by /proc's documentation:

1. Which counters may be relied on to hold the same bytes? Every quantity that both meminfo
   and vmstat report is compared side by side. A pair that agrees exactly is a containment
   rule the adapter may tile with; a pair that differs by 4x is a unit trap, not a finding
   (``nr_kernel_stack`` is kB, so reading it as a page count invents memory).
2. Which candidate bucket could close the leftover? Each is scored against a quiet capture
   and a live one. The ``struct page`` array was the favourite and is rejected here.
3. Is the leftover missing memory or a lag? ``--trace`` frees a known amount and watches the
   gap decay. A missing bucket is constant; a lag follows the churn. That is what settles it.

Usage: python tools/residual.py [--trace]
"""

from __future__ import annotations

import subprocess
import sys
import time

sys.path.insert(0, "src")

from ramform.platforms.linux import parse_meminfo, parse_vmstat  # noqa: E402

MIB = 1024**2
QUIET = "tests/fixtures/linux"

# meminfo line -> the vmstat page counter that should hold the same bytes.
PAIRS = (
    ("MemFree", "nr_free_pages"),
    ("AnonPages", "nr_anon_pages"),
    ("Shmem", "nr_shmem"),
    ("SwapCached", "nr_swapcached"),
    ("SReclaimable", "nr_slab_reclaimable"),
    ("SUnreclaim", "nr_slab_unreclaimable"),
    ("KernelStack", "nr_kernel_stack"),
    ("PageTables", "nr_page_table_pages"),
)

# (label, bytes it would add to the kernel bucket, why anyone would believe it)
CANDIDATES = (
    ("nothing (as coded)", lambda _mi, _vs: 0, "the page counters alone tile MemTotal"),
    ("+ struct page array", lambda _mi, vs: vs.get("nr_memmap_boot_pages", 0),
     "maybe MemTotal is charged for the memmap"),
    ("+ vmalloc beyond stacks",
     lambda mi, _vs: max(mi.get("VmallocUsed", 0) - mi.get("KernelStack", 0), 0),
     "vmalloc pages appear in no page-state counter"),
    ("+ all vmalloc", lambda mi, _vs: mi.get("VmallocUsed", 0), "the same, ignoring the overlap"),
    ("+ kernel stacks from vmstat",
     lambda mi, vs: vs.get("nr_kernel_stack", 0) - mi.get("KernelStack", 0),
     "the bigger number must be the truer one"),
)


def read_pair(root: str, suffix: str = "") -> tuple[dict[str, int], dict[str, int]]:
    return (parse_meminfo(open(f"{root}/meminfo{suffix}").read()),
            parse_vmstat(open(f"{root}/vmstat{suffix}").read()))


def residual_of(mi: dict[str, int], vs: dict[str, int]) -> int:
    """MemTotal minus the bytes build_buckets() tiles, before any candidate is added."""
    free = vs.get("nr_free_pages", 0)
    anon = vs.get("nr_anon_pages", 0)
    file_all = vs.get("nr_file_pages", 0)
    shmem = vs.get("nr_shmem", 0)
    buffers = mi.get("Buffers", 0)
    swapcached = vs.get("nr_swapcached", 0)
    cache = max(file_all - shmem - buffers - swapcached, 0)
    kernel = (vs.get("nr_slab_unreclaimable", 0) + mi.get("KernelStack", 0)
              + mi.get("PageTables", 0) + mi.get("Percpu", 0))
    accounted = (anon + shmem + cache + swapcached + buffers
                 + vs.get("nr_slab_reclaimable", 0) + kernel + free)
    return mi["MemTotal"] - accounted


def compare(tag: str, mi: dict[str, int], vs: dict[str, int]) -> None:
    print(f"=== {tag}: MemTotal {mi['MemTotal'] / MIB:.0f} MiB ===")
    for name, key in PAIRS:
        a, b = mi.get(name), vs.get(key)
        if a is None or b is None:
            print(f"  {name:14s} ~ {key:22s} one side absent")
            continue
        flag = "exact" if abs(b - a) < 2 * MIB else f"{(b / a if a else 0):.2f}x  <- units differ"
        print(f"  {name:14s} ~ {key:22s} {a / MIB:8.1f} | {b / MIB:8.1f}  {flag}")
    ident = mi.get("Cached", 0) + mi.get("Buffers", 0) + mi.get("SwapCached", 0)
    files = vs.get("nr_file_pages", 0)
    print(f"  {'nr_file_pages':14s} ~ Cached+Buffers+SwapCached"
          f"      {files / MIB:8.1f} | {ident / MIB:8.1f}  "
          f"{'exact' if abs(ident - files) < 2 * MIB else 'differs'}")
    print()
    for label, extra, why in CANDIDATES:
        gap = residual_of(mi, vs) - extra(mi, vs)
        print(f"  {label:26s} residual {gap / MIB:+8.1f} MiB {gap / mi['MemTotal']:+8.3%}"
              f"   ({why})")
    print()


def trace() -> None:
    """Watch the gap follow a churn event instead of staying flat."""
    print("=== churn trace ===")

    def sample(tag: str) -> None:
        mi, vs = read_pair("/proc")
        print(f"  {tag:22s} gap {residual_of(mi, vs) / MIB:+8.1f} MiB"
              f"   anon {vs['nr_anon_pages'] / MIB:8.1f}"
              f"   free {vs['nr_free_pages'] / MIB:7.1f}", flush=True)

    sample("quiet")
    hog = subprocess.Popen(
        [sys.executable, "-c",
         "b = bytearray(1024**3)\n"
         "for i in range(0, len(b), 4096): b[i] = 1\n"
         "import time; time.sleep(8)"],
    )
    time.sleep(5)
    sample("1 GiB anon held")
    hog.wait()
    for i in range(6):
        time.sleep(3)
        sample(f"{3 * (i + 1)} s after it exited")


def main() -> int:
    qmi, qvs = read_pair(QUIET, ".txt")
    compare(f"QUIET CAPTURE ({QUIET})", qmi, qvs)
    lmi, lvs = read_pair("/proc")
    compare("LIVE", lmi, lvs)
    if "--trace" in sys.argv:
        trace()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
