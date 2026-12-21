"""Widget tests, run offscreen.

These do not screenshot-and-compare, which would be a test that breaks on every font change.
They ask the questions the picture actually has to answer: is each region's color really on
screen, does the hit area match what was drawn, does a still board stay bit-identical, and can
a person who cannot see the hue still tell real memory from borrowed memory.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import replace

# Set before PySide6 is imported: the widget has to be painted somewhere, and "somewhere" must
# not be the developer's actual screen.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import QApplication
from test_frame import GIB, MIB, snap

from ramform.model import AppUsage
from ramform.ui.board_view import MODULE_DARK, PSS_PULSE_MS, UPDATE_FADE_MS, BoardWidget
from ramform.ui.frame import build_frame

pytestmark = pytest.mark.gui


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def make_frame(**kwargs):
    kwargs.setdefault("cols", 26)
    kwargs.setdefault("rows", 7)
    kwargs.setdefault("banks", 2)
    return build_frame(kwargs.pop("snapshot", snap()), **kwargs)


def board(_qapp, frame=None, *, size=(860, 300), dark=True):
    widget = BoardWidget()
    widget.set_dark(dark)
    widget.set_frame(frame if frame is not None else make_frame())
    widget.resize(*size)
    widget.show()
    return widget


def colors_in(image, rect, step=2):
    x0, x1 = int(rect.left()) + 2, int(rect.right()) - 2
    y0, y1 = int(rect.top()) + 2, int(rect.bottom()) - 2
    for y in range(y0, y1, step):
        for x in range(x0, x1, step):
            if 0 <= x < image.width() and 0 <= y < image.height():
                yield image.pixelColor(x, y)


def distinct(image, rect):
    return {c.rgb() for c in colors_in(image, rect)}


def gray_levels(image, rect):
    return sorted({(3 * c.red() + 6 * c.green() + c.blue()) // 10 for c in colors_in(image, rect)})


def squared(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b, strict=True))


def chroma(rgb):
    """A color with its brightness divided out, so a darkened fill is still recognizable."""
    total = sum(rgb) or 1
    return tuple(c / total for c in rgb)


def dominant(image, rect):
    counts = Counter(c.rgb() for c in colors_in(image, rect))
    rgb = counts.most_common(1)[0][0]
    return (rgb >> 16 & 255, rgb >> 8 & 255, rgb & 255)


def move_to(point):
    return QMouseEvent(
        QEvent.Type.MouseMove, QPointF(*point), QPointF(*point),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )


def test_the_board_paints_a_picture_rather_than_a_blank(qapp):
    widget = board(qapp)
    image = widget.grab().toImage()
    assert len({c.rgb() for c in colors_in(image, widget.rect(), step=6)}) > 12


def test_every_region_shows_its_assigned_color_where_it_is_drawn(qapp):
    """A region big enough to identify by hue has to reach the screen in its own family.

    Exact pixel equality would fail on purpose for a borrowed region: it is drawn
    semi-transparent over the module, so what arrives is a blend. Brightness is divided out and
    the family is what gets compared, because that is the property a user reads.
    """
    frame = make_frame()
    widget = board(qapp, frame)
    image = widget.grab().toImage()
    families = {chroma(tuple(s.fill[:3])) for s in frame.styles.values()}
    for block in frame.layout.blocks:
        if block.key == "free" or block.span < 2:
            continue
        got = chroma(dominant(image, widget.rect_of(block)))
        wanted = chroma(tuple(frame.styles[block.key].fill[:3]))
        assert min(families, key=lambda c: squared(c, got)) == wanted, f"{block.key} reads wrong"


def test_a_region_too_small_to_show_its_color_is_still_not_left_blank(qapp):
    """One cell cannot be recognized by hue at any honest font size, which is why the board
    letters every region: a single-cell app must still arrive with its chip drawn."""
    frame = make_frame()
    widget = board(qapp, frame)
    image = widget.grab().toImage()
    tiny = [b for b in frame.layout.blocks if b.span == 1 and b.glyph.strip()]
    assert tiny, "the fixture stopped exercising one-cell regions"
    for block in tiny:
        style = frame.styles[block.key]
        seen = {c.rgb() for c in colors_in(image, widget.rect_of(block), step=1)}
        assert QColor(*style.plate).rgb() in seen or QColor(*style.fill[:3]).rgb() in seen, (
            f"{block.key} is an unlabelled speck"
        )


def test_a_region_answers_to_the_pointer_exactly_where_it_is_drawn(qapp):
    frame = make_frame()
    widget = board(qapp, frame)
    for block in frame.layout.blocks:
        center = widget.rect_of(block).center()
        assert widget.block_at(center) is block, f"{block.key} missed at its own center"
    assert widget.block_at(QPointF(-40, -40)) is None
    assert widget.block_at(QPointF(widget.width() + 50, widget.height() + 50)) is None


def test_touching_a_module_reports_it_and_leaving_reports_nothing(qapp):
    widget = board(qapp)
    seen = []
    widget.hovered.connect(seen.append)
    block = widget.board().blocks[3]
    center = widget.rect_of(block).center()
    widget.mouseMoveEvent(move_to((center.x(), center.y())))
    assert seen and seen[-1] is block
    assert widget.tooltip_for(block)
    widget.leaveEvent(QEvent(QEvent.Type.Leave))
    assert seen[-1] is None


def test_clicking_a_region_names_the_application_it_belongs_to(qapp):
    widget = board(qapp)
    clicked = []
    widget.clicked.connect(clicked.append)
    app_block = next(b for b in widget.board().blocks if b.app_id)
    center = widget.rect_of(app_block).center()
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(center), QPointF(center),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    assert clicked == [app_block.app_id]


def test_free_memory_is_drawn_as_empty_socket_not_as_a_region_of_a_color(qapp):
    frame = make_frame()
    widget = board(qapp, frame)
    image = widget.grab().toImage()
    free = next(b for b in frame.layout.blocks if b.key == "free")
    rect = widget.rect_of(free).adjusted(0, 0, -6, 0)  # avoid the neighbour's edge
    shades = gray_levels(image, rect)
    shell = sum(MODULE_DARK) // 3
    assert max(shades) - min(shades) < 60, "free memory is being painted as a colored block"
    assert any(abs(g - shell) < 12 for g in shades)


def test_borrowed_memory_is_still_distinguishable_once_color_is_taken_away(qapp):
    """SPEC §8: texture carries `temporary`. This renders the board, throws the hue away and
    asks whether the two regions still differ — the check a color claim actually needs."""
    frame = make_frame()
    widget = board(qapp, frame)
    image = widget.grab().toImage()
    own = next(b for b in frame.layout.blocks if b.app_id and not b.is_temporary and b.span >= 2)
    borrowed = next(b for b in frame.layout.blocks if b.is_temporary and b.span >= 2)
    own_levels = gray_levels(image, widget.rect_of(own))
    borrowed_levels = gray_levels(image, widget.rect_of(borrowed))
    assert len(borrowed_levels) >= 3, "the hatched region arrived on screen flat"
    assert abs(sum(own_levels) / len(own_levels) - sum(borrowed_levels) / len(borrowed_levels)) > 6


def test_a_still_board_is_bit_identical_between_frames(qapp):
    """Motion is only allowed to shimmer a texture. If a frame with animations off changed at
    all, the board would be drawing memory that the snapshot did not measure."""
    widget = board(qapp, make_frame(snapshot=snap(some_avg10=0.4)))
    assert not widget.wants_motion
    first = widget.grab().toImage()
    widget.advance(0.37)
    widget.advance(0.71)
    assert first == widget.grab().toImage()


def test_the_update_fade_never_paints_the_old_geometry(qapp):
    previous = make_frame()
    current = make_frame(snapshot=snap(apps=(AppUsage(app_id="brave", label="Brave", own=2 * GIB),)))
    widget = board(qapp, previous)
    widget.set_frame(current)
    assert widget._fade.state() == widget._fade.State.Running
    fresh = next(b for b in widget._changed if b.app_id == "brave")
    assert widget.board() is current.layout
    assert widget.block_at(widget.rect_of(fresh).center()) is fresh
    assert widget.tooltip_for(fresh) == current.tooltip(fresh)
    start = widget.grab().toImage()
    widget._fade.setCurrentTime(UPDATE_FADE_MS // 2)
    assert 0 < widget._glow < 1
    assert widget.grab().toImage() != start
    widget._fade.setCurrentTime(UPDATE_FADE_MS)
    assert widget._glow == 0
    assert widget.grab().toImage() == board(qapp, current).grab().toImage()


def test_disabling_motion_cancels_the_fade_and_keeps_the_new_frame(qapp):
    previous = make_frame()
    snapshot = snap(apps=(AppUsage(app_id="brave", label="Brave", own=2 * GIB),))
    widget = board(qapp, previous)
    widget.set_frame(make_frame(snapshot=snapshot))
    assert widget._glow == 1
    reduced = make_frame(snapshot=snapshot, animate=False)
    widget.set_frame(reduced)
    assert widget._glow == 0 and not widget.wants_motion and not widget._changed
    assert widget.board() is reduced.layout


def test_the_pss_pulse_only_marks_the_transition_from_bound_to_measured(qapp):
    pending = AppUsage("brave", "Brave", GIB, exact=False)
    first = replace(snap(apps=(pending,)), platform="linux")
    second = replace(first, apps=(replace(pending, exact=True),))
    widget = board(qapp, make_frame(snapshot=first))
    assert not widget._pss_apps
    widget.set_frame(make_frame(snapshot=second))
    assert widget._pss_apps == {"brave"}
    widget._pulse.setCurrentTime(PSS_PULSE_MS // 2)
    widget.set_frame(make_frame(snapshot=replace(second, ts=2)))
    assert widget._pulse.currentTime() == PSS_PULSE_MS // 2
    widget._pulse.setCurrentTime(PSS_PULSE_MS)
    assert not widget._pss_apps
    widget.set_frame(make_frame(snapshot=replace(second, ts=3)))
    assert not widget._pss_apps
    widget.set_frame(make_frame(snapshot=first, animate=False))
    widget.set_frame(make_frame(snapshot=second, animate=False))
    assert not widget._pss_apps


def test_under_pressure_the_texture_moves_but_the_numbers_do_not(qapp):
    frame = make_frame(snapshot=snap(some_avg10=60))
    widget = board(qapp, frame)
    assert widget.wants_motion
    before = widget.grab().toImage()
    widget.advance(0.5)
    after = widget.grab().toImage()
    assert before != after
    assert widget.board().blocks == frame.layout.blocks


def test_selecting_an_app_fades_the_others_without_recoloring_them(qapp):
    frame = make_frame()
    widget = board(qapp, frame)
    other = next(b for b in frame.layout.blocks if b.app_id and b.app_id != "brave")
    key = QColor(*frame.styles[other.key].fill[:3]).rgb()

    def count():
        image = widget.grab().toImage()
        return sum(1 for c in colors_in(image, widget.rect_of(other)) if c.rgb() == key)

    plain = count()
    widget.set_selected("brave")
    faded = count()
    assert plain > 0 and faded < plain


def test_an_unmeasured_app_is_described_as_an_upper_bound(qapp):
    rough = snap(apps=(AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=400 * MIB,
                                exact=False),))
    frame = make_frame(snapshot=rough)
    widget = board(qapp, frame)
    block = next(b for b in frame.layout.blocks if b.key == "brave")
    assert "up to" in widget.tooltip_for(block)
    assert "still measuring" in widget.tooltip_for(block)


def test_a_board_with_no_data_says_so_instead_of_showing_an_empty_room(qapp):
    widget = board(qapp)
    widget.set_frame(None)
    image = widget.grab().toImage()
    assert len({c.rgb() for c in colors_in(image, widget.rect(), step=8)}) > 1
    assert widget.tooltip_for(widget.board().blocks[0] if widget.board() else None) == ""


def test_the_widget_carries_an_accessible_description_for_a_screen_reader(qapp):
    widget = board(qapp)
    assert widget.accessibleName() == "Memory board"
    assert "hatched" in widget.accessibleDescription()


def test_the_modules_fill_the_board_instead_of_leaving_a_dead_band(qapp):
    """The grid has to be sized with the same margins the painter uses. When it was not, the
    modules occupied 60% of the widget and the rest was an empty band no test on data could see.

    Square cells cannot land exactly on every edge, so the claim is bounded by a cell rather
    than by zero: a row's worth of slack is a dead band, a sliver is arithmetic.
    """
    widget = board(qapp, size=(640, 480))
    cols, rows = widget.grid(2)
    widget.set_frame(build_frame(snap(), cols=cols, rows=rows, banks=2))
    rects = [widget.module_rect(bank) for bank in range(2)]
    cell = widget.cell_px()
    inner_w = widget.width() - 2 * widget.gutter()
    inner_h = widget.height() - 2 * widget.gutter()
    assert max(r.right() for r in rects) - min(r.left() for r in rects) >= inner_w - 2 * cell
    assert max(r.bottom() for r in rects) - min(r.top() for r in rects) >= inner_h - cell
