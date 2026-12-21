"""Board layout: the pure half of the visualization.

Turns a :class:`Snapshot` into an ordered list of runs that *tile* a fixed cell count.
The Qt view paints these runs into a grid; the ASCII renderer prints them. Keeping the
geometry here means the layout is unit-testable with no display and no toolkit, and
that both renderers provably agree on the numbers.

The cell budget is allocated by largest-remainder rounding, so a 40 GB machine and a
4 GB machine draw the same board shape at the same proportions instead of the small one
looking falsely empty.
"""

from __future__ import annotations

from dataclasses import dataclass

from ramform.model import AppUsage, BucketKind, Snapshot, human

# K, S and T are deliberately absent: they name the kernel, the ownerless file cache and tmpfs
# below, and a program must never be able to wear a system region's letter. Past the last letter
# an application is drawn with UNNAMED rather than reusing a letter it does not own.
LETTERS = "ABCDEFGHIJLMNOPQRUVWXYZ"
OTHER = "+"  # processes that were never measured individually
UNNAMED = "*"  # a program too small to earn a letter: it is named in the list, not on the board
UNNAMED_CACHE = ":"
TMPFS = "T"
KERNEL = "K"
SYSTEM_CACHE = "S"
FREE = " "
UNACCOUNTED = "."
UNKNOWN = "?"  # reserved for cells the board could not place at all


def cache_glyph(glyph: str) -> str:
    """The same letter in lower case, so "this program, borrowed half" is readable as one thing.

    Encoding "temporary" as *case* rather than hue survives grayscale, colour-blindness and a
    plain terminal alike. Marks that are not letters have no case, so they get their own.
    """
    return UNNAMED_CACHE if glyph == UNNAMED else glyph.lower()


@dataclass(frozen=True)
class Run:
    """A contiguous stretch of cells belonging to one thing."""

    key: str          # app_id, or a bucket name
    label: str
    glyph: str
    nbytes: int
    cells: int
    is_temporary: bool
    app_id: str | None = None


@dataclass(frozen=True)
class BoardPlan:
    width: int
    runs: tuple[Run, ...]
    apps: tuple[AppUsage, ...]
    letters: dict[str, str]

    def runs_by_key(self) -> dict[str, Run]:
        return {r.key: r for r in self.runs}


def allocate(sizes: list[int], cells: int) -> list[int]:
    """Largest-remainder apportionment; sums to exactly ``cells``."""
    total = sum(sizes)
    if total <= 0 or cells <= 0:
        return [0] * len(sizes)
    raw = [s * cells / total for s in sizes]
    base = [int(r) for r in raw]
    short = cells - sum(base)
    order = sorted(range(len(sizes)), key=lambda i: raw[i] - base[i], reverse=True)
    for i in order[: max(short, 0)]:
        base[i] += 1
    return base


def assign_letters(apps: list[AppUsage]) -> dict[str, str]:
    """One letter per application, uppercase for its real memory, lowercase for its cache.

    Only the first ``len(LETTERS)`` programs get one. The rest are drawn as :data:`UNNAMED`,
    which is duller than a wrong letter: a mark two programs share cannot lie about which is
    which, whereas a reused letter can.
    """
    out: dict[str, str] = {}
    for app in apps[: len(LETTERS)]:
        out[app.app_id] = LETTERS[len(out)]
    return out


