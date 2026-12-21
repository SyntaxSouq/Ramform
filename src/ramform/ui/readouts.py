"""Presentation text for hardware inventory, regions, and developer readouts."""

from __future__ import annotations

from ramform.model import MemorySlot, PressureKind, Snapshot, human
from ramform.ui.frame import Frame, LegendItem
from ramform.ui.geometry import UNKNOWN_KEY

UNAVAILABLE = "Unavailable"
REGION_EXPLANATIONS = {
    "cache:system": "Unattributed file and swap cache, device buffers, and reclaimable kernel slab.",
    "kernel": "Memory the OS needs for page tables, stacks, and other kernel work.",
    "tmpfs": "RAM-backed files and shared pages; reclaim may require moving them to swap.",
    "free": "Memory the OS currently reports as completely free, excluding reclaimable cache.",
    "unaccounted": "Bytes not explained by this capture's counters, which may lag or overlap.",
    "other-apps": "Anonymous memory not attributed to a named process group on this board.",
}


def hardware_total(snap: Snapshot) -> tuple[str, str]:
    installed = snap.inventory.installed if snap.inventory else None
    if installed is not None and installed >= snap.total:
        return human(installed), "installed RAM"
    return (human(snap.total) if snap.total > 0 else UNAVAILABLE), "OS-visible RAM"


def slot_text(number: int, slot: MemorySlot, *, locator: bool = False) -> str:
    name = f"Slot {number}" + (f" ({slot.locator})" if locator and slot.locator else "")
    if slot.capacity is None:
        value = "capacity unavailable"
    elif slot.capacity == 0:
        value = "empty"
    else:
        mem_type = slot.memory_type or ("(type unavailable)" if locator else "")
        value = f"{human(slot.capacity)} {mem_type}".rstrip()
    return f"{name}: {value}"


def region_details(frame: Frame, item: LegendItem) -> str:
    bound = "up to " if not item.exact else ""
    lines = [f"{item.label} — {bound}{human(item.nbytes)}", f"Region size: {bound}{item.nbytes:,} bytes"]
    if item.app_id is not None:
        app = next(app for app in frame.snapshot.apps if app.app_id == item.app_id)
        pids = f"Tracked PIDs: {len(app.pids) if app.pids else UNAVAILABLE}"
        if item.exact and frame.snapshot.platform == "linux":
            lines.extend((f"Exact PSS · Oldest: {app.age_s:.1f} s", pids))
        elif item.exact:
            lines.extend((f"Measured · PSS/RSS basis {UNAVAILABLE.lower()}", pids))
        else:
            status = "Bounded (permission)" if item.permission_bounded else "Still being measured"
            basis = "PSS + RSS upper bound" if app.pss_age_s is not None else "RSS upper bound"
            lines.extend((f"{status} · {basis}", pids))
        lines.append("Attributed share of file cache, capped by the cache pool."
                     if item.is_temporary else "Anonymous memory attributed to this app.")
        if not item.exact:
            rss_age = f"{app.rss_age_s:.1f} s" if app.rss_age_s is not None else UNAVAILABLE
            pss_age = f"{app.pss_age_s:.1f} s" if app.pss_age_s is not None else "No sample"
            lines.append(f"Oldest RSS: {rss_age} · Oldest PSS: {pss_age}")
    else:
        lines.append(REGION_EXPLANATIONS.get(item.key, "A system memory region on the board."))
    if not item.drawn:
        lines.append("Named here; too small to draw at this grid size.")
    return "\n".join(lines)


def module_occupancy(frame: Frame) -> tuple[float | None, ...]:
    """Visual fill of logical board modules, never physical per-slot residency."""
    counts = [0] * frame.layout.banks
    free = counts.copy()
    for block in frame.layout.blocks:
        if block.key != UNKNOWN_KEY:
            counts[block.bank] += block.span
        if block.key == "free":
            free[block.bank] += block.span
    cells = frame.layout.cells_per_bank
    return tuple((cells - nfree) / cells if cells and count == cells else None
                 for count, nfree in zip(counts, free, strict=True))


def developer_lines(frame: Frame) -> list[str]:
    snap = frame.snapshot
    stats, pressure = snap.developer, snap.pressure

    def value(number: float | None, fmt: str) -> str:
        return UNAVAILABLE if number is None else fmt.format(number)

    def size(number: float | None, suffix: str = "") -> str:
        return UNAVAILABLE if number is None else human(number) + suffix

    lines = []
    for stall in ("some", "full"):
        for interval in (10, 60, 300):
            avg = getattr(pressure, f"{stall}_avg{interval}") if pressure.kind is PressureKind.PSI else None
            lines.append(f"PSI {stall} avg{interval:<3}  {value(avg, '{:.2f}%')}")
    lines += [
        f"Minor page faults  {value(stats.minor_faults_s, '{:,.1f}/s')}",
        f"Major page faults  {value(stats.major_faults_s, '{:,.1f}/s')}",
        f"Swap total         {size(stats.swap_total)}",
        f"Swap used          {size(stats.swap_used)}",
        f"Swap free          {size(stats.swap_free)}",
        f"Swap in            {size(stats.swap_in_bytes_s, '/s')}",
        f"Swap out           {size(stats.swap_out_bytes_s, '/s')}",
        f"Transparent huge pages  {stats.thp or UNAVAILABLE}",
    ]
    work = stats.collector
    scanned = value(work.scanned if work else None, '{:,}')
    tracked = value(work.tracked if work else None, '{:,}')
    budget = value(work.budget_remaining_ms if work else None, '{:.1f} ms')
    age = value(work.full_sweep_age_s if work else None, '{:.1f} s ago')
    if work and work.full_sweep_age_s is None:
        age = "not yet completed" if work.readable else "no readable tracked processes"
    lines += [
        f"Last scan / tracked     {scanned} / {tracked} processes",
        f"PSS budget remaining    {budget} (last capture)",
        f"Last full PSS sweep     {age} (readable tracked processes)",
        "",
        "Board fill · logical modules, not physical slot usage",
    ]
    for number, percent in enumerate(module_occupancy(frame), 1):
        lines.append(f"Board module {number:02}    {value(percent, '{:.1%}')} non-free cells"
                     if percent is not None else f"Board module {number:02}    {UNAVAILABLE}")
    return lines
