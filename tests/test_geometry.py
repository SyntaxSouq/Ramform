"""Geometry tests. The board's whole claim is that the drawn rectangles sum to the measured
bytes, so wrapping, striping and padding are proven here rather than looked at."""

from __future__ import annotations

import pytest
from test_board import GIB, MIB, snap

from ramform.board import BoardPlan, Run, plan
from ramform.model import AppUsage
from ramform.ui.geometry import (
    UNKNOWN_KEY,
    block_bytes,
    choose_grid,
    layout,
    quantum_bytes,
)

APPS = (
    AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=2 * GIB),
    AppUsage(app_id="qoder", label="Qoder", own=1200 * MIB),
    AppUsage(app_id="shell", label="gnome-shell", own=140 * MIB, borrowed=60 * MIB),
)


def make(cols: int, rows: int, banks: int = 1, apps=APPS):
    snapshot = snap(apps=list(apps))
    return snapshot, layout(plan(snapshot, cols * rows), cols=cols, rows=rows, banks=banks)


def test_every_bank_is_tiled_exactly():
    for cols, rows, banks in ((10, 4, 1), (12, 5, 2), (7, 3, 4), (96, 12, 2)):
        _, board = make(cols, rows, banks)
        for bank in range(banks):
            cells = sum(b.span for b in board.blocks if b.bank == bank)
            assert cells == cols * rows, f"{cols}x{rows}x{banks} bank {bank}"


def test_the_drawn_blocks_add_up_to_the_measured_total():
    snapshot, board = make(24, 6, 2)
    drawn = sum(block_bytes(b, snapshot.total, board) for b in board.blocks)
    # Rounding is at most one byte per cell; a real drift means the tiling is broken.
    assert abs(drawn - snapshot.total) <= board.total_cells


def test_a_run_longer_than_a_row_wraps_instead_of_disappearing():
    _, board = make(10, 6)
    longest = max(board.plan.runs, key=lambda r: r.cells)
    assert longest.cells > board.cols, "the fixture stopped exercising the wrap"
    pieces = [b for b in board.blocks if b.key == longest.key]
    assert len(pieces) > 1
    assert sum(p.span for p in pieces) == longest.cells
    assert [p.row for p in pieces] == sorted(p.row for p in pieces)
    # Every interior piece must reach the row end, or the wrap left a hole behind.
    for piece in pieces[:-1]:
        assert piece.col + piece.span == board.cols


def test_banks_draw_the_same_map_because_memory_is_striped():
    _, board = make(16, 5, 2)
    shape = [[(b.key, b.col, b.row, b.span) for b in board.blocks if b.bank == n] for n in (0, 1)]
    assert shape[0] == shape[1]


def test_a_short_plan_is_padded_with_a_named_region_not_blank_space():
    short = BoardPlan(
        width=12,
        runs=(Run("brave", "Brave", "A", 1 * GIB, 5, False, "brave"),),
        apps=(),
        letters={},
    )
    board = layout(short, cols=6, rows=2)
    pads = [b for b in board.blocks if b.key == UNKNOWN_KEY]
    assert sum(b.span for b in pads) == 7
    assert sum(b.span for b in board.blocks) == 12
    assert all(b.label for b in pads)  # "Not shown" must be hoverable, never invisible


def test_hit_testing_resolves_the_block_under_a_cell():
    _, board = make(12, 5)
    probe = board.blocks[3]
    assert board.block_at(probe.bank, probe.col, probe.row).key == probe.key
    if probe.span > 1:
        inside = probe.col + probe.span - 1
        assert board.block_at(probe.bank, inside, probe.row).key == probe.key
    # The cell just past the run belongs to whatever follows it, never back to the run.
    beyond = board.block_at(probe.bank, probe.col + probe.span, probe.row)
    assert beyond is None or beyond.key != probe.key


def test_app_blocks_keep_their_identity_for_tooltips_and_the_list():
    _, board = make(20, 6)
    brave = board.blocks_for("brave")
    assert brave and all(b.app_id == "brave" for b in brave)
    # Own and borrowed are separate blocks of the same app: that is the whole encoding.
    assert {b.is_temporary for b in brave} == {True, False}
    assert any(b.is_system for b in board.blocks)  # kernel and free belong to no app


@pytest.mark.parametrize(("cols", "rows"), [(1, 1), (8, 2), (31, 13)])
def test_layout_rejects_a_plan_that_does_not_fit_the_grid(cols, rows):
    mismatched = plan(snap(apps=[]), cols * rows + 3)
    with pytest.raises(ValueError, match="grid holds"):
        layout(mismatched, cols=cols, rows=rows)


def test_the_grid_sizer_grows_with_the_window_and_stays_in_bounds():
    narrow = choose_grid(220, 200, banks=2)
    wide = choose_grid(1600, 900, banks=2)
    assert narrow[0] <= wide[0] and narrow[1] <= wide[1]
    assert wide[0] <= 96
    assert choose_grid(1, 1, banks=2)[0] >= 8  # a 1 px widget still draws a usable board
    assert choose_grid(4000, 4000)[0] <= 96


def test_the_quantum_is_the_total_divided_by_the_drawn_cells():
    snapshot, board = make(20, 6, 2)
    assert quantum_bytes(snapshot.total, board) == pytest.approx(
        snapshot.total / board.total_cells
    )


def test_zero_sized_grids_are_refused_rather_than_dividing_by_zero():
    _, board = make(6, 2)
    with pytest.raises(ValueError, match="cols, rows and banks"):
        layout(board.plan, cols=0, rows=2)
    assert quantum_bytes(0, board) == 0.0
    assert block_bytes(board.blocks[0], 0, board) == 0


def test_a_run_that_wraps_across_rows_is_lettered_once_per_bank():
    """A region is one thing, so it gets one letter. Repeating it on every row turned a large
    cache into wallpaper instead of a named area."""
    _, board = make(10, 6, 2)
    longest = max(board.plan.runs, key=lambda r: r.cells)
    pieces = [b for b in board.blocks if b.key == longest.key]
    assert len(pieces) > 2, "the fixture stopped exercising the wrap"
    assert sum(1 for b in pieces if b.show_label) == len({b.bank for b in pieces})


def test_every_region_still_carries_a_letter_somewhere():
    _, board = make(12, 5, 2)
    for key in {b.key for b in board.blocks}:
        pieces = [b for b in board.blocks if b.key == key]
        assert any(b.show_label for b in pieces), key