def plan(snapshot: Snapshot, width: int = 72) -> BoardPlan:
    """Lay the snapshot out as ``width`` cells covering physical memory exactly.

    A run may end up with *zero* cells and still belong to the plan. That is not a rounding
    accident to delete: on an 11 GB machine shown in a small window one cell is worth ~100 MB,
    so a real 40 MB application has no cells to ask for. Keeping the run means the list beside
    the board can still name it ("too small to show at this size") instead of the picture and
    the text both forgetting it exists. The cell total is unaffected, so the board still tiles.
    """
    apps = list(snapshot.top_apps)
    letters = assign_letters(apps)

    own_pool = snapshot.bucket(BucketKind.APP_OWN)
    tmpfs_pool = snapshot.bucket(BucketKind.APP_TMPFS)
    cache_pool = (
        snapshot.bucket(BucketKind.FILE_CACHE)
        + snapshot.bucket(BucketKind.SWAP_CACHE)
        + snapshot.bucket(BucketKind.BLOCKDEV)
        + snapshot.bucket(BucketKind.SLAB_RECLAIM)
    )
    kernel = snapshot.bucket(BucketKind.KERNEL)
    free = snapshot.bucket(BucketKind.FREE)
    unaccounted = max(snapshot.unaccounted, 0)

    # Phase 1: the board is divided between pools by real bytes. Everything below is a
    # subdivision of a pool, so the cells can never exceed what the pool holds.
    pools = [
        ("own", own_pool),
        ("tmpfs", tmpfs_pool),
        ("cache", cache_pool),
        ("kernel", kernel),
        ("free", free),
        ("unaccounted", unaccounted),
    ]
    pool_cells = dict(zip([k for k, _ in pools], allocate([b for _, b in pools], width), strict=True))

    runs: list[Run] = []

    # Phase 2a: split the anonymous pool across applications. The unmeasured remainder is
    # a weighted peer, so a small app cannot steal the whole pool by rounding.
    own_apps = [a for a in apps if a.own > 0]
    measured_own = sum(a.own for a in own_apps)
    other_own = max(own_pool - measured_own, 0)
    own_counts = allocate([a.own for a in own_apps] + [other_own], pool_cells["own"])
    for app, cells in zip(own_apps, own_counts[:-1], strict=True):
        if app.own:  # bytes decide membership, cells only decide whether it is drawn
            runs.append(
                Run(app.app_id, app.label, letters.get(app.app_id, UNNAMED), app.own, cells,
                    is_temporary=False, app_id=app.app_id)
            )
    if other_own:
        runs.append(
            Run("other-apps", "Other processes", OTHER, other_own, own_counts[-1], False)
        )

    if tmpfs_pool:
        runs.append(
            Run("tmpfs", "tmpfs (no disk copy)", TMPFS, tmpfs_pool, pool_cells["tmpfs"], True)
        )

    # Phase 2b: attribute the cache pool to the apps that caused it. Per-app borrowed figures
    # overlap -- one shared library is claimed by every process mapping it -- so the claims are
    # scaled *into* the pool, never out of it. Scaling up to fill the pool and then adding the
    # unclaimed remainder on top made the live list claim 6.7 GiB of cache on a machine holding
    # 3.8 GiB, which is the exact failure this phase exists to avoid: the rows must add up to
    # the pool, because the pool is the only number the kernel actually measured.
    cache_cells_total = pool_cells["cache"]
    if cache_pool:
        borrowed = [a.borrowed for a in apps]
        claimed = sum(borrowed)
        scale = cache_pool / max(claimed, cache_pool)
        shares = [int(b * scale) for b in borrowed]
        ownerless = cache_pool - sum(shares)  # what no measured process claimed, never negative
        # Cells follow the bytes each row reports, not the raw overlapping claim, so a run can
        # never be handed a cell its own number cannot support.
        counts = allocate(shares + [ownerless], cache_cells_total)
        for app, cells, share in zip(apps, counts[:-1], shares, strict=True):
            if not share:
                continue
            glyph = letters.get(app.app_id, UNNAMED)
            runs.append(
                Run(f"cache:{app.app_id}", f"{app.label} cache", cache_glyph(glyph),
                    share, cells, is_temporary=True, app_id=app.app_id)
            )
        if ownerless:
            runs.append(Run("cache:system", "Disk cache (no owner app)", SYSTEM_CACHE,
                            ownerless, counts[-1], True))

    if kernel:
        runs.append(Run("kernel", "Kernel", KERNEL, kernel, pool_cells["kernel"], False))
    if free:
        runs.append(Run("free", "Untouched", FREE, free, pool_cells["free"], False))
    if unaccounted:
        runs.append(Run("unaccounted", "Unaccounted", UNACCOUNTED, unaccounted,
                        pool_cells["unaccounted"], False))

    # A cell-count shortfall is a layout bug; fix it in the largest run rather than
    # letting the printed board silently differ from the measured one.
    drift = width - sum(r.cells for r in runs)
    if drift and runs:
        biggest = max(range(len(runs)), key=lambda i: runs[i].cells)
        target = runs[biggest]
        runs[biggest] = Run(target.key, target.label, target.glyph, target.nbytes,
                            target.cells + drift, target.is_temporary, target.app_id)

    return BoardPlan(width=width, runs=tuple(runs), apps=tuple(apps), letters=letters)


