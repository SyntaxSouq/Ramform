"""Model invariants. These are the promises the picture makes to the user."""

from __future__ import annotations

import pytest

from ramform.model import (
    AppUsage,
    Bucket,
    BucketKind,
    Cap,
    Pressure,
    PressureKind,
    Reclaim,
    Snapshot,
    human,
)

GIB = 1024**3
MIB = 1024**2


def make_snapshot(buckets, apps=(), total=8 * GIB, **kw):
    return Snapshot(
        ts=1.0,
        total=total,
        buckets=tuple(buckets),
        apps=tuple(apps),
        pressure=Pressure(PressureKind.PSI, some_avg10=0.5),
        available=kw.pop("available", 4 * GIB),
        **kw,
    )


def test_buckets_tile_exactly_when_unaccounted_is_zero():
    snap = make_snapshot(
        [
            Bucket(BucketKind.APP_OWN, 3 * GIB, Reclaim.VIA_SWAP, "apps"),
            Bucket(BucketKind.FILE_CACHE, 3 * GIB, Reclaim.INSTANT, "cache"),
            Bucket(BucketKind.FREE, 2 * GIB, Reclaim.NEVER, "free"),
        ],
        total=8 * GIB,
    )
    report = snap.check()
    assert report.ok, report.problems
    assert report.residual_bytes == 0


def test_missing_bytes_are_reported_not_absorbed():
    """A gap must surface as a number; silently padding a bucket is the classic lie."""
    snap = make_snapshot(
        [Bucket(BucketKind.APP_OWN, 3 * GIB, Reclaim.VIA_SWAP, "apps")],
        total=8 * GIB,
    )
    report = snap.check()
    assert not report.ok
    assert any("!= total" in p for p in report.problems)


def test_large_residual_fails_the_honesty_threshold():
    snap = make_snapshot(
        [Bucket(BucketKind.APP_OWN, 3 * GIB, Reclaim.VIA_SWAP, "apps")],
        total=4 * GIB,
        unaccounted=1 * GIB,
    )
    report = snap.check()
    assert report.residual_fraction == pytest.approx(0.25)
    assert any("residual" in p for p in report.problems)


def test_negative_bucket_is_rejected_at_construction():
    with pytest.raises(ValueError, match="negative"):
        Bucket(BucketKind.APP_OWN, -1, Reclaim.VIA_SWAP, "apps")


def test_a_small_counter_overlap_is_a_note_not_a_failure():
    """Real behavior of /proc on kernel 6.17: the named counters add to slightly more than
    MemTotal holds. Failing the snapshot over 0.3% would make the board refuse to draw."""
    snap = make_snapshot(
        [
            Bucket(BucketKind.APP_OWN, 4 * GIB, Reclaim.VIA_SWAP, "apps"),
            Bucket(BucketKind.KERNEL, 4 * GIB + 30 * MIB, Reclaim.NEVER, "kernel"),
        ],
        total=8 * GIB,
        unaccounted=-30 * MIB,
    )
    report = snap.check()
    assert report.ok, report.problems
    assert any("overlap" in n for n in report.notes)


def test_a_large_counter_overlap_is_still_a_failure():
    """If the overlap grows past the measured tolerance, an adapter has started double
    counting for real, and that must not be excused as kernel behavior."""
    snap = make_snapshot(
        [
            Bucket(BucketKind.APP_OWN, 4 * GIB, Reclaim.VIA_SWAP, "apps"),
            Bucket(BucketKind.KERNEL, 4 * GIB + 400 * MIB, Reclaim.NEVER, "kernel"),
        ],
        total=8 * GIB,
        unaccounted=-400 * MIB,
    )
    assert any("overlap" in p for p in snap.check().problems)


def test_available_larger_than_total_is_a_bug():
    snap = make_snapshot(
        [Bucket(BucketKind.FREE, 8 * GIB, Reclaim.NEVER, "free")],
        available=9 * GIB,
    )
    assert any("exceeds total" in p for p in snap.check().problems)


