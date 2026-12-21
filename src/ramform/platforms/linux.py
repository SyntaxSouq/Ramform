"""Linux adapter.

Parsers here are pure functions over the text of /proc files. The containment rules
they encode were measured on kernel 6.17.0-20-generic (SPEC.md §6), because the commonly
repeated description of these fields is wrong:

* ``Cached`` **includes** tmpfs (``Shmem``) -- writing 300 MB to /dev/shm raised both by
  the same amount.
* ``Cached`` **excludes** ``Buffers``, and the identity
  ``Cached == nr_file_pages - SwapCached - Buffers`` held to the kB.
* Tiling from /proc/vmstat page counters leaves 0.19% on a quiet machine; the naive
  /proc/meminfo sum leaves 1.55% and double-counts Shmem.
* The residual is **not** the ``struct page`` array. ``nr_memmap_boot_pages`` (192 MB here)
  was tried and rejected: adding it pushes a quiet capture to -1.8%, so those pages were
  never inside ``MemTotal``. The live residual is churn -- freeing 1 GiB of anon moved
  ``nr_anon_pages`` down 1068 MB while ``nr_free_pages`` rose only 938 MB, and the 130 MB
  difference decayed back over roughly fifteen seconds as the kernel's per-cpu stat
  batches drained. It is a measurement lag, so it is reported, never absorbed.
* ``nr_kernel_stack`` is reported in kB, not pages: 1807 threads x 16 kB is exactly
  ``KernelStack``, while reading the line as a page count inflates it fourfold.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict

from ramform.apps import resolve_app
from ramform.model import (
    AppUsage,
    Bucket,
    BucketKind,
    Cap,
    CollectorStats,
    DeveloperStats,
    MemoryInventory,
    Pressure,
    PressureKind,
    Reclaim,
    Snapshot,
)
from ramform.platforms.base import caps
from ramform.platforms.linux_hardware import read_inventory, read_thp

_KB = 1024
_RSS_CHANGE_FLOOR = 4 * 1024**2
_RETRY_AFTER = 5.0
_WARMUP_INTERVAL = 0.12


# --------------------------------------------------------------------------- pure parsers


def parse_meminfo(text: str) -> dict[str, int]:
    """Parse /proc/meminfo into byte values. Unknown fields are dropped, not guessed."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        if not parts or not parts[0].isdigit():
            continue
        out[key.strip()] = int(parts[0]) * _KB
    return out


def parse_vmstat(text: str, page_size: int = 4096) -> dict[str, int]:
    """Parse /proc/vmstat into byte values for every page-count line.

    ``page_size`` is a parameter rather than a sysconf call so that a 16 kB-page
    machine's output can be tested from a 4 kB one.
    """
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(" ")
        if not sep:
            continue
        value = rest.strip()
        if value.isdigit():
            out[key] = int(value) * page_size
    return out


def parse_psi(text: str) -> Pressure:
    """Parse /proc/pressure/{memory,io,cpu}. Missing file -> UNAVAILABLE pressure."""
    some: dict[str, float] = {}
    full: dict[str, float] = {}
    total = None
    for line in text.splitlines():
        head, sep, body = line.partition(" ")
        if not sep:
            continue
        fields: dict[str, float] = {}
        for chunk in body.split():
            k, _, v = chunk.partition("=")
            if v.replace(".", "", 1).isdigit():
                fields[k] = float(v)
        line_total = fields.pop("total", None)
        if head == "some":
            some = fields
        elif head == "full":
            full = fields
            total = int(line_total / 1000) if line_total is not None else None
    if not (some or full):
        return Pressure(PressureKind.UNAVAILABLE, note="no PSI lines parsed")
    return Pressure(
        kind=PressureKind.PSI,
        some_avg10=some.get("avg10"),
        full_avg10=full.get("avg10"),
        stalled_ms=total,
        some_avg60=some.get("avg60"),
        some_avg300=some.get("avg300"),
        full_avg60=full.get("avg60"),
        full_avg300=full.get("avg300"),
    )


