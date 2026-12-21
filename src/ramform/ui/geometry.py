"""Board geometry: runs to rectangles, with no Qt anywhere.

Painting a rectangle is the trivial part. Deciding *which* rectangle goes *where* is the
part that can make the picture lie, so it lives here as pure data and is tested like the
model is: exact totals, wrapping, hit-testing, degenerate input.

Two decisions from SPEC.md §8 shape this module:

* **The map is striped, not segmented.** On a dual-channel machine an application's pages
  are spread across both physical modules, so drawing each app as a run confined to one
  stick would be fiction. Every bank therefore shows the *same* proportional map, holding
  ``1 / banks`` of physical RAM.
* **Cells are the currency, bytes are the label.** A block carries a whole-cell count, and
  the byte figure is derived from it, so the sum of the drawn blocks always equals what the
  snapshot measured rather than drifting with per-block rounding.
"""

from __future__ import annotations

from dataclasses import dataclass

from ramform.board import UNKNOWN, BoardPlan, Run, allocate

# A plan whose runs do not add up to the cell budget is a layout bug, but the board still
# has to tile: the shortfall becomes a named region instead of invisible blank space.
UNKNOWN_KEY = "unknown"


@dataclass(frozen=True)
class Block:
    """One rectangle of one run inside one bank, in cell units."""

    key: str
    label: str
    glyph: str
    app_id: str | None
    is_temporary: bool
    bank: int
    col: int
    row: int
    span: int  # cells along the row; wrapping a run across rows yields several blocks
    show_label: bool = True

    @property
    def is_system(self) -> bool:
        return self.app_id is None


@dataclass(frozen=True)
class BoardLayout:
    banks: int
    cols: int
    rows: int
    blocks: tuple[Block, ...]
    plan: BoardPlan

    @property
    def cells_per_bank(self) -> int:
        return self.cols * self.rows

    @property
    def total_cells(self) -> int:
        return self.banks * self.cells_per_bank

    def blocks_for(self, app_id: str) -> tuple[Block, ...]:
        return tuple(b for b in self.blocks if b.app_id == app_id)

    def cells_of(self, predicate) -> int:
        """Cell count of the matching blocks. Used by the tests to prove the tiling."""
        return sum(b.span for b in self.blocks if predicate(b))

    def block_at(self, bank: int, col: int, row: int) -> Block | None:
        for b in self.blocks:
            if b.bank == bank and b.row == row and b.col <= col < b.col + b.span:
                return b
        return None


def choose_grid(
    width_px: float,
    height_px: float,
    *,
    banks: int = 2,
    cell_px: float = 14.0,
    gutter_px: float = 18.0,
    chrome_px: float = 0.0,
    min_cols: int = 8,
    max_cols: int = 96,
) -> tuple[int, int]:
    """Pick ``cols x rows`` per bank for the available pixels.

    Cells stay square-ish because a stretched cell reads as more memory than it is. The gutter
    and chrome are the painter's own numbers, and they have to be: a grid sized with different
    margins than the widget uses leaves a band of the window undrawn, which is exactly what this
    visualization is not supposed to do.
    """
    usable_w = max(width_px - gutter_px * (banks + 1), cell_px * min_cols * banks)
    usable_h = max(height_px - gutter_px * 2 - chrome_px, cell_px * 2)
    cols = int(usable_w / (cell_px * banks))
    cols = max(min_cols, min(cols, max_cols))
    rows = max(2, int(usable_h / cell_px))
    return cols, rows


def _runs_to_blocks(runs: tuple[Run, ...], cols: int, bank: int) -> tuple[list[Block], int]:
    """Wrap a run list into a grid ``cols`` wide, splitting runs at row ends.

    The row count is not a parameter: the caller has already promised that the plan's cells
    fit the grid, so wrapping by ``cols`` cannot overflow it.
    """
    blocks: list[Block] = []
    cursor = 0  # cells consumed so far, across the whole bank
    for run in runs:
        remaining = run.cells
        piece = 0
        while remaining > 0:
            col = cursor % cols
            room = cols - col
            span = min(room, remaining)
            blocks.append(
                Block(
                    key=run.key,
                    label=run.label,
                    glyph=run.glyph,
                    app_id=run.app_id,
                    is_temporary=run.is_temporary,
                    bank=bank,
                    col=col,
                    row=cursor // cols,
                    span=span,
                    # A region is one thing, so it gets one letter. Repeating it on every row
                    # turned a large cache into wallpaper, which is the opposite of the point.
                    show_label=piece == 0,
                )
            )
            cursor += span
            remaining -= span
            piece += 1
    return blocks, cursor


def layout(plan: BoardPlan, *, cols: int, rows: int, banks: int = 1) -> BoardLayout:
    """Turn a :class:`BoardPlan` into the rectangles one frame draws.

    ``plan.width`` must equal ``cols * rows``; the caller sizes the plan to the grid rather
    than the other way round, because the plan is where bytes become cells and that division
    must happen once.
    """
    if cols < 1 or rows < 1 or banks < 1:
        raise ValueError(f"needs cols, rows and banks >= 1, got {cols}x{rows}x{banks}")
    cells_per_bank = cols * rows
    if plan.width != cells_per_bank:
        raise ValueError(
            f"plan was laid out for {plan.width} cells but the grid holds {cells_per_bank}"
        )

    blocks: list[Block] = []
    for bank in range(banks):
        bank_blocks, used = _runs_to_blocks(plan.runs, cols, bank)
        blocks.extend(bank_blocks)
        # The plan normally tiles exactly; a degenerate snapshot can come up short, and a
        # silent gap would be the most misleading region on the board.
        if used < cells_per_bank:
            blocks.append(
                Block(
                    key=UNKNOWN_KEY,
                    label="Not shown",
                    glyph=UNKNOWN,
                    app_id=None,
                    is_temporary=False,
                    bank=bank,
                    col=used % cols,
                    row=used // cols,
                    span=cells_per_bank - used,
                )
            )
    return BoardLayout(banks=banks, cols=cols, rows=rows, blocks=tuple(blocks), plan=plan)


def quantum_bytes(total_bytes: int, board: BoardLayout) -> float:
    """Bytes represented by one cell, across all banks (§8's stated quantum)."""
    cells = board.total_cells
    return (total_bytes / cells) if cells else 0.0


def block_bytes(block: Block, total_bytes: int, board: BoardLayout) -> int:
    """Bytes covered by one block, derived from cells so the pieces stay comparable.

    Every bank draws the same map and holds ``1 / banks`` of physical RAM, so a block's share
    of the machine is its cell count over the cell count of *all* banks. This rounds
    independently per block, so summing it can drift by a byte each; use :func:`bank_bytes`
    where the total has to be exact.
    """
    if board.total_cells <= 0:
        return 0
    return int(round(block.span * total_bytes / board.total_cells))


def bank_bytes(board: BoardLayout, total_bytes: int) -> tuple[tuple[Block, int], ...]:
    """The machine's bytes apportioned across the drawn blocks, summing to *exactly* total.

    The board's whole claim is that it tiles physical RAM, so the numbers printed on it must
    tile too. Largest-remainder apportionment by cell count keeps each block within one cell
    of its true size while guaranteeing the sum, which per-block rounding cannot promise.
    """
    return tuple(zip(board.blocks, allocate([b.span for b in board.blocks], total_bytes),
                     strict=True))