def test_per_app_own_cannot_exceed_the_pool():
    apps = [AppUsage(app_id="a", label="A", own=9 * GIB)]
    snap = make_snapshot(
        [
            Bucket(BucketKind.APP_OWN, 1 * GIB, Reclaim.VIA_SWAP, "apps"),
            Bucket(BucketKind.FREE, 7 * GIB, Reclaim.NEVER, "free"),
        ],
        apps=apps,
    )
    assert any("exceeds the pool" in p for p in snap.check().problems)


def test_estimated_apps_do_not_count_against_the_pool_bound():
    """RSS-only rows are explicitly non-additive, so they cannot violate invariant 2."""
    apps = [AppUsage(app_id="a", label="A", own=9 * GIB, exact=False)]
    snap = make_snapshot(
        [
            Bucket(BucketKind.APP_OWN, 1 * GIB, Reclaim.VIA_SWAP, "apps"),
            Bucket(BucketKind.FREE, 7 * GIB, Reclaim.NEVER, "free"),
        ],
        apps=apps,
    )
    assert snap.check().ok


def test_used_by_apps_excludes_reclaimable_cache():
    snap = make_snapshot(
        [
            Bucket(BucketKind.APP_OWN, 2 * GIB, Reclaim.VIA_SWAP, "apps"),
            Bucket(BucketKind.APP_TMPFS, 300 * MIB, Reclaim.VIA_SWAP, "tmpfs"),
            Bucket(BucketKind.FILE_CACHE, 4 * GIB, Reclaim.INSTANT, "cache"),
        ]
    )
    assert snap.used_by_apps == 2 * GIB + 300 * MIB
    assert snap.helping_you == 4 * GIB


def test_temporary_fraction_drives_the_hatch():
    app = AppUsage(app_id="b", label="B", own=1 * GIB, borrowed=3 * GIB)
    assert app.total == 4 * GIB
    assert app.temporary_fraction == pytest.approx(0.75)
    assert AppUsage(app_id="z", label="Z", own=0).temporary_fraction == 0.0


@pytest.mark.parametrize(
    ("avg10", "expected"),
    [(0.0, "comfortable"), (0.9, "comfortable"), (5.0, "busy"), (39.0, "strained"), (90.0, "thrashing")],
)
def test_pressure_health_bands(avg10, expected):
    assert Pressure(PressureKind.PSI, some_avg10=avg10).health == expected


def test_unmeasured_pressure_is_not_reported_as_healthy():
    """A platform without PSI must not silently render as 'comfortable'."""
    p = Pressure(PressureKind.UNAVAILABLE)
    assert not p.is_measured
    assert p.health == "unknown"


def test_capabilities_are_explicit():
    snap = make_snapshot([], caps=frozenset({Cap.PSI}))
    assert snap.has(Cap.PSI)
    assert not snap.has(Cap.PER_APP_TEMPORARY)


@pytest.mark.parametrize(
    ("nbytes", "expected"),
    [
        (512, "512 B"),
        (2 * 1024, "2 KiB"),
        (int(1.5 * GIB), "1.5 GiB"),
        (8 * GIB, "8 GiB"),
        (120 * MIB, "120 MiB"),
        (0, "0 B"),
    ],
)
def test_human(nbytes, expected):
    assert human(nbytes) == expected


def test_human_handles_negatives_for_deltas():
    assert human(-3.5 * GIB) == "-3.5 GiB"


def test_a_residual_the_kernel_lags_behind_is_a_note_rather_than_a_failure():
    """tools/residual.py: a busy desktop leaves 0.9-2.1% unexplained for ~15 s at a time.

    Failing a snapshot for that would cry wolf on a healthy machine, so the band between the
    note threshold and the problem threshold reports without declaring the view untrustworthy.
    """
    total = 10 * GIB
    leftover = total // 32  # 3.1%: over the note threshold, under the problem one
    snap = make_snapshot(
        [Bucket(BucketKind.APP_OWN, total - leftover, Reclaim.VIA_SWAP, "apps")],
        total=total,
        unaccounted=leftover,
    )
    report = snap.check()
    assert report.ok, report.problems
    assert report.residual_fraction == pytest.approx(1 / 32)
    assert any("lag" in n for n in report.notes)