def vmstat_rates(
    before: dict[str, int], after: dict[str, int], elapsed: float, page_size: int,
) -> dict[str, float | None]:
    """Convert monotonic event deltas into rates; page faults count events, not pages."""
    def rate(key: str) -> float | None:
        if elapsed <= 0 or key not in before or key not in after or after[key] < before[key]:
            return None
        return (after[key] - before[key]) / elapsed

    faults, major = rate("pgfault"), rate("pgmajfault")
    swap_in, swap_out = rate("pswpin"), rate("pswpout")
    minor = faults - major if faults is not None and major is not None and faults >= major else None
    return {
        "minor_faults_s": minor,
        "major_faults_s": major,
        "swap_in_bytes_s": swap_in * page_size if swap_in is not None else None,
        "swap_out_bytes_s": swap_out * page_size if swap_out is not None else None,
    }


_ROLLUP_FIELDS = ("Rss", "Pss", "Pss_Dirty", "Pss_Anon", "Pss_File", "Pss_Shmem", "Swap")


def parse_smaps_rollup(text: str, *, require_split: bool = False) -> dict[str, int]:
    """Parse /proc/<pid>/smaps_rollup, returning bytes.

    ``Pss`` splits the cost of shared pages across every process mapping them, which is
    the only way per-app figures can be summed to match the total. ``Pss_Anon`` versus
    ``Pss_File`` is the per-app temporary split that is this project's differentiator.
    """
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        name = key.strip()
        if name not in _ROLLUP_FIELDS:
            continue
        parts = rest.split()
        if parts and parts[0].isdigit():
            out[name] = int(parts[0]) * _KB
    if require_split and not {"Pss", "Pss_Anon", "Pss_File", "Pss_Shmem"} <= out.keys():
        return {}
    return {key: out.get(key, 0) for key in _ROLLUP_FIELDS}


