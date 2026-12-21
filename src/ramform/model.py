"""Platform-blind memory model.

Every number the UI shows originates here. The module is deliberately pure: it knows
nothing about /proc, sysctl or PDH, and nothing about Qt. That is what lets the same
tests run for all three platforms on one machine.

Units are bytes throughout. Adapters convert at the edge (Linux reports kB in
/proc/meminfo and 4 kB pages in /proc/vmstat).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

__all__ = [
    "AppUsage",
    "Bucket",
    "BucketKind",
    "Cap",
    "CollectorStats",
    "DeveloperStats",
    "InvariantReport",
    "MemoryInventory",
    "MemorySlot",
    "Pressure",
    "PressureKind",
    "Reclaim",
    "Snapshot",
    "human",
]


# How much the OS's own memory counters may overlap physical RAM before the snapshot stops
# being trustworthy. Measured on Linux kernel 6.17 with tools/overlap.py: about 0.3%, stable
# across reads, because page-table and kernel-stack pages appear both in their own line and
# inside the page-allocator totals that the board tiles with.
COUNTER_OVERLAP_TOLERANCE = 0.01

# The same residual, approached from the other side: how much of MemTotal the kernel's named
# counters fail to explain. tools/residual.py measured a quiet capture at -0.19% and a desktop
# under churn between +0.9% and +2.1%, rising the moment a gigabyte was freed and decaying back
# within about fifteen seconds -- the page-state counters are batched per cpu, so they lag the
# machine. That is a property of /proc rather than a broken adapter, so it earns a note. The
# band that fails a snapshot is set above it; the strict per-bucket assertions live in the
# fixture tests, where dropping a bucket is caught exactly instead of by a threshold.
RESIDUAL_NOTE_FRACTION = 0.01
RESIDUAL_PROBLEM_FRACTION = 0.05


class BucketKind(StrEnum):
    """Top-level partitions of physical memory. Mutually exclusive by construction."""

    APP_OWN = "app_own"          # anonymous pages: gone only when the app exits
    APP_TMPFS = "app_tmpfs"      # tmpfs / shared memory: no disk copy, needs swap
    FILE_CACHE = "file_cache"    # copies of on-disk files: reclaimable instantly
    SWAP_CACHE = "swap_cache"    # copies of swapped-out pages: a disk copy already exists
    BLOCKDEV = "blockdev"        # block device cache: reclaimable instantly
    SLAB_RECLAIM = "slab_reclaim"  # kernel dentry/inode cache: reclaimable
    KERNEL = "kernel"            # unreclaimable kernel overhead
    FREE = "free"                # never touched
    # The measured gap between the counters and physical total is carried separately on
    # Snapshot.unaccounted rather than as a bucket, so invariant 1 stays checkable.


class Reclaim(StrEnum):
    """What happens to a bucket when memory pressure arrives. This is the whole story."""

    INSTANT = "instant"      # kernel drops it, no I/O, no stall
    VIA_SWAP = "via_swap"    # must be written out first; can stall the machine
    NEVER = "never"          # only an exiting process frees it


class Cap(StrEnum):
    """Per-platform abilities. Absent capabilities change rendering, never data."""

    PER_APP_TEMPORARY = "per_app_temporary"  # can split one app into own vs borrowed
    PSI = "psi"                              # real stall-time pressure (Linux)
    COMPRESSED = "compressed"                # a compressed tier exists (macOS/Windows)
    SWAP_ATTRIBUTION = "swap_attribution"     # per-app swapped-out amount is known


class PressureKind(StrEnum):
    PSI = "psi"
    DERIVED = "derived"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Bucket:
    kind: BucketKind
    nbytes: int
    reclaim: Reclaim
    label: str
    plain: str = ""

    def __post_init__(self) -> None:
        if self.nbytes < 0:
            raise ValueError(f"{self.kind.value} has negative size {self.nbytes}")


@dataclass(frozen=True)
class AppUsage:
    """One application, already rolled up across all of its processes.

    ``own`` is the irreducible cost of the app, ``borrowed`` is file cache held on its
    behalf (it survives the app and costs nothing to release), ``tmpfs`` needs swap.

    ``exact`` says whether ``own`` came from a shared-aware measurement or from a resident-size
    upper bound. ``foreign`` says *why* it is inexact when the reason is permission rather than
    timing: another user's process cannot be read without elevated rights, so that bound will
    never be refined, and calling it "still measuring" would promise a number that never arrives.
    """

    app_id: str
    label: str
    own: int
    borrowed: int = 0
    tmpfs: int = 0
    swapped: int = 0
    pids: tuple[int, ...] = ()
    exact: bool = True
    foreign: bool = False
    icon_key: str | None = None
    age_s: float = 0.0  # how long ago the underlying processes were last read
    rss_age_s: float | None = None  # oldest RSS contributor to a bound, if recorded
    pss_age_s: float | None = None  # oldest measured contributor, including mixed groups
    pss_denied: bool = False  # a read was denied even though the owner check passed

    @property
    def permission_bounded(self) -> bool:
        return self.foreign or self.pss_denied

    @property
    def total(self) -> int:
        """What the user would describe as 'what this app is using'."""
        return self.own + self.borrowed + self.tmpfs

    @property
    def temporary_fraction(self) -> float:
        """Share of the app's footprint that evaporates under pressure.

        Used both for hatched rendering and for the Simple-mode sentence.
        """
        t = self.total
        return (self.borrowed / t) if t else 0.0

    def __post_init__(self) -> None:
        if not self.app_id:
            raise ValueError("app_id must be non-empty")


@dataclass(frozen=True)
class Pressure:
    """Stall-based memory pressure, or the best available derivation of it."""

    kind: PressureKind
    some_avg10: float | None = None
    full_avg10: float | None = None
    stalled_ms: int | None = None
    note: str = ""
    some_avg60: float | None = None
    some_avg300: float | None = None
    full_avg60: float | None = None
    full_avg300: float | None = None

    @property
    def is_measured(self) -> bool:
        return self.kind is PressureKind.PSI

    @property
    def health(self) -> str:
        """Coarse, colorable health band for Simple mode."""
        v = self.some_avg10
        if v is None:
            return "unknown"
        if v < 1.0:
            return "comfortable"
        if v < 10.0:
            return "busy"
        if v < 40.0:
            return "strained"
        return "thrashing"


@dataclass(frozen=True)
class InvariantReport:
    ok: bool
    problems: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    residual_bytes: int = 0
    residual_fraction: float = 0.0


@dataclass(frozen=True)
class MemorySlot:
    locator: str
    capacity: int | None  # zero only when the source explicitly reports empty
    memory_type: str = ""


@dataclass(frozen=True)
class MemoryInventory:
    source: str
    slots: tuple[MemorySlot, ...]
    installed: int | None = None  # a partial EDAC inventory does not establish this


@dataclass(frozen=True)
class CollectorStats:
    scanned: int | None
    tracked: int
    budget_remaining_ms: float
    full_sweep_age_s: float | None
    readable: int


@dataclass(frozen=True)
class DeveloperStats:
    minor_faults_s: float | None = None
    major_faults_s: float | None = None
    swap_total: int | None = None
    swap_free: int | None = None
    swap_in_bytes_s: float | None = None
    swap_out_bytes_s: float | None = None
    thp: str | None = None
    collector: CollectorStats | None = None

    @property
    def swap_used(self) -> int | None:
        if self.swap_total is not None and self.swap_free is not None and self.swap_free <= self.swap_total:
            return self.swap_total - self.swap_free
        return None


@dataclass(frozen=True)
class Snapshot:
    """One immutable instant of memory state, handed to the UI layer."""

    ts: float
    total: int
    buckets: tuple[Bucket, ...]
    apps: tuple[AppUsage, ...]
    pressure: Pressure
    available: int | None
    caps: frozenset[Cap] = field(default_factory=frozenset)
    unaccounted: int = 0
    platform: str = "unknown"
    inventory: MemoryInventory | None = None
    developer: DeveloperStats = field(default_factory=DeveloperStats)

    def bucket(self, kind: BucketKind) -> int:
        for b in self.buckets:
            if b.kind is kind:
                return b.nbytes
        return 0

    @property
    def used_by_apps(self) -> int:
        """The honest 'used' figure: memory that is *not* a reusable file copy."""
        return self.bucket(BucketKind.APP_OWN) + self.bucket(BucketKind.APP_TMPFS)

    @property
    def helping_you(self) -> int:
        """Reclaimable-without-loss memory: cache working for the user, not against them."""
        return (
            self.bucket(BucketKind.FILE_CACHE)
            + self.bucket(BucketKind.SWAP_CACHE)
            + self.bucket(BucketKind.BLOCKDEV)
            + self.bucket(BucketKind.SLAB_RECLAIM)
        )

    @property
    def kernel_overhead(self) -> int:
        return self.bucket(BucketKind.KERNEL)

    @property
    def top_apps(self) -> tuple[AppUsage, ...]:
        return tuple(sorted(self.apps, key=lambda a: a.total, reverse=True))

    def has(self, cap: Cap) -> bool:
        return cap in self.caps

    def check(self) -> InvariantReport:
        """Validate the tiling guarantees from SPEC.md §5.

        Returns a report instead of raising because a slightly-off accounting error is
        a fact to *display*, not a crash to hide.
        """
        problems: list[str] = []
        notes: list[str] = []
        accounted = sum(b.nbytes for b in self.buckets)
        kinds = [b.kind for b in self.buckets]
        if len(kinds) != len(set(kinds)):
            problems.append("duplicate bucket kinds present in snapshot")
        if self.unaccounted < 0:
            # Measured on kernel 6.17 (tools/overlap.py): the kernel reports slightly more
            # in its named counters than MemTotal holds, because page-table and kernel-stack
            # pages are counted in their own line as well as in the page-allocator totals
            # this model tiles with. A small overlap is a property of /proc, so it is stated
            # as a note; a large one means the adapter has started double counting.
            overlap = -self.unaccounted
            share = overlap / self.total if self.total else 1.0
            if share > COUNTER_OVERLAP_TOLERANCE:
                problems.append(
                    f"counters overlap by {human(overlap)} ({share:.1%}), over tolerance"
                )
            else:
                notes.append(
                    f"the kernel's counters overlap by {human(overlap)}: the regions tile "
                    f"physical RAM, so one of them is counted twice by {share:.2%}"
                )
        if accounted + self.unaccounted != self.total:
            drift = self.total - (accounted + self.unaccounted)
            problems.append(
                f"buckets {accounted} + unaccounted {self.unaccounted} != total {self.total}"
                f" (off by {drift} bytes)"
            )
        if self.available is not None and self.available > self.total:
            problems.append(f"available {self.available} exceeds total {self.total}")

        pool = self.used_by_apps + self.bucket(BucketKind.FILE_CACHE) + self.bucket(BucketKind.SLAB_RECLAIM)
        exact_own = sum(a.own for a in self.apps if a.exact)
        if exact_own > pool:
            problems.append(f"per-app own {exact_own} exceeds the pool {pool} it is drawn from")

        for a in self.apps:
            if a.own < 0 or a.borrowed < 0 or a.tmpfs < 0:
                problems.append(f"{a.app_id} reports a negative component")

        residual = self.total - accounted if self.total else 0
        frac = abs(residual) / self.total if self.total else 0.0
        if frac > RESIDUAL_PROBLEM_FRACTION:
            problems.append(
                f"accounting residual {frac:.1%} exceeds {RESIDUAL_PROBLEM_FRACTION:.0%}: "
                f"a bucket is missing or double counted"
            )
        elif frac > RESIDUAL_NOTE_FRACTION:
            notes.append(
                f"{human(abs(residual))} of physical memory ({frac:.1%}) is not in the kernel's "
                f"named counters: they lag while memory moves, and the board draws this region "
                f"rather than hiding it"
            )
        return InvariantReport(
            ok=not problems,
            problems=tuple(problems),
            notes=tuple(notes),
            residual_bytes=residual,
            residual_fraction=frac,
        )


_KIB = 1024
_MIB = _KIB**2
_GIB = _KIB**3


def human(nbytes: float, *, precision: int = 1) -> str:
    """Compact, locale-free size string sized for a board label."""
    n = abs(nbytes)
    if n >= _GIB:
        val, unit = nbytes / _GIB, "GiB"
    elif n >= _MIB:
        val, unit = nbytes / _MIB, "MiB"
    elif n >= _KIB:
        val, unit = nbytes / _KIB, "KiB"
    else:
        return f"{int(nbytes)} B"
    text = f"{val:.{precision}f}" if val < 100 else f"{val:.0f}"
    return f"{text.rstrip('0').rstrip('.') if '.' in text else text} {unit}"
