"""Board layout tests. Geometry is data here, so it must tile exactly and encode
"temporary" without relying on colour."""

from __future__ import annotations

from collections import Counter

from ramform.board import (
    LETTERS,
    UNNAMED,
    UNNAMED_CACHE,
    allocate,
    assign_letters,
    cache_glyph,
    plan,
    render_text,
)
from ramform.model import AppUsage, Bucket, BucketKind, Cap, Pressure, PressureKind, Reclaim, Snapshot

MIB = 1024**2
GIB = 1024**3


def snap(apps=(), *, own=3 * GIB, tmpfs=300 * MIB, cache=3 * GIB, blockdev=100 * MIB,
         slab=200 * MIB, kernel=600 * MIB, free=1 * GIB, unaccounted=16 * MIB,
         total: int | None = None, caps=(Cap.PER_APP_TEMPORARY, Cap.PSI)):
    buckets = [
        Bucket(BucketKind.APP_OWN, own, Reclaim.VIA_SWAP, "apps"),
        Bucket(BucketKind.APP_TMPFS, tmpfs, Reclaim.VIA_SWAP, "tmpfs"),
        Bucket(BucketKind.FILE_CACHE, cache, Reclaim.INSTANT, "cache"),
        Bucket(BucketKind.BLOCKDEV, blockdev, Reclaim.INSTANT, "blockdev"),
        Bucket(BucketKind.SLAB_RECLAIM, slab, Reclaim.INSTANT, "slab"),
        Bucket(BucketKind.KERNEL, kernel, Reclaim.NEVER, "kernel"),
        Bucket(BucketKind.FREE, free, Reclaim.NEVER, "free"),
    ]
    # Default to a snapshot that tiles by construction, so a test only trips an
    # invariant when it means to.
    if total is None:
        total = sum(b.nbytes for b in buckets) + unaccounted
    return Snapshot(
        ts=1.0, total=total, buckets=tuple(buckets), apps=tuple(apps),
        pressure=Pressure(PressureKind.PSI, some_avg10=0.4), available=4 * GIB,
        caps=frozenset(caps), unaccounted=unaccounted,
    )


def test_allocate_sums_to_the_requested_cell_count():
    assert sum(allocate([1, 1, 1], 10)) == 10
    assert sum(allocate([500, 1], 7)) == 7
    assert sum(allocate([7, 7, 7], 100)) == 100


def test_allocate_respects_zero_and_empty_inputs():
    assert allocate([], 10) == []
    assert allocate([0, 0], 10) == [0, 0]
    assert allocate([5, 5], 0) == [0, 0]


def test_allocate_favours_the_larger_weight():
    a, b = allocate([90, 10], 20)
    assert a == 18 and b == 2


def test_plan_tiles_the_board_exactly_at_every_width():
    apps = [AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=2 * GIB)]
    for width in (1, 5, 24, 72, 200):
        board = plan(snap(apps=apps), width)
        assert sum(r.cells for r in board.runs) == width, f"width {width}"


def test_plan_orders_real_before_temporary():
    apps = [AppUsage(app_id="a", label="A", own=1 * GIB, borrowed=2 * GIB)]
    runs = plan(snap(apps=apps), 72).runs
    first_temp = next(i for i, r in enumerate(runs) if r.is_temporary)
    last_real = max(i for i, r in enumerate(runs) if not r.is_temporary and r.app_id)
    assert last_real < first_temp


def test_letter_case_encodes_temporary_without_colour():
    """Upper = the app's own memory, lower = its reclaimable cache: readable in greyscale,
    for colour-blind users, and in a plain terminal."""
    apps = [AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=2 * GIB)]
    board = plan(snap(apps=apps), 72)
    own_run = next(r for r in board.runs if r.key == "brave")
    cache_run = next(r for r in board.runs if r.key == "cache:brave")
    assert own_run.glyph == "A"
    assert cache_run.glyph == "a"
    assert not own_run.is_temporary and cache_run.is_temporary


def test_letters_are_unique_per_app_and_stable_across_ticks():
    apps = [AppUsage(app_id=f"app{i}", label=f"App {i}", own=(30 - i) * MIB) for i in range(10)]
    letters = assign_letters(apps)
    assert len(set(letters.values())) == 10
    # Letter churn would make the board unreadable between refreshes.
    assert letters == assign_letters(apps)