def parse_status(text: str) -> dict[str, str | int]:
    """Parse the few /proc/<pid>/status lines needed for ranking and fallback sizes."""
    out: dict[str, str | int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        name = key.strip()
        if name in ("Name", "PPid", "Uid"):
            out[name] = rest.split()[0] if rest.split() else ""
        elif name in ("VmRSS", "RssAnon", "RssFile", "RssShmem", "VmSwap"):
            parts = rest.split()
            if parts and parts[0].isdigit():
                out[name] = int(parts[0]) * _KB
    return out


def build_buckets(
    meminfo: dict[str, int],
    vmstat: dict[str, int],
) -> tuple[list[Bucket], int]:
    """Partition physical memory so the regions tile MemTotal.

    Returns the buckets plus the residual that no counter explains. The residual is
    reported, never absorbed: silently padding a bucket is how monitors end up with
    bars that users cannot reconcile.
    """
    total = meminfo.get("MemTotal", 0)
    if total <= 0:
        return [], 0

    def vmem(*names: str) -> int:
        for n in names:
            if n in vmstat:
                return vmstat[n]
        return 0

    free = vmem("nr_free_pages") or meminfo.get("MemFree", 0)
    anon = vmem("nr_anon_pages") or meminfo.get("AnonPages", 0)
    file_all = vmem("nr_file_pages")
    shmem = vmem("nr_shmem") or meminfo.get("Shmem", 0)
    buffers = vmem("buffers", "nr_buffers") or meminfo.get("Buffers", 0)
    swapcached = vmem("nr_swapcached") or meminfo.get("SwapCached", 0)
    slab_rec = vmem("slab_reclaimable", "nr_slab_reclaimable") or meminfo.get("SReclaimable", 0)
    slab_unrec = vmem("slab_unreclaimable", "nr_slab_unreclaimable") or meminfo.get("SUnreclaim", 0)

    if file_all:
        # Measured identity: nr_file_pages == Cached + Buffers + SwapCached, with Shmem
        # already living inside Cached. So subtracting shmem here leaves the page cache proper,
        # and the shmem bucket below picks up exactly the bytes this one gave up.
        # Swap cache needs its own bucket too, or those bytes vanish from the board.
        cache = file_all - shmem - buffers - swapcached
    else:  # no vmstat: fall back to Cached, which itself contains Shmem but not SwapCached
        cache = meminfo.get("Cached", 0) - shmem
        swapcached = 0
    cache = max(cache, 0)

    kernel = (
        slab_unrec
        + meminfo.get("KernelStack", 0)
        + meminfo.get("PageTables", 0)
        + meminfo.get("Percpu", 0)
    )

    buckets = [
        Bucket(BucketKind.APP_OWN, anon, Reclaim.VIA_SWAP, "Anonymous (apps)",
               "yours to give back only by closing apps"),
        Bucket(BucketKind.APP_TMPFS, shmem, Reclaim.VIA_SWAP, "tmpfs / shared memory",
               "files that exist only in RAM"),
        Bucket(BucketKind.FILE_CACHE, cache, Reclaim.INSTANT, "Page cache",
               "copies of disk files, dropped the moment you need room"),
        Bucket(BucketKind.SWAP_CACHE, swapcached, Reclaim.INSTANT, "Swap cache",
               "pages already written to swap, so dropping them loses nothing"),
        Bucket(BucketKind.BLOCKDEV, buffers, Reclaim.INSTANT, "Block device cache",
               "raw disk reads kept for speed"),
        Bucket(BucketKind.SLAB_RECLAIM, slab_rec, Reclaim.INSTANT, "Reclaimable slab",
               "kernel's own file lookup cache"),
        Bucket(BucketKind.KERNEL, kernel, Reclaim.NEVER, "Kernel",
               "overhead you cannot reclaim"),
        Bucket(BucketKind.FREE, free, Reclaim.NEVER, "Untouched",
               "never allocated since boot"),
    ]
    buckets = [b for b in buckets if b.nbytes > 0]
    accounted = sum(b.nbytes for b in buckets)
    return buckets, total - accounted


# --------------------------------------------------------------------------- live capture


@dataclass(frozen=True)
class ProcStat:
    pid: int
    comm: str
    ppid: int
    uid: int
    exe: str
    rss_anon: int
    rss_file: int
    rss_shmem: int
    vm_swap: int
    pss: int
    pss_anon: int
    pss_file: int
    pss_shmem: int
    measured: bool  # True when pss_* came from smaps_rollup
    readable: bool = True  # False when the owner, not the scheduler, stands between us and PSS
    checked: float = 0.0  # monotonic time of the last per-process read
    rss_checked: float | None = None
    pss_denied: bool = False


def _read(path: str, *, report_denied: bool = False) -> str:
    """Read a pseudo-file.

    ``os.open`` plus a bytes read is measurably cheaper than a text-mode ``open`` here,
    and hundreds of these happen per sweep, so the plumbing is spelled out rather than
    left to the convenient default.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
        with open(fd, "rb", closefd=True) as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError as exc:
        if report_denied and isinstance(exc, PermissionError):
            raise
        return ""


@dataclass(frozen=True)
class TickCost:
    """What the collector spent on the last tick. Shown in the technical view: a tool
    about memory honesty has to be first to publish its own cost."""

    scan_ms: float = 0.0
    sweep_ms: float = 0.0
    group_ms: float = 0.0
    swept: int = 0
    queued: int = 0

    @property
    def total_ms(self) -> float:
        return self.scan_ms + self.sweep_ms + self.group_ms


class LinuxMemorySource:
    """Collects Snapshots from /proc without privileges.

    Cheap stat scans discover churn. New processes get budgeted batches of real PSS reads,
    while measured processes keep their last sample and its age until RSS moves or the
    sample expires. RSS is only a scheduling hint: it cannot tell whether PSS changed.
    """

    name = "linux"
    capabilities = caps(Cap.PER_APP_TEMPORARY, Cap.PSI, Cap.SWAP_ATTRIBUTION)

    def __init__(
        self,
        proc_root: str = "/proc",
        *,
        budget_ms: float = 25.0,
        scan_interval: float = 2.5,
        sweep_gap: float = 0.35,
        slow_read_ms: float = 6.0,
        stale_after: float = 45.0,
        max_apps: int = 40,
        max_processes: int = 120,
        page_size: int | None = None,
        sys_root: str | Path | None = None,
    ) -> None:
        self.proc_root = proc_root
        self._live = Path(proc_root) == Path("/proc") and sys_root is None
        self._sys_root = Path(sys_root) if sys_root is not None else Path("/sys") if self._live else None
        self._inventory: MemoryInventory | None = None
        self._inventory_loaded = False
        self._vmstat_sample: tuple[float, dict[str, int]] | None = None
        self._scanned: int | None = None
        self._sweep_covered: set[int] = set()
        self._last_full_sweep: float | None = None
        self.budget_ms = budget_ms
        self.scan_interval = scan_interval
        self.sweep_gap = sweep_gap
        self.slow_read_ms = slow_read_ms
        self.stale_after = stale_after
        self.max_apps = max_apps
        # Only the largest processes can ever reach the board; the rest cost syscalls.
        self.max_processes = max(max_processes, max_apps)
        self._page_size = page_size or os.sysconf("SC_PAGE_SIZE")
        self._sizes: dict[int, int] = {}
        self._rows: dict[int, ProcStat] = {}
        self._queue: list[int] = []
        self._exes: dict[int, str] = {}
        self._start_times: dict[int, int] = {}
        self._rss_at_read: dict[int, int] = {}
        self._retry_at: dict[int, float] = {}
        self._first_seen: dict[int, float] = {}
        self._next_scan = 0.0
        self._next_sweep = 0.0
        self.cost = TickCost()
        # Cumulative, because a one-shot reading is prime plus one tick and the interesting
        # number is the total. The GUI keeps its own window over `cost` instead.
        self.work = TickCost()

    # -- globals ------------------------------------------------------------

    def _globals(self) -> tuple[dict[str, int], dict[str, int], Pressure]:
        meminfo = parse_meminfo(_read(f"{self.proc_root}/meminfo"))
        vmstat = parse_vmstat(_read(f"{self.proc_root}/vmstat"), 1)
        psi_text = _read(f"{self.proc_root}/pressure/memory")
        pressure = parse_psi(psi_text) if psi_text else Pressure(PressureKind.UNAVAILABLE)
        return meminfo, vmstat, pressure

    def _developer_stats(self, meminfo: dict[str, int], vmstat: dict[str, int], now: float) -> DeveloperStats:
        previous = self._vmstat_sample
        self._vmstat_sample = now, vmstat
        rates = vmstat_rates(previous[1], vmstat, now - previous[0], self._page_size) if previous else {}
        return DeveloperStats(
            **rates,
            swap_total=meminfo.get("SwapTotal"), swap_free=meminfo.get("SwapFree"),
            thp=read_thp(self._sys_root) if self._sys_root is not None else None,
            collector=CollectorStats(
                scanned=self._scanned, tracked=len(self._rows),
                budget_remaining_ms=max(0.0, self.budget_ms - self.cost.sweep_ms),
                full_sweep_age_s=(time.monotonic() - self._last_full_sweep
                                  if self._last_full_sweep is not None else None),
                readable=sum(row.readable and not row.pss_denied for row in self._rows.values()),
            ),
        )

    def _check_full_sweep(self) -> None:
        readable = {pid for pid, row in self._rows.items() if row.readable and not row.pss_denied}
        if readable and readable <= self._sweep_covered:
            self._last_full_sweep = time.monotonic()
            self._sweep_covered.clear()

    # -- per process --------------------------------------------------------

    def _procs(self) -> list[tuple[int, str, int, int, int]]:
        """Read PID, command, parent, RSS and start time from one stat line per process.

        This is the cheap ranking pass. ``comm`` is parenthesised and may hold spaces and
        parentheses of its own, so the fixed fields are read after the last ``') '``; RSS
        is field 24, which is index 21 of that tail, and is measured in pages.
        """
        out: list[tuple[int, str, int, int, int]] = []
        try:
            entries = os.listdir(self.proc_root)
        except OSError:
            self._scanned = None
            return out
        self._scanned = 0
        for name in entries:
            if not name.isdigit() or int(name) == os.getpid():
                continue
            head, sep, tail = _read(f"{self.proc_root}/{name}/stat").rpartition(") ")
            fields = tail.split()
            if not sep or len(fields) < 22:
                continue
            try:
                rss = int(fields[21]) * self._page_size
                ppid = int(fields[1])
                start_time = int(fields[19])  # field 22, distinguishes recycled PIDs
            except ValueError:
                continue
            self._scanned += 1
            if rss > 0:  # kernel threads and zombies have nothing to show
                out.append((int(name), head.partition("(")[2], ppid, rss, start_time))
        return out

    def _uid_of(self, pid: int) -> int:
        try:
            return os.stat(f"{self.proc_root}/{pid}").st_uid
        except OSError:
            return -1

    def _can_read(self, uid: int) -> bool:
        """Whether the shared-aware detail of a process with this owner is open to us.

        ``smaps_rollup`` is readable by the owner and by root only, so on an ordinary desktop
        session the system daemons and every other login will *never* be measured. Saying so on
        the row is what lets the wording report a permission gap instead of promising a
        measurement that is queued forever. A pid we could not stat (``uid == -1``, already gone)
        counts as unreadable because the sweep skips it for the same reason.
        """
        return uid == os.getuid() or os.getuid() == 0

    def _rescan(self) -> None:
        """Refresh which processes exist and how big they are, from one line each.

        This pass deliberately touches neither status nor smaps: those belong to the
        budgeted sweep. It exists only so the sweep queue can be rebuilt, and it costs
        11 ms for the stat lines alone on the machine this was measured on, plus one
        ``stat()`` and one ``readlink()`` for each PID that has appeared since last time.
        """
        ranked = sorted(self._procs(), key=lambda item: item[3], reverse=True)[:self.max_processes]
        self._sizes = {pid: rss for pid, _, _, rss, _ in ranked}
        identities = {pid: start for pid, _, _, _, start in ranked}
        now = time.monotonic()
        for pid in self._start_times:
            if self._start_times[pid] != identities.get(pid):
                self._sweep_covered.discard(pid)
                del self._rows[pid]
                self._exes.pop(pid, None)
                self._rss_at_read.pop(pid, None)
                self._retry_at.pop(pid, None)
                self._first_seen.pop(pid, None)
        self._start_times = identities
        for pid, comm, ppid, rss, _ in ranked:
            if pid in self._rows:
                row = self._rows[pid]
                if not row.measured:
                    # Refresh the total RSS bound without claiming a new PSS sample.
                    self._rows[pid] = replace(row, rss_anon=rss, rss_file=0, rss_shmem=0, rss_checked=now)
                continue
            self._first_seen[pid] = now
            uid = self._uid_of(pid)
            self._rows[pid] = ProcStat(
                pid=pid,
                comm=comm,
                ppid=ppid,
                uid=uid,
                readable=self._can_read(uid),
                exe=self._exe_of(pid),
                rss_anon=rss,  # RSS stands in for the split until the sweep reads it
                rss_file=0,
                rss_shmem=0,
                vm_swap=0,
                pss=rss,  # RSS double-counts shared pages; exact=False says so downstream
                pss_anon=0,
                pss_file=0,
                pss_shmem=0,
                measured=False,
                checked=0.0,  # never read: maximal urgency in the queue
                rss_checked=now,
            )

    def _sweep_one(self, pid: int) -> bool:
        """Read one PSS sample; only success advances the cached sample's timestamp."""
        row = self._rows[pid]
        status = parse_status(_read(f"{self.proc_root}/{pid}/status"))
        if not status:
            self._retry_at[pid] = time.monotonic() + _RETRY_AFTER
            return False
        anon, file_, shmem = (status.get(key) for key in ("RssAnon", "RssFile", "RssShmem"))
        if not (isinstance(anon, int) and isinstance(file_, int) and isinstance(shmem, int)):
            # No split: keep the ranked RSS bound instead of replacing it with missing zeros.
            anon, file_, shmem = self._sizes[pid], 0, 0
        vm_swap = int(status.get("VmSwap") or 0)
        uid = self._uid_of(pid)
        readable = self._can_read(uid)
        denied = False
        rollup = {}
        if readable:
            try:
                text = _read(f"{self.proc_root}/{pid}/smaps_rollup", report_denied=True)
                rollup = parse_smaps_rollup(text, require_split=True)
            except PermissionError:
                denied = True
        # A PID can be recycled between ranking, status and smaps reads. Validate the
        # identity before publishing any new sample under the cached process name.
        fields = _read(f"{self.proc_root}/{pid}/stat").rpartition(") ")[2].split()
        if len(fields) <= 19 or fields[19] != str(self._start_times[pid]):
            return False
        if rollup:
            self._rows[pid] = replace(
                row, uid=uid, readable=True, rss_anon=anon, rss_file=file_, rss_shmem=shmem,
                vm_swap=vm_swap, checked=time.monotonic(), pss_denied=False,
                pss=rollup["Pss"], pss_anon=rollup["Pss_Anon"], pss_file=rollup["Pss_File"],
                pss_shmem=rollup["Pss_Shmem"], measured=True,
            )
            self._rss_at_read[pid] = self._sizes[pid]
            self._retry_at.pop(pid, None)
            return True
        self._retry_at[pid] = time.monotonic() + _RETRY_AFTER
        if not row.measured or not readable or denied:
            self._rows[pid] = replace(
                row, uid=uid, readable=readable, measured=False, checked=0.0,
                rss_anon=anon, rss_file=file_, rss_shmem=shmem, vm_swap=vm_swap,
                rss_checked=time.monotonic(), pss_denied=denied or row.pss_denied,
            )
            self._sweep_covered.discard(pid)
        return False

    def _queue_order(self, now: float) -> None:
        """Complete visible app groups before spending detail reads on the tail."""
        visible = group_apps(list(self._rows.values()), max_apps=self.max_apps, now=now)
        app_rank = {pid: rank for rank, app in enumerate(visible) for pid in app.pids}
        priorities = []
        for pid, row in self._rows.items():
            if not row.readable or now < self._retry_at.get(pid, 0.0):
                continue
            rss = self._sizes[pid]
            if not row.measured:
                seen = self._first_seen[pid]
                waited = now - seen >= self.stale_after
                priority = (0, seen, -rss) if waited else (1, app_rank.get(pid, self.max_apps), -rss)
            elif now - row.checked >= self.stale_after:
                priority = (2, row.checked, -rss)
            else:
                reference = self._rss_at_read[pid]
                if abs(rss - reference) < max(_RSS_CHANGE_FLOOR, reference // 10):
                    continue
                priority = (3, app_rank.get(pid, self.max_apps), -rss)
            priorities.append((*priority, pid))
        self._queue = [pid for *_, pid in sorted(priorities)]

    def _pending(self) -> bool:
        return bool(self._queue and not self._rows[self._queue[0]].measured)

    def capture_delay(self, interval: float) -> float:
        """During catch-up, publish smaller, quicker batches on the collector thread."""
        return min(interval, _WARMUP_INTERVAL) if self.budget_ms > 0 and self._pending() else interval

    def collect_stats(self) -> list[ProcStat]:
        """Spend the detail budget on first samples, then pace background refreshes.

        A kernel PSS walk cannot be interrupted, so the last read may run over the budget.
        A failed read costs time too, and retries back off without masking the sample's age.
        """
        t0 = time.perf_counter()
        now = time.monotonic()
        if now >= self._next_scan:
            self._rescan()
            self._queue_order(now)
            self._next_scan = now + self.scan_interval
        scan_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        swept = 0
        catching_up = self._pending()
        while self._queue and time.perf_counter() - t1 < self.budget_ms / 1000.0:
            pending = self._pending()
            if not pending and (catching_up or time.perf_counter() < self._next_sweep):
                break
            pid = self._queue.pop(0)
            if self._sweep_one(pid):
                swept += 1
                self._sweep_covered.add(pid)
            if not pending and time.perf_counter() - t1 >= self.slow_read_ms / 1000.0:
                self._next_sweep = time.perf_counter() + self.sweep_gap
                break
        sweep_ms = (time.perf_counter() - t1) * 1000
        self._check_full_sweep()
        self.cost = TickCost(
            scan_ms=scan_ms,
            sweep_ms=sweep_ms,
            swept=swept,
            queued=len(self._queue),
        )
        self.work = replace(
            self.work,
            scan_ms=self.work.scan_ms + self.cost.scan_ms,
            sweep_ms=self.work.sweep_ms + self.cost.sweep_ms,
            swept=self.work.swept + swept,
            queued=len(self._queue),
        )
        return list(self._rows.values())

    def _exe_of(self, pid: int) -> str:
        """Cached: readlink on /proc/<pid>/exe is cheap but pointless to repeat per tick."""
        hit = self._exes.get(pid)
        if hit is not None:
            return hit
        try:
            hit = os.readlink(f"{self.proc_root}/{pid}/exe")
        except OSError:
            hit = ""  # kernel threads, or a process owned by someone else
        self._exes[pid] = hit
        return hit

    def prime_live(self) -> None:
        """Bound the initial burst so a busy machine can show a partial board promptly."""
        self.prime(timeout_s=0.35)

    def prime(self, timeout_s: float = 10.0) -> None:
        """Preload PSS with two concurrent kernel walks; never leave a background backlog."""
        started = time.perf_counter()
        self._rescan()
        self._queue_order(time.monotonic())
        self._next_sweep = 0.0
        began = time.perf_counter()
        deadline = started + timeout_s
        swept = 0
        # Workers only touch distinct PID entries. No scan or grouping runs until the batch joins.
        if self._queue and began < deadline:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="ramform-pss") as workers:
                while self._queue and time.perf_counter() < deadline:
                    batch = self._queue[:2]
                    del self._queue[:len(batch)]
                    for pid, success in zip(batch, workers.map(self._sweep_one, batch), strict=True):
                        if success:
                            swept += 1
                            self._sweep_covered.add(pid)
                    self._check_full_sweep()
        self._next_scan = time.monotonic() + self.scan_interval
        self.cost = TickCost(
            scan_ms=(began - started) * 1000, sweep_ms=(time.perf_counter() - began) * 1000,
            swept=swept, queued=len(self._queue),
        )
        self.work = replace(
            self.work,
            scan_ms=self.work.scan_ms + self.cost.scan_ms,
            sweep_ms=self.work.sweep_ms + self.cost.sweep_ms,
            swept=self.work.swept + swept,
            queued=len(self._queue),
        )

    def capture(self) -> Snapshot:
        meminfo, vmstat, pressure = self._globals()
        if not meminfo.get("MemTotal"):
            raise OSError(f"RAM total unavailable: no valid MemTotal in {self.proc_root}/meminfo")
        sampled = time.monotonic()
        vmstat_bytes = {key: value * self._page_size for key, value in vmstat.items()}
        buckets, unaccounted = build_buckets(meminfo, vmstat_bytes)
        stats = self.collect_stats()
        t0 = time.perf_counter()
        apps = group_apps(stats, max_apps=self.max_apps)
        self.cost = replace(self.cost, group_ms=(time.perf_counter() - t0) * 1000)
        self.work = replace(self.work, group_ms=self.work.group_ms + self.cost.group_ms)
        if not self._inventory_loaded and self._sys_root is not None:
            self._inventory = read_inventory(self._sys_root, use_firmware=self._live)
            self._inventory_loaded = True
        return Snapshot(
            ts=time.time(),
            total=meminfo.get("MemTotal", 0),
            buckets=tuple(buckets),
            apps=apps,
            pressure=pressure,
            available=meminfo.get("MemAvailable"),
            caps=self.capabilities,
            unaccounted=unaccounted,
            platform="linux",
            inventory=self._inventory,
            developer=self._developer_stats(meminfo, vmstat, sampled),
        )


class _AppGroup(TypedDict):
    label: str
    icon: str | None
    own: int
    borrowed: int
    tmpfs: int
    swapped: int
    pids: list[int]
    exact: bool
    foreign: bool
    pss_denied: bool
    age_s: float
    rss_age_s: float | None
    pss_age_s: float | None


def group_apps(
    stats: list[ProcStat],
    *,
    max_apps: int = 40,
    now: float | None = None,
) -> tuple[AppUsage, ...]:
    """Collapse processes into applications by executable identity.

    Only meaningful for processes whose PSS we could actually read; RSS-only processes
    are marked ``exact=False`` so the renderer can show them as estimated instead of
    pretending they add up. ``age_s`` carries the worst age in a group, because a total
    is only as fresh as its stalest part.

    ``foreign`` separates the two reasons a group can be inexact. A row the sweep has not
    reached yet is pending and reads as such; a row whose owner we cannot read is a bound for
    the lifetime of the process, and lumping the two together has the interface promise a
    number that is never coming.
    """
    clock = time.monotonic() if now is None else now
    grouped: dict[str, _AppGroup] = {}
    for stat in stats:
        app_id, label, icon = resolve_app(stat)
        slot = grouped.setdefault(
            app_id,
            {"label": label, "icon": icon, "own": 0, "borrowed": 0, "tmpfs": 0,
             "swapped": 0, "pids": [], "exact": True, "foreign": False, "age_s": 0.0,
             "rss_age_s": None, "pss_age_s": None, "pss_denied": False},
        )
        slot["own"] += stat.pss_anon if stat.measured else stat.rss_anon
        slot["borrowed"] += stat.pss_file if stat.measured else stat.rss_file
        slot["tmpfs"] += stat.pss_shmem if stat.measured else stat.rss_shmem
        slot["swapped"] += stat.vm_swap
        slot["pids"].append(stat.pid)
        if not stat.measured:
            slot["exact"] = False
        if not stat.readable:
            slot["foreign"] = True
        if stat.pss_denied:
            slot["pss_denied"] = True
        # checked == 0.0 means the sweep has not reached this process yet; it is reported
        # as inexact rather than as a number that is 9 hours old.
        if stat.measured and stat.checked:
            age = max(0.0, clock - stat.checked)
            slot["age_s"] = max(slot["age_s"], age)
            slot["pss_age_s"] = slot["age_s"]
        elif not stat.measured and stat.rss_checked is not None:
            slot["rss_age_s"] = max(slot["rss_age_s"] or 0.0, clock - stat.rss_checked)

    apps = [
        AppUsage(
            app_id=key,
            label=data["label"],
            own=data["own"],
            borrowed=data["borrowed"],
            tmpfs=data["tmpfs"],
            swapped=data["swapped"],
            pids=tuple(data["pids"]),
            exact=data["exact"],
            foreign=data["foreign"],
            icon_key=data["icon"] or None,
            age_s=data["age_s"],
            rss_age_s=data["rss_age_s"],
            pss_age_s=data["pss_age_s"],
            pss_denied=data["pss_denied"],
        )
        for key, data in grouped.items()
    ]
    apps.sort(key=lambda a: a.total, reverse=True)
    return tuple(apps[:max_apps])
