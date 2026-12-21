"""Snapshot -> frame: the last Qt-free decision point before painting.

This module owns the question "what exactly gets drawn", which is the question that can
produce a lying picture. Keeping it as a plain function over plain data means the answer can
be asserted without a display, a window or a theme:

* the cells drawn tile the machine exactly, so the sum of painted bytes *is* MemTotal;
* the hues are assigned before painting, from app ids only, so a repaint cannot be caused by
  another app growing;
* the legend is derived from the runs the board was given, so it can never invent a region
  that is not on the board. The reverse is allowed and handled: at a small window a cell is
  worth tens of megabytes, a region can round to zero cells, and the list still names it --
  a text alternative that loses rows when the window does is not an alternative.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ramform.board import (
    KERNEL,
    LETTERS,
    OTHER,
    SYSTEM_CACHE,
    TMPFS,
    UNACCOUNTED,
    UNKNOWN,
    UNNAMED,
    Run,
    plan,
)
from ramform.model import AppUsage, Snapshot, human
from ramform.ui.geometry import Block, BoardLayout, bank_bytes, layout
from ramform.ui.palette import Style, assign_hues, style_for

# Only these bands make the borrowed regions shimmer. Motion is a signal that the machine is
# reclaiming right now; animating a calm board would be decoration that costs CPU.
LIVE_PRESSURE = frozenset({"strained", "thrashing"})


@dataclass(frozen=True)
class LegendItem:
    """One row of the list beside the board. Text lives here, formatting lives in the window."""

    key: str
    label: str
    glyph: str
    nbytes: int
    is_temporary: bool
    app_id: str | None = None
    exact: bool = True
    foreign: bool = False
    drawn: bool = True
    pss_denied: bool = False

    @property
    def permission_bounded(self) -> bool:
        return self.foreign or self.pss_denied

    @property
    def is_system(self) -> bool:
        return self.app_id is None


@dataclass(frozen=True)
class Frame:
    """Everything one paint needs, already decided."""

    layout: BoardLayout
    styles: dict[str, Style]
    legend: tuple[LegendItem, ...]
    motion: bool
    snapshot: Snapshot
    bytes_by_key: dict[str, int] = field(default_factory=dict)
    animate: bool = True  # the user's preference, kept so a theme change does not reset it

    @property
    def total_drawn(self) -> int:
        return sum(self.bytes_by_key.values())

    def style_of(self, key: str) -> Style | None:
        return self.styles.get(key)

    def tooltip(self, block: Block) -> str:
        """Name a region in the same words :mod:`ramform.voice` would use.

        An unmeasured app's size is an upper bound, and the tooltip has to say so; a board
        that reports "953 MiB" for a figure it only bounded is the exact dishonesty this
        project exists to avoid. The reason travels with the number, because two bounds mean
        different things to the reader: one the sweep will refine, one it is not allowed to.
        """
        item = next((i for i in self.legend if i.key == block.key), None)
        drawn = self.bytes_by_key.get(block.key, 0)
        if item is None or item.exact:
            size = human(drawn)
        else:
            size = f"up to {human(drawn)} ({_why_bound(item, technical=False)})"
        note = f" · {TMPFS_NOTE}" if block.key == "tmpfs" else ""
        return f"{block.label} · {size}{note}"


def build_frame(
    snapshot: Snapshot,
    *,
    cols: int,
    rows: int,
    banks: int = 2,
    dark: bool = True,
    animate: bool = True,
) -> Frame:
    """Lay out ``cols x rows`` cells per bank for one snapshot.

    ``banks`` repeats the *same* proportional map on every module rather than splitting apps
    between them, because striping is what the hardware actually does (SPEC §8).
    """
    board_plan = plan(snapshot, width=cols * rows)
    geom = layout(board_plan, cols=cols, rows=rows, banks=banks)

    # Hues come from the runs rather than the blocks: a region too small for a cell still gets
    # the color its list row will show, so widening the window cannot recolor an application.
    hues = assign_hues([run.app_id for run in board_plan.runs if run.app_id])
    styles: dict[str, Style] = {}
    for run in board_plan.runs:
        if run.key not in styles and run.nbytes:
            styles[run.key] = style_for(
                run.key,
                run.label,
                app_id=run.app_id,
                is_temporary=run.is_temporary,
                dark=dark,
                hues=hues,
            )

    # Bytes are counted once per run, not once per bank: two banks draw the same map, so
    # summing over blocks would report the machine twice.
    bytes_by_key = {run.key: run.nbytes for run in board_plan.runs}
    items = []
    for run in board_plan.runs:
        if not run.nbytes:
            continue
        app = _owner(snapshot, run)
        items.append(
            LegendItem(
                key=run.key,
                label=run.label,
                glyph=run.glyph,
                nbytes=run.nbytes,
                is_temporary=run.is_temporary,
                app_id=run.app_id,
                exact=app.exact if app else True,
                foreign=app.foreign if app else False,
                drawn=bool(run.cells),
                pss_denied=app.pss_denied if app else False,
            )
        )
    legend = tuple(sorted(items, key=lambda item: item.nbytes, reverse=True))

    return Frame(
        layout=geom,
        styles=styles,
        legend=legend,
        motion=animate and snapshot.pressure.health in LIVE_PRESSURE,
        snapshot=snapshot,
        bytes_by_key=bytes_by_key,
        animate=animate,
    )


def rebuild(frame: Frame, *, dark: bool) -> Frame:
    """Recolor an existing frame for another theme, changing nothing about the picture.

    Going through the same builder rather than swapping palette fields is the point: a theme
    switch that moved, merged or dropped a region would be a bug in the cosmetic setting.
    """
    return build_frame(
        frame.snapshot,
        cols=frame.layout.cols,
        rows=frame.layout.rows,
        banks=frame.layout.banks,
        dark=dark,
        animate=frame.animate,
    )


def _owner(snapshot: Snapshot, run: Run) -> AppUsage | None:
    """The application a run was carved from, or None for a system region.

    Both honesty flags live on the app rather than the run: several runs (own memory, cache,
    tmpfs) inherit one measurement status, so a region cannot claim to be settled while the
    process it came from is only bounded.
    """
    if run.app_id is None:
        return None
    return next((app for app in snapshot.apps if app.app_id == run.app_id), None)


def block_of(frame: Frame, bank: int, col: int, row: int) -> Block | None:
    """Convenience for hit-testing without the widget, used by the tests."""
    return frame.layout.block_at(bank, col, row)


def painted_bytes(frame: Frame, total: int | None = None) -> int:
    """Sum of every block's byte share, which equals the snapshot total exactly."""
    snapshot = frame.snapshot
    return sum(nbytes for _, nbytes in bank_bytes(frame.layout, total or snapshot.total))


