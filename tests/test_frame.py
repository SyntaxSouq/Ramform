"""Frame tests: what the board is allowed to claim, checked without opening a window.

These are the assertions that matter for a picture of hardware — that the painted regions sum
to the machine, that the list beside the board names every region it shows (and every region it
could not fit), and that color and motion are consequences of the data rather than of the order
things happened to arrive in.
"""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from ramform.board import KERNEL, LETTERS, OTHER, SYSTEM_CACHE, TMPFS, UNACCOUNTED, UNKNOWN, UNNAMED, plan
from ramform.model import AppUsage, Bucket, BucketKind, Cap, Pressure, PressureKind, Reclaim, Snapshot
from ramform.ui.frame import build_frame, legend_lines, mark_key, painted_bytes, rebuild
from ramform.ui.geometry import bank_bytes, block_bytes
from ramform.ui.palette import AA_RATIO, contrast_ratio
from ramform.ui.readouts import module_occupancy, region_details

MIB = 1024**2
GIB = 1024**3

APPS = (
    AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=2 * GIB),
    AppUsage(app_id="qoder", label="Qoder", own=700 * MIB, borrowed=120 * MIB),
    AppUsage(app_id="shell", label="Shell", own=40 * MIB),
)


def snap(apps=APPS, *, some_avg10=0.4, **overrides):
    values = {
        "own": 3 * GIB, "tmpfs": 300 * MIB, "cache": 3 * GIB, "blockdev": 100 * MIB,
        "slab": 200 * MIB, "kernel": 600 * MIB, "free": 1 * GIB,
    }
    values.update(overrides)
    buckets = [
        Bucket(BucketKind.APP_OWN, values["own"], Reclaim.VIA_SWAP, "apps"),
        Bucket(BucketKind.APP_TMPFS, values["tmpfs"], Reclaim.VIA_SWAP, "tmpfs"),
        Bucket(BucketKind.FILE_CACHE, values["cache"], Reclaim.INSTANT, "cache"),
        Bucket(BucketKind.BLOCKDEV, values["blockdev"], Reclaim.INSTANT, "blockdev"),
        Bucket(BucketKind.SLAB_RECLAIM, values["slab"], Reclaim.INSTANT, "slab"),
        Bucket(BucketKind.KERNEL, values["kernel"], Reclaim.NEVER, "kernel"),
        Bucket(BucketKind.FREE, values["free"], Reclaim.NEVER, "free"),
    ]
    unaccounted = 16 * MIB
    total = sum(b.nbytes for b in buckets) + unaccounted
    return Snapshot(
        ts=1.0, total=total, buckets=tuple(buckets), apps=tuple(apps),
        pressure=Pressure(PressureKind.PSI, some_avg10=some_avg10), available=4 * GIB,
        caps=frozenset({Cap.PER_APP_TEMPORARY, Cap.PSI}), unaccounted=unaccounted,
    )


def frame(**kwargs):
    kwargs.setdefault("cols", 24)
    kwargs.setdefault("rows", 6)
    snapshot = kwargs.pop("snapshot", snap())
    return build_frame(snapshot, **kwargs)


def shape(f):
    """The picture as data: which region sits where, and how big it is drawn."""
    return [(b.bank, b.row, b.col, b.span, b.key) for b in f.layout.blocks]


def test_the_painted_cells_add_up_to_the_whole_machine():
    """The board's entire claim is that it tiles physical RAM. If a bank were counted twice, or
    a block dropped to make the grid tidy, this is where it shows."""
    for banks in (1, 2, 4):
        f = frame(banks=banks)
        total = f.snapshot.total
        assert painted_bytes(f) == total, f"{banks} banks"
        # A single block's estimate is allowed to round, but never by more than its own cells.
        for block, nbytes in bank_bytes(f.layout, total)[:8]:
            assert abs(nbytes - block_bytes(block, total, f.layout)) <= 1
        assert f.layout.total_cells == banks * f.layout.cells_per_bank


def test_every_cell_of_every_bank_is_claimed_by_exactly_one_region():
    f = frame(banks=2)
    covered = sum(b.span for b in f.layout.blocks)
    assert covered == f.layout.total_cells
    for bank in range(f.layout.banks):
        for row in range(f.layout.rows):
            for col in range(f.layout.cols):
                assert f.layout.block_at(bank, col, row) is not None, (bank, col, row)