def test_unclaimed_cache_stays_visible_as_ownerless():
    """Disk cache nobody mapped is still memory the user should see as reclaimable."""
    apps = [AppUsage(app_id="a", label="A", own=1 * GIB, borrowed=10 * MIB)]
    runs = plan(snap(apps=apps), 72).runs
    system = next(r for r in runs if r.key == "cache:system")
    assert system.is_temporary
    assert system.cells > 0


def test_measured_apps_smaller_than_the_pool_leave_an_other_processes_run():
    apps = [AppUsage(app_id="a", label="A", own=100 * MIB)]
    runs = plan(snap(apps=apps, own=3 * GIB), 72).runs
    other = next(r for r in runs if r.key == "other-apps")
    assert other.nbytes == 3 * GIB - 100 * MIB


def test_free_and_unaccounted_are_drawn_separately():
    """The accounting gap is a visible region, not a silent rounding error."""
    runs = plan(snap(apps=[AppUsage(app_id="a", label="A", own=1 * MIB)],
                     unaccounted=200 * MIB), 72).runs
    by_key = {r.key: r for r in runs}
    assert by_key["free"].glyph == " ", "untouched memory must be visibly empty"
    assert by_key["unaccounted"].glyph == "."
    assert by_key["unaccounted"].nbytes == 200 * MIB
    assert by_key["unaccounted"].cells >= 1


def test_a_dust_sized_region_keeps_its_row_but_no_cells():
    """Rounding a 4 KiB gap to zero cells is correct; stealing its neighbours is not.

    The run stays in the plan so the list can still account for the bytes it represents. It
    claims no space, and the cell budget is untouched.
    """
    runs = plan(snap(apps=[AppUsage(app_id="a", label="A", own=1 * MIB)],
                     unaccounted=4 * 1024), 72).runs
    gap = next(r for r in runs if r.key == "unaccounted")
    assert gap.cells == 0 and gap.nbytes == 4 * 1024
    assert sum(r.cells for r in runs) == 72


def test_regions_without_bytes_are_absent_rather_than_named_as_zero():
    """A region the snapshot does not have must not appear, drawn or listed."""
    board = plan(snap(apps=[AppUsage(app_id="a", label="A", own=1 * MIB)], unaccounted=0,
                      tmpfs=0, slab=0), 72)
    assert all(r.nbytes > 0 for r in board.runs)
    assert "unaccounted" not in {r.key for r in board.runs}


def test_the_rows_add_up_to_the_machine_at_every_grid_size():
    """The list beside the board has to sum to MemTotal, not merely look like it does.

    Overlapping per-app cache claims used to be scaled up to fill the pool and then topped up
    with the ownerless remainder on top. On live data that printed 6.7 GiB of cache for the
    3.8 GiB the kernel measured, and 14.5 GiB of rows for an 11.9 GiB machine.
    """
    apps = [AppUsage(app_id=f"app{i}", label=f"App {i}", own=200 * MIB, borrowed=900 * MIB)
            for i in range(12)]
    snapshot = snap(apps=apps)
    pool = (snapshot.bucket(BucketKind.FILE_CACHE) + snapshot.bucket(BucketKind.SWAP_CACHE)
            + snapshot.bucket(BucketKind.BLOCKDEV) + snapshot.bucket(BucketKind.SLAB_RECLAIM))
    for width in (4, 24, 72, 200):
        runs = plan(snapshot, width).runs
        assert sum(r.nbytes for r in runs) == snapshot.total, f"width {width}"
        cache = sum(r.nbytes for r in runs if r.key.startswith("cache:"))
        assert cache == pool, f"width {width}: cache rows {cache} against a {pool} pool"
        assert sum(r.cells for r in runs) == width, f"width {width}"


def test_render_text_line_matches_width():
    apps = [AppUsage(app_id="a", label="Alpha", own=1 * GIB, borrowed=2 * MIB)]
    out = render_text(snap(apps=apps), width=60)
    line = out.splitlines()[2].strip("│")
    assert len(line) == 60


def test_render_text_survives_a_degenerate_snapshot():
    """An empty or absurd snapshot must not crash the view."""
    empty = Snapshot(ts=0, total=0, buckets=(), apps=(),
                     pressure=Pressure(PressureKind.UNAVAILABLE), available=0)
    out = render_text(empty, width=40)
    assert "RAM" in out and len(out) > 0