def render_text(snapshot: Snapshot, width: int = 72) -> str:
    """ASCII rendering used to validate geometry before any GUI code exists."""
    board = plan(snapshot, width)
    line = "".join(run.glyph * run.cells for run in board.runs)
    if len(line) != width:  # guard against a rounding regression, loudly
        line = (line + " " * width)[:width]

    used = snapshot.used_by_apps
    helping = snapshot.helping_you
    available = human(snapshot.available) if snapshot.available is not None else "not reported"
    app_runs = [r for r in board.runs if r.app_id and not r.is_temporary]
    # Said once above the table rather than twenty times inside it: at a terminal width a cell is
    # worth ~120 MiB, so most of the small services are named without being drawn, and the note
    # has to be somewhere a reader meets before the first row.
    header = "  apps (real / temporary):"
    if any(not r.cells for r in app_runs):
        header += '   "(no cell)" = named, too small to draw at this width'
    lines = [
        f"RAM  {human(snapshot.total)} total",
        f"┌{'─' * width}┐",
        f"│{line}│",
        f"└{'─' * width}┘",
        f"  real usage {human(used)}   ·   helping you {human(helping)}"
        f"   ·   available {available}",
        f"  pressure: {snapshot.pressure.health}"
        + (
            f" (some avg10 {snapshot.pressure.some_avg10:.1f}%)"
            if snapshot.pressure.some_avg10 is not None
            else " (not measured on this platform)"
        ),
        "",
        header,
    ]
    for run in app_runs:
        app = next(a for a in board.apps if a.app_id == run.app_id)
        bar = _mini_bar(app.total, board.apps[0].total or 1, 18)
        # The same rule the GUI follows: a bounded figure prints as a bound with its reason,
        # and an app the grid could not give a cell to is still named rather than vanished.
        if app.exact:
            own = human(app.own)
        else:
            reason = "another user" if app.foreign else "PSS access denied" if app.pss_denied else "measuring"
            own = f"up to {human(app.total)} ({reason})"
        lines.append(
            f"   [{run.glyph}] {app.label[:22]:<22} {bar} "
            f"{own} / {human(app.borrowed)}" + ("" if run.cells else "  (no cell)")
        )
    legend, shown = _legend(board)
    if legend:
        lines += ["", f"  {legend}"]
    marks = _marks(board, shown)
    if marks:
        lines.append(f"  {marks}")
    report = snapshot.check()
    if report.notes:
        lines += ["", "  notes:"] + [f"   - {n}" for n in report.notes]
    if not report.ok:
        lines += ["", "  invariant problems:"] + [f"   - {p}" for p in report.problems]
    return "\n".join(lines)


def _mini_bar(value: int, maximum: int, width: int) -> str:
    filled = max(1, round(value / maximum * width)) if value else 0
    return "█" * filled + "░" * (width - filled)


def _legend(board: BoardPlan, limit: int = 8) -> tuple[str, set[str]]:
    """The biggest regions with their byte counts, and the marks that sentence explained."""
    parts: list[str] = []
    shown: set[str] = set()
    for run in board.runs:
        if run.key in ("free",) or not run.cells or len(parts) >= limit:
            continue
        glyph = run.glyph.strip() or "␣"
        shown.add(glyph)
        parts.append(f"{glyph}={run.label} {human(run.nbytes)}")
    return "  ".join(parts), shown


def _marks(board: BoardPlan, shown: set[str]) -> str:
    """Every remaining mark on the line, named once.

    A terminal reader has no color and no list beside them, so a glyph that is printed has to be
    explained somewhere — and the system regions sort after the applications, which meant a
    length-capped legend was quietly leaving "T", "S", "K" and the empty sockets unnamed. Only
    drawn runs need naming: a region that rounded to zero cells prints no mark at all.
    """
    parts, seen = [], set(shown)
    for run in board.runs:
        glyph = run.glyph.strip() or "␣"
        if run.cells and glyph not in seen:
            seen.add(glyph)
            parts.append(f"{glyph}={run.label}")
    return "  ".join(parts)