def test_the_list_names_every_region_the_board_drew():
    """A legend row with no region is the unforgivable direction: the user reads a number that
    is nowhere on the board.

    The other direction is deliberately looser now than it used to be. A region that rounds to
    zero cells in a small window keeps its row and says so, because a text alternative that
    loses rows whenever the window shrinks is not an alternative -- so the contract is "drawn
    rows match drawn blocks exactly, undrawn rows are flagged as such".
    """
    f = frame(banks=2)
    drawn = {b.key for b in f.layout.blocks if b.glyph != UNKNOWN}
    assert {item.key for item in f.legend if item.drawn} == drawn
    for item in f.legend:
        assert item.drawn == (item.key in drawn), item.key
    assert all(item.nbytes > 0 for item in f.legend)


def test_each_bank_draws_the_same_map_because_that_is_what_striping_does():
    f = frame(banks=2)
    first = [(b.key, b.col, b.row, b.span) for b in f.layout.blocks if b.bank == 0]
    second = [(b.key, b.col, b.row, b.span) for b in f.layout.blocks if b.bank == 1]
    assert first == second


def test_motion_only_while_the_machine_is_actually_reclaiming():
    assert not frame(snapshot=snap()).motion  # comfortable
    assert frame(snapshot=snap(some_avg10=15)).motion is True
    assert frame(snapshot=snap(some_avg10=60)).motion is True
    # A user who turned animations off must get a still board even under pressure.
    assert not frame(snapshot=snap(some_avg10=60), animate=False).motion


def test_an_app_keeps_its_color_when_something_else_grows():
    """Hues are keyed by id, not by rank. If they followed size, the board's most obvious
    visual property would change every time a download finished."""
    small = snap()
    grew = snap(cache=5 * GIB)
    before = frame(snapshot=small).styles["brave"].fill[:3]
    after = frame(snapshot=grew).styles["brave"].fill[:3]
    assert before == after


def test_a_cache_region_wears_its_owners_color():
    """The softened fill of a borrowed region is deliberately darker, so what has to match is
    the hue the legend swatch shows: one application, drawn two ways."""
    f = frame()
    assert f.styles["cache:brave"].hue == f.styles["brave"].hue
    assert f.styles["cache:brave"].is_hatched
    assert not f.styles["brave"].is_hatched


def test_the_board_names_an_upper_bound_as_an_upper_bound():
    """The widget's tooltips come from here, so the honesty rule has to be applied at the
    point where a number becomes a sentence."""
    rough = snap(apps=(AppUsage(app_id="brave", label="Brave", own=1 * GIB, exact=False),))
    f = frame(snapshot=rough)
    block = next(b for b in f.layout.blocks if b.key == "brave")
    assert "still measuring" in f.tooltip(block)
    own = next(b for b in f.layout.blocks if b.key == "kernel")
    assert "still measuring" not in f.tooltip(own)


@pytest.mark.parametrize(("exact", "foreign", "denied", "expected"), [
    (True, False, False, "Exact PSS · Oldest: 2.0 s"),
    (False, False, False, "Still being measured · RSS upper bound"),
    (False, True, False, "Bounded (permission) · RSS upper bound"),
    (False, False, True, "Bounded (permission) · RSS upper bound"),
])
def test_region_details_distinguish_pss_from_rss(exact, foreign, denied, expected):
    app = AppUsage("brave", "Brave", GIB, pids=(5, 6), exact=exact, foreign=foreign,
                   age_s=2.0, rss_age_s=1.0, pss_denied=denied)
    current = frame(snapshot=replace(snap(apps=(app,)), platform="linux"))
    row = next(item for item in current.legend if item.key == "brave")
    details = region_details(current, row)
    assert expected in details and "Tracked PIDs: 2" in details and "1,073,741,824 bytes" in details
    if not exact:
        assert "up to 1 GiB" in details and "Oldest RSS: 1.0 s · Oldest PSS: No sample" in details


@pytest.mark.parametrize("total", [2 * MIB, 8 * 1024 * GIB])
def test_extreme_ram_sizes_tile_exactly_and_keep_a_one_byte_region(total):
    snapshot = replace(snap(apps=()), total=total, available=total - 1, unaccounted=0, buckets=(
        Bucket(BucketKind.KERNEL, 1, Reclaim.NEVER, "kernel"),
        Bucket(BucketKind.FREE, total - 1, Reclaim.NEVER, "free"),
    ))
    current = frame(snapshot=snapshot, cols=3, rows=1, banks=4)
    kernel = next(item for item in current.legend if item.key == "kernel")
    assert painted_bytes(current) == total
    assert kernel.nbytes == 1 and not kernel.drawn