def test_render_text_reports_invariant_problems_loudly():
    bad = snap(apps=[AppUsage(app_id="a", label="A", own=1 * MIB)], unaccounted=0)
    broken = Snapshot(
        ts=bad.ts, total=99 * GIB, buckets=bad.buckets, apps=bad.apps,
        pressure=bad.pressure, available=bad.available, caps=bad.caps, unaccounted=0,
    )
    assert "invariant problems" in render_text(broken, width=60)


def test_render_text_states_a_counter_overlap_as_a_note():
    """A healthy Linux reading can tile slightly over MemTotal. The board has to say so in
    the notes rather than raise an alarm, or every real snapshot looks broken."""
    over = snap(unaccounted=-20 * MIB)  # helper derives a tiling total, negative included
    out = render_text(over, width=60)
    assert "overlap" in out
    assert "invariant problems" not in out


def test_no_program_wears_a_system_regions_mark():
    """K, S and T name the kernel, the ownerless cache and tmpfs. Handing the eleventh program a
    "K" would make the letter stop being a key between the board and the list."""
    apps = [AppUsage(app_id=f"app{i}", label=f"App {i}", own=(600 - i) * MIB) for i in range(26)]
    runs = plan(snap(apps=apps), 200).runs
    system = {r.glyph for r in runs if r.app_id is None and r.glyph.strip()}
    named = {r.glyph for r in runs if r.app_id is not None}
    assert system & named == set()


def test_a_program_past_the_alphabet_is_marked_rather_than_given_a_used_letter():
    """Reusing a letter points two programs at one mark. "*" says "real, but read its name in
    the list", which is the honest thing a 24th hue-less region can say."""
    apps = [
        AppUsage(app_id=f"app{i}", label=f"App {i}", own=(400 - i) * MIB, borrowed=(200 - i) * MIB)
        for i in range(40)
    ]
    board = plan(snap(apps=apps), 200)
    drawn = {r.glyph for r in board.runs if r.app_id is not None}
    earned = set(board.letters.values())
    assert len(earned) == len(LETTERS)
    assert drawn - earned - {cache_glyph(g) for g in earned} == {UNNAMED, UNNAMED_CACHE}


def test_two_regions_only_share_a_mark_when_the_mark_means_the_same_thing():
    apps = [
        AppUsage(app_id=f"app{i}", label=f"App {i}", own=(400 - i) * MIB, borrowed=(200 - i) * MIB)
        for i in range(40)
    ]
    runs = plan(snap(apps=apps), 200).runs
    repeated = {g for g, n in Counter(r.glyph for r in runs).items() if n > 1}
    assert repeated <= {UNNAMED, UNNAMED_CACHE}


def test_every_mark_on_the_ascii_line_is_named_below_it():
    """A terminal reader has no color and no list beside the board, so a glyph that is printed
    but never named is a region with no key. The system runs sort last and used to be cut off."""
    apps = [
        AppUsage(app_id=f"app{i}", label=f"App {i}", own=(400 - i) * MIB, borrowed=(200 - i) * MIB)
        for i in range(40)
    ]
    out = render_text(snap(apps=apps), width=200)
    line = next(row for row in out.splitlines() if row.startswith("│"))
    key = out[out.index("apps (real / temporary)"):]
    for glyph in set(line) - {"│", " "}:
        assert f"{glyph}=" in key, f"{glyph} is drawn but never named"
    assert "␣=" in key, "untouched memory has to be named too"


def test_the_terminal_names_a_bound_with_its_reason():
    """The CLI has no legend and no tooltip: the app line is the only place it can be honest."""
    apps = [AppUsage(app_id="sshd", label="sshd", own=1 * GIB, borrowed=200 * MIB,
                     exact=False, foreign=True)]
    out = render_text(snap(apps=apps), width=120)
    assert "up to" in out
    assert "another user" in out
    assert "still measuring" not in out


def test_the_terminal_still_names_an_app_the_grid_cannot_draw():
    apps = [
        AppUsage(app_id="big", label="Big", own=3 * GIB),
        AppUsage(app_id="dust", label="Dust", own=20 * MIB),
    ]
    out = render_text(snap(apps=apps), width=24)
    assert "Dust" in out
    assert "no cell" in out