TEMPORARY_NOTE = "comes back when you need it"
TEMPORARY_TECH = "reclaimable"
TMPFS_NOTE = "kept in RAM; may need to move to swap"
TMPFS_TECH = "reclaimable via swap, not by dropping file cache"
BOUND_NOTE = "still measuring"
BOUND_TECH = "not measured yet"
FOREIGN_NOTE = "another user's process"
FOREIGN_TECH = "the owner's permission is needed to split it"
UNDRAWN_NOTE = "too small to show at this size"
UNDRAWN_TECH = "rounded to zero cells at this grid size"


def _why_bound(item: LegendItem, *, technical: bool) -> str:
    """Why a row is only an upper bound -- the two answers are not interchangeable.

    "Still measuring" is a promise about the next second; a process owned by somebody else is
    a permission gap that lasts as long as the process does. Deriving both from the same
    constants is what keeps the tooltip, the list and the voice layer from promising different
    futures for the same bytes.
    """
    if item.foreign:
        return FOREIGN_TECH if technical else FOREIGN_NOTE
    if item.pss_denied:
        return "PSS access denied"
    return BOUND_TECH if technical else BOUND_NOTE


def mark_key() -> str:
    """How to read the marks, written from the constants that draw them.

    Deriving the sentence instead of typing it again is the point: when a mark changes in
    :mod:`ramform.board`, the explanation changes with it rather than quietly lying.
    """
    first = LETTERS[0]
    return (
        f"marks: a letter is one program's own memory, biggest first ({first}), and the same "
        f"letter in lower case ({first.lower()}) is that program's spare copies · {UNNAMED} named in "
        f"the list, too small for a letter · {OTHER} processes never measured apart · "
        f"{TMPFS} files kept only in RAM · {KERNEL} the kernel itself · "
        f"{SYSTEM_CACHE} cache with no owner · {UNACCOUNTED} bytes the counters did not place · "
        f"{UNKNOWN} not shown"
    )


def legend_lines(frame: Frame, *, technical: bool = False) -> list[str]:
    """The board as sentences, for the list beside it and for a screen reader.

    Simple mode writes what a borrowed region *does* for you; Technical writes the mechanism.
    Both come from the same legend, so the two modes cannot disagree about a number, and a
    region the sweep has not measured yet is still worded as a bound.
    """
    lines = []
    for item in frame.legend:
        size = human(item.nbytes) if item.exact else f"up to {human(item.nbytes)}"
        if not item.exact and item.permission_bounded:
            # Traveling with the number rather than in the note slot: a borrowed row's note
            # ("reclaimable") is the part the user acts on, and it would be crowded out by a
            # permission gap that says nothing about what the memory costs to give back.
            size += f" ({_why_bound(item, technical=technical)})"
        glyph = item.glyph.strip()
        name = f"{glyph}  {item.label}" if technical and glyph else item.label
        if not item.drawn:
            # Said out loud, because a row with no letter and no block is otherwise a riddle.
            note = UNDRAWN_TECH if technical else UNDRAWN_NOTE
        elif item.key == "tmpfs":
            note = TMPFS_TECH if technical else TMPFS_NOTE
        elif item.is_temporary:
            note = TEMPORARY_TECH if technical else TEMPORARY_NOTE
        elif not item.exact and not item.permission_bounded:
            note = _why_bound(item, technical=technical)
        else:
            note = ""
        lines.append(f"{name}: {size}" + (f" — {note}" if note else ""))
    return lines