def test_module_fill_matches_non_free_cells_and_not_physical_placement():
    current = frame(banks=4)
    grid = current.layout
    occupied = grid.cells_of(lambda block: block.bank == 0 and block.key != "free")
    assert module_occupancy(current) == (occupied / grid.cells_per_bank,) * 4


def test_an_unmeasured_apps_legends_entry_says_so():
    rough = snap(apps=(AppUsage(app_id="brave", label="Brave", own=1 * GIB, exact=False),))
    f = frame(snapshot=rough)
    item = next(i for i in f.legend if i.key == "brave")
    assert not item.exact


def test_a_degenerate_snapshot_still_tiles():
    """Zero free, zero apps, all cache: the board must not invent a region or leave a hole."""
    empty = snap(apps=(), own=0, tmpfs=0, blockdev=0, slab=0, free=0)
    f = frame(snapshot=empty)
    assert sum(b.span for b in f.layout.blocks) == f.layout.total_cells
    assert {item.key for item in f.legend} == {b.key for b in f.layout.blocks}


@pytest.mark.parametrize("banks", [1, 2, 3])
def test_odd_bank_counts_are_allowed_because_machines_have_them(banks):
    f = frame(banks=banks, cols=13, rows=4)
    assert len({b.bank for b in f.layout.blocks}) == banks


def test_switching_theme_recolors_without_moving_a_single_region():
    """A cosmetic setting must not be able to change what the board claims. If the light theme
    rebuilt the layout differently, the picture would jump every time the OS switched."""
    dark = frame()
    light = rebuild(dark, dark=False)
    assert shape(dark) == shape(light)
    assert [i.key for i in dark.legend] == [i.key for i in light.legend]
    # The themes really are different where it matters, and both stay readable.
    assert dark.styles["cache:brave"].fill[:3] != light.styles["cache:brave"].fill[:3]
    for style in light.styles.values():
        assert contrast_ratio(style.text, style.plate) >= AA_RATIO


def test_a_theme_change_does_not_turn_animations_back_on():
    calm = frame(snapshot=snap(some_avg10=60), animate=False)
    assert not calm.motion
    assert not rebuild(calm, dark=False).motion


def test_both_modes_describe_the_same_regions_with_the_same_numbers():
    """Simple mode is a translation, not a second measurement. If the two wordings ever carry
    different byte counts, the product's premise is gone, so this is checked as data."""
    f = frame()
    plain = legend_lines(f)
    tech = legend_lines(f, technical=True)
    assert len(plain) == len(tech) == len(f.legend)
    assert _sizes(plain) == _sizes(tech), "the two modes disagree about a figure"


def _sizes(lines):
    return [m for line in lines for m in re.findall(r"[\d.]+\s?(?:KiB|MiB|GiB|B)", line)]


def test_technical_mode_carries_the_letter_that_is_painted_on_the_region():
    """The letters are the only way a one-cell region can be found, so the list has to lead with
    the same letter the board drew -- and Simple mode has to leave it out rather than confuse."""
    f = frame()
    tech = legend_lines(f, technical=True)
    plain = legend_lines(f)
    for item, line in zip(f.legend, tech, strict=True):
        assert line.startswith(item.glyph.strip() or item.label)
    assert all(line.startswith(item.label) for item, line in zip(f.legend, plain, strict=True))


def test_a_bound_is_worded_as_a_bound_in_both_modes():
    rough = snap(apps=(AppUsage(app_id="brave", label="Brave", own=1 * GIB, exact=False),))
    f = frame(snapshot=rough)
    for lines in (legend_lines(f), legend_lines(f, technical=True)):
        row = next(line for line in lines if "Brave" in line)
        assert "up to" in row


def test_the_whole_legend_names_a_size_for_every_region():
    """A row without a number is a region the user cannot weigh, and the list is the accessible
    equivalent of the picture, so it has to carry the same information."""
    f = frame()
    for line in legend_lines(f):
        assert _sizes([line]), line


def test_the_mark_key_explains_every_mark_the_board_can_draw():
    """Written from the same constants :mod:`ramform.board` paints with, so the explanation
    cannot drift away from the picture the way a hand-typed legend does."""
    many = [AppUsage(app_id=f"app{i}", label=f"App {i}", own=(400 - i) * MIB,
                     borrowed=(200 - i) * MIB) for i in range(40)]
    few = [AppUsage(app_id="big", label="Big", own=100 * MIB, borrowed=10 * MIB)]
    drawn: set[str] = set()
    for apps in (many, few):
        drawn |= {r.glyph for r in plan(snap(apps=apps), 200).runs if r.glyph.strip()}
    assert {UNNAMED, OTHER, TMPFS, KERNEL, SYSTEM_CACHE} <= drawn, "the fixture stopped drawing them"

    key = mark_key()
    named = {g for g in drawn if not g.isalpha()} | {
        UNNAMED, OTHER, TMPFS, KERNEL, SYSTEM_CACHE, UNACCOUNTED, UNKNOWN}
    for mark in named:
        assert mark in key, f"{mark} is drawn but never explained"
    # The alphabet cannot be listed one letter at a time, so its rule is stated from the first.
    assert LETTERS[0] in key and LETTERS[0].lower() in key


