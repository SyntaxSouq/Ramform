"""Plain-language layer for Simple mode.

Simple mode is a *translation* of the same Snapshot, never a second data path — the two
modes must always agree on every number, or the product's premise (honesty about memory)
collapses. That constraint makes this module pure and trivially testable.

Wording rules that keep it honest:
* never call page cache "wasted" or "used up"
* never imply the user should close an app unless pressure says so
* quantify the reclaimable share, because "some of it is cache" teaches nothing
* never word a permanent permission gap as work in progress
"""

from __future__ import annotations

from ramform.model import Bucket, BucketKind, Cap, Reclaim, Snapshot, human

PLAIN_BUCKET = {
    BucketKind.APP_OWN: "programs that are running right now",
    BucketKind.APP_TMPFS: "files kept only in memory, like /tmp",
    BucketKind.FILE_CACHE: "spare copies of files, ready if you need them again",
    BucketKind.SWAP_CACHE: "copies of pages that are also saved in the swap file",
    BucketKind.BLOCKDEV: "spare copies of raw disk data",
    BucketKind.SLAB_RECLAIM: "the system's own shortcut list of file locations",
    BucketKind.KERNEL: "memory the operating system needs to run",
    BucketKind.FREE: "completely unused",
}

RECLAIM_PLAIN = {
    Reclaim.INSTANT: "comes back the instant you need it",
    Reclaim.VIA_SWAP: "only comes back by moving something to the swap file",
    Reclaim.NEVER: "only frees up when a program closes",
}

# Health band -> (headline, advice). Advice is deliberately absent unless warranted.
HEALTH_COPY = {
    "comfortable": ("Plenty of room", ""),
    "busy": ("Filling up, still fine", ""),
    "strained": ("Getting tight", "Closing a large app would help."),
    "thrashing": ("Out of memory — the system is stalling", "Close something now."),
    "unknown": ("Pressure not measurable here", ""),
}


def headline(snapshot: Snapshot) -> str:
    """The one sentence a non-technical user needs, including the cache correction."""
    used = snapshot.used_by_apps
    helping = snapshot.helping_you
    if not snapshot.total:
        return "Memory measurements are unavailable."
    available = snapshot.available
    availability = f"{human(available)} available" if available is not None else "Available RAM not reported"
    pct = (used / snapshot.total * 100) if snapshot.total else 0.0
    naive = snapshot.total - snapshot.bucket(BucketKind.FREE)
    naive_pct = (naive / snapshot.total * 100) if snapshot.total else 0.0
    if helping and naive_pct - pct > 8:
        return (
            f"Looks {naive_pct:.0f}% full, but only {pct:.0f}% is really in use — "
            f"{human(helping)} is spare file copies the system hands back instantly. "
            + (f"{human(available)} still free to use." if available is not None else f"{availability}.")
        )
    return (
        f"{human(used)} in use by programs out of {human(snapshot.total)}. {availability}."
    )


def health(snapshot: Snapshot) -> tuple[str, str]:
    return HEALTH_COPY.get(snapshot.pressure.health, HEALTH_COPY["unknown"])


def describe_bucket(bucket: Bucket) -> str:
    what = PLAIN_BUCKET.get(bucket.kind, bucket.label)
    return f"{what} — {human(bucket.nbytes)}, {RECLAIM_PLAIN[bucket.reclaim]}"


def describe_app(snapshot: Snapshot, app, letter: str) -> str:
    """One line per application, with the temporary share called out when it is real.

    The per-app temporary split is the project's differentiator, but it depends on a
    platform capability, so the sentence degrades instead of inventing a number. A process
    the sweep has not reached yet is only known by its resident size, which counts shared
    pages in full, so it is stated as an upper bound rather than as a measurement -- and the
    reason for the bound is named, because waiting for a number that permission forbids is
    advice nobody can follow.
    """
    if not app.exact:
        why = "another user's process" if app.foreign else (
            "PSS access denied" if app.pss_denied else "still measuring"
        )
        return f"[{letter}] {app.label}: up to {human(app.total)} ({why})"
    if not snapshot.has(Cap.PER_APP_TEMPORARY):
        return f"[{letter}] {app.label}: {human(app.own)}"
    frac = app.temporary_fraction
    if frac < 0.15 or app.borrowed < 32 * 1024 * 1024:
        return f"[{letter}] {app.label}: {human(app.own)}"
    return (
        f"[{letter}] {app.label}: {human(app.own)} that matters, "
        f"plus {human(app.borrowed)} of file copies ({frac:.0%} of what it shows)"
    )


def caveat(snapshot: Snapshot) -> str:
    """What the platform could not tell us. Stated, never hidden."""
    missing = []
    if not snapshot.has(Cap.PER_APP_TEMPORARY):
        missing.append("this OS cannot split each app's memory into real vs cached")
    if not snapshot.has(Cap.PSI):
        missing.append("pressure here is estimated, not measured as process stall time")
    report = snapshot.check()
    if report.residual_fraction > 0.005:
        missing.append(
            f"{human(abs(report.residual_bytes))} of physical memory is not explained "
            f"by the kernel's own counters"
        )
    oldest = max((app.age_s for app in snapshot.top_apps), default=0.0)
    if oldest > 10.0:
        missing.append(
            f"app sizes were last read {oldest:.0f} s ago, while the totals above are live"
        )
    pending = [app for app in snapshot.top_apps if not app.exact and not app.permission_bounded]
    if pending:
        missing.append(
            f"{len(pending)} app sizes are upper bounds so far — the exact shared-aware figure is "
            "measured a few apps at a time"
        )
    foreign = sum(1 for app in snapshot.top_apps if app.foreign)
    if foreign:
        one = foreign == 1
        missing.append(
            f"{foreign} app{' runs' if one else 's run'} as another user, whose shared memory we "
            "may not read — the size shown stays an upper bound for as long as it lives"
        )
    denied = sum(app.pss_denied and not app.foreign for app in snapshot.top_apps)
    if denied:
        missing.append(f"PSS access was denied for {denied} app(s); RSS is shown as an upper bound")
    return "; ".join(missing)