def test_a_grid_too_coarse_for_a_region_names_it_anyway():
    """A small window makes each cell worth tens of megabytes, and a little app rounds away.

    Dropping it from the list too would leave the text alternative with holes exactly where the
    picture has them, which is the one place a screen reader has nothing else to go on.
    """
    f = frame(cols=2, rows=2)
    drawn = {b.key for b in f.layout.blocks}
    for item in f.legend:
        assert item.drawn == (item.key in drawn), item.key
    hidden = [i for i in f.legend if not i.drawn]
    assert hidden, "the fixture must actually be big enough to overflow a 2x2 grid"
    lines = legend_lines(f)
    tech = legend_lines(f, technical=True)
    for item in hidden:
        row = f.legend.index(item)
        assert "too small" in lines[row], lines[row]
        assert "zero cells" in tech[row], tech[row]
        assert item.label in lines[row]


def test_the_cells_still_tile_the_machine_at_every_grid_size():
    """Whatever gets rounded away, the painted cells add up to exactly MemTotal."""
    for cols, rows in ((2, 2), (4, 3), (9, 5), (24, 6), (48, 12)):
        f = frame(cols=cols, rows=rows)
        board = f.layout
        assert sum(b.span for b in board.blocks) == board.banks * board.cols * board.rows
        assert painted_bytes(f, f.snapshot.total) == f.snapshot.total


def test_a_region_keeps_its_color_when_the_grid_grows():
    """Widening the window adds cells; it must not repaint an application in another hue."""
    small = frame(cols=4, rows=3)
    big = frame(cols=24, rows=6)
    for item in small.legend:
        if item.app_id:
            assert small.styles[item.key].fill == big.styles[item.key].fill, item.key


def test_the_measured_rows_never_over_claim_the_machine():
    """Bounds may over-state; measurements must not.

    An application the sweep has not read yet contributes an upper bound, so the list can total
    more than MemTotal while it is still filling in. Rows backed by a real PSS measurement adding
    up to more than the machine would mean the board double counts -- the failure the whole layout
    exists to prevent -- so that half is asserted exactly, and is asserted to be labelled.
    """
    apps = [AppUsage(app_id=f"app{i}", label=f"App {i}", own=300 * MIB, borrowed=800 * MIB,
                     exact=i > 2) for i in range(10)]
    f = frame(snapshot=snap(apps=apps))
    assert any(not item.exact for item in f.legend), "the fixture stopped carrying bounds"
    assert sum(i.nbytes for i in f.legend if i.exact) <= f.snapshot.total
    lines = legend_lines(f)
    for item in f.legend:
        if not item.exact:
            assert "up to" in lines[f.legend.index(item)], item.key


def test_a_bound_that_permission_keeps_is_not_worded_as_work_in_progress():
    """"Not reached yet" and "not allowed to read" are different claims about the same bytes.

    Telling a user to wait for the second one is the quiet dishonesty this project exists to
    avoid, and on an ordinary desktop it applies to a third of the board: system daemons and
    every other login are owner-or-root only for as long as they live.
    """
    apps = (AppUsage(app_id="sshd", label="sshd", own=1 * GIB, borrowed=300 * MIB,
                     exact=False, foreign=True),)
    f = frame(snapshot=snap(apps=apps))
    rows = [i for i in f.legend if i.app_id == "sshd"]
    assert len(rows) >= 2, "an app holding cache should have both of its rows to word"
    assert all(i.foreign and not i.exact for i in rows)
    for lines in (legend_lines(f), legend_lines(f, technical=True)):
        for item in rows:
            line = lines[f.legend.index(item)]
            assert "up to" in line, line
            assert "another user" in line or "permission" in line, line
            assert "still measuring" not in line, line
            assert "not measured yet" not in line, line
    for item in rows:
        if not item.drawn:
            continue
        block = next(b for b in f.layout.blocks if b.key == item.key)
        assert "another user" in f.tooltip(block), item.key
        assert "still measuring" not in f.tooltip(block), item.key
