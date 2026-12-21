"""Window tests, offscreen.

What is being proven here is not that Qt works, but that the two promises the interface makes
hold together: the picture and the sentences are the same measurement, the list is a real
alternative to the board for someone who cannot use it, and a collector that fails leaves a
usable window rather than a blank one.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from test_frame import GIB, MIB, snap

from ramform.model import AppUsage, Cap, MemoryInventory, MemorySlot
from ramform.voice import headline

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QSize, Qt, QUrl, Slot  # noqa: E402
from PySide6.QtGui import QAccessible, QDesktopServices, QImage, QMouseEvent  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel  # noqa: E402

from ramform.ui.main_window import REGION_ROLE, MainWindow  # noqa: E402

pytestmark = pytest.mark.gui

SETTLE_MS = 700


class FakeSource:
    """Stands in for a platform adapter, including the part where it stops working."""

    name = "fake"
    capabilities = frozenset({Cap.PER_APP_TEMPORARY, Cap.PSI})

    def __init__(self, *, snapshots=None, fail_after=None, cost=True):
        self._queue = list(snapshots or [])
        self._last = None
        self._fail_after = fail_after
        self.calls = 0
        self.primed = False
        self.work = _Work() if cost else None

    def prime(self, timeout_s: float = 10.0) -> None:  # noqa: ARG002 - adapter signature
        self.primed = True

    def capture(self):
        self.calls += 1
        if self._fail_after is not None and self.calls > self._fail_after:
            raise RuntimeError("proc tree vanished")
        if self._queue:
            self._last = self._queue.pop(0)
        return self._last if self._last is not None else snap()


class _Work:
    total_ms = 13.2
    swept = 31
    queued = 4


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def open_window(_qapp, source=None, **kwargs):
    window = MainWindow(source or FakeSource(), interval=0.05, **kwargs)
    window.show()
    QTest.qWait(SETTLE_MS)
    return window


def sizes(text):
    return re.findall(r"[\d.]+\s?(?:KiB|MiB|GiB|B)", text)


def test_public_and_packaged_logos_match():
    assets = Path(__file__).resolve().parents[1] / "assets"
    svg = QSvgRenderer(str(assets / "logo.svg"))
    assert svg.isValid() and svg.viewBox().size() == QSize(512, 512)

    png = (assets / "logo.png").read_bytes()
    assert png == files("ramform.ui").joinpath("logo.png").read_bytes()
    image = QImage.fromData(png, "PNG")
    assert image.size() == QSize(512, 512)
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(256, 202).alpha() == 255


@pytest.mark.parametrize("dark", [True, False])
def test_about_opens_from_help_and_dispatches_the_developer_link(qapp, dark):
    class Handler(QObject):
        urls: list[str] = []

        @Slot(QUrl)
        def capture(self, url):
            self.urls.append(url.toString())

    window = MainWindow(FakeSource())
    handler = Handler()
    QDesktopServices.setUrlHandler("https", handler, "capture")
    try:
        window.set_theme(dark)
        window.show()
        icon = window.windowIcon().pixmap(128, 128)
        assert icon.size() == QSize(128, 128)
        help_menu = next(action.menu() for action in window.menuBar().actions() if action.text() == "Help")
        next(action for action in help_menu.actions() if action.text() == "About ramform").trigger()
        qapp.processEvents()
        dialog = window.findChild(QDialog, "aboutDialog")
        assert dialog.isVisible()
        assert dialog.windowTitle() == "About ramform"
        assert not dialog.findChild(QLabel, "aboutMark").pixmap().isNull()
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        assert "Real-time RAM visualizer — your memory as a board of RAM" in labels
        assert "Developed by SyntaxSouq" in labels
        link = dialog.findChild(QLabel, "developerLink")
        assert link.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        assert not handler.urls, "opening About must not open the browser"
        QTest.mouseClick(link, Qt.MouseButton.LeftButton, pos=QPoint(10, link.height() // 2))
        assert handler.urls == ["https://github.com/SyntaxSouq"]
        close = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        QTest.mouseClick(close, Qt.MouseButton.LeftButton)
        assert not dialog.isVisible()
        assert window.isVisible()
    finally:
        QDesktopServices.unsetUrlHandler("https")
        window.close()


def test_the_window_fills_in_from_the_collector_thread(qapp):
    source = FakeSource()
    window = open_window(qapp, source)
    try:
        assert source.primed, "the board opened before the slow read was scheduled off the UI"
        assert source.calls > 0
        assert window.frame is not None
        assert window.legend.count() == len(window.frame.legend)
        assert window.frame.layout.blocks
    finally:
        window.close()


def test_the_headline_is_the_same_sentence_the_cli_prints(qapp):
    """Simple mode must not be a second implementation of 'what does this mean'."""
    window = open_window(qapp)
    try:
        assert window.title.text() == headline(window.frame.snapshot)
    finally:
        window.close()


def test_switching_modes_rewords_without_remeasuring(qapp):
    window = open_window(qapp)
    try:
        plain = "\n".join(
            window.legend.item(i).text() for i in range(window.legend.count())
        )
        before = window.frame.snapshot
        technical_button = window.mode_group.button(1)
        technical_button.setFocus()
        QTest.keyClick(technical_button, Qt.Key.Key_Return)
        assert technical_button.isChecked()
        after = window.frame.snapshot
        technical = "\n".join(window.legend.item(i).text() for i in range(window.legend.count()))
        assert before is after, "a cosmetic switch must not take a new measurement"
        assert sizes(plain) == sizes(technical)
        assert "reclaimable" in technical and "reclaimable" not in plain
        assert window.details.toPlainText(), "technical mode promised details and showed none"
        assert "collector" in window.details.toPlainText()
    finally:
        window.close()


def test_the_list_is_a_complete_alternative_to_the_picture(qapp):
    """Screen-reader path: every region drawn has a row, and every row carries its size."""
    window = open_window(qapp)
    try:
        rows = [window.legend.item(i).text() for i in range(window.legend.count())]
        keys = {b.key for b in window.frame.layout.blocks}
        assert len(rows) == len(keys)
        assert all(sizes(row) for row in rows), rows
        for index, item in enumerate(window.frame.legend):
            role = window.legend.item(index).data(Qt.ItemDataRole.UserRole)
            assert role == (item.app_id or "")
    finally:
        window.close()


def test_a_legend_swatch_shows_texture_not_only_color(qapp):
    window = open_window(qapp)
    try:
        borrowed = next(i for i, item in enumerate(window.frame.legend) if item.is_temporary)
        own = next(i for i, item in enumerate(window.frame.legend) if not item.is_temporary
                   and item.app_id)
        image = window.legend.item(borrowed).icon().pixmap(18, 14).toImage()
        flat = window.legend.item(own).icon().pixmap(18, 14).toImage()
        shades = {image.pixelColor(x, y).rgb() for x in range(18) for y in range(14)}
        flat_shades = {flat.pixelColor(x, y).rgb() for x in range(18) for y in range(14)}
        assert len(shades) > len(flat_shades), "the hatched swatch arrived flat"
    finally:
        window.close()


def test_clicking_the_board_moves_the_list_and_back(qapp):
    window = open_window(qapp)
    try:
        target = next(i for i in range(window.legend.count())
                      if window.legend.item(i).data(Qt.ItemDataRole.UserRole))
        app_id = window.legend.item(target).data(Qt.ItemDataRole.UserRole)
        window.board.clicked.emit(app_id)
        assert window.legend.currentRow() == target
        assert window.board.selected == app_id
        window.legend.setCurrentRow(0)
        assert window.board.selected == (window.frame.legend[0].app_id or None)
    finally:
        window.close()


def test_legend_hover_selection_and_native_keyboard_roles(qapp):
    window = open_window(qapp)
    try:
        row = window._legend_rows["cache:brave"]
        window.legend.scrollToItem(row)
        point = window.legend.visualItemRect(row).center()
        event = QMouseEvent(QEvent.Type.MouseMove, QPointF(point), QPointF(point),
                            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(window.legend.viewport(), event)
        assert window.board._legend_hover == "cache:brave"
        assert window.board.selected_region is None
        QApplication.sendEvent(window.legend.viewport(), QEvent(QEvent.Type.Leave))
        assert window.board._legend_hover is None
        QTest.mouseClick(window.legend.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert window.board.selected_region == "cache:brave"
        assert "Attributed share of file cache" in window.region_readout.toPlainText()
        assert row.data(Qt.ItemDataRole.AccessibleDescriptionRole) == window.region_readout.toPlainText()
        assert QAccessible.queryAccessibleInterface(window.legend).role() == QAccessible.Role.List
        window.legend.setFocus()
        QTest.keyClick(window.legend, Qt.Key.Key_Down)
        assert window.board.selected_region == window.legend.currentItem().data(REGION_ROLE) != "cache:brave"
        QTest.keyClick(window.legend, Qt.Key.Key_Return)
        assert window.region_readout.hasFocus()
        QTest.keyClick(window.region_readout, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
        assert window.legend.hasFocus()
        system = next(block for block in window.frame.layout.blocks if block.key == "kernel")
        point = window.board.rect_of(system).center().toPoint()
        QTest.mouseClick(window.board, Qt.MouseButton.LeftButton, pos=point)
        assert window.legend.currentItem().data(REGION_ROLE) == window.board.selected_region == "kernel"
        assert "page tables" in window.region_readout.toPlainText()
    finally:
        window.close()


def test_hardware_inventory_and_developer_details_fit_at_800x600(qapp):
    base = replace(snap(), platform="linux")
    inventory = MemoryInventory("SMBIOS", (MemorySlot("A1", 8 * GIB, "DDR4"),
                                           MemorySlot("B1", 16 * GIB, "DDR4"), MemorySlot("B2", 0)), 24 * GIB)
    window = open_window(qapp, FakeSource(snapshots=[base]))
    try:
        assert "Per-slot details unavailable" in window._slot_summary.text()
        assert window._ram_basis.text() == "OS-visible RAM"
        window.collector.stop()
        window._accept(replace(base, inventory=inventory))
        assert window._ram_total.text() == "24 GiB" and window._ram_basis.text() == "installed RAM"
        assert "Slot 3: empty" in window._slot_summary.text()
        window._slot_details.setFocus()
        QTest.keyClick(window._slot_details, Qt.Key.Key_Return)
        dialog = window.findChild(QDialog, "aboutDialog")
        assert dialog.windowTitle() == "Memory slot details" and dialog.isVisible()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        window.set_technical(True)
        window.resize(800, 600)
        QTest.qWait(180)
        assert window.size() == QSize(800, 600)
        assert window.legend.viewport().height() >= 65 and window.board.height() >= 150
        details = window.details.toPlainText()
        assert "PSI full avg300  Unavailable" in details
        assert "Minor page faults  Unavailable" in details
        assert "logical modules, not physical slot usage" in details
        assert "Board module 02" in details
    finally:
        window.close()


def test_a_first_capture_failure_does_not_look_like_loading(qapp):
    window = open_window(qapp, FakeSource(fail_after=0))
    try:
        assert window.frame is None
        assert "unavailable" in window.title.text()
        assert "proc tree vanished" in window.sub.text()
    finally:
        window.close()


@pytest.mark.parametrize("missing_proc", [False, True])
def test_gui_save_exits_nonzero_for_errors(tmp_path, missing_proc):
    proc = tmp_path if missing_proc else Path("/proc")
    path = tmp_path / "missing-parent" / "board.png"
    result = subprocess.run(
        [sys.executable, "-m", "ramform", "gui", "--proc-root", str(proc), "--save", str(path)],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 1
    assert ("no valid MemTotal" if missing_proc else "failed to write") in result.stderr
    assert not path.exists()


def test_a_collector_that_stops_working_keeps_the_last_board(qapp):
    window = open_window(qapp, FakeSource(fail_after=2))
    try:
        assert window.frame is not None
        QTest.qWait(400)
        # The point of the test: a later repaint (resize, mode switch) must not hide the fact
        # that measuring stopped, or the board would quietly become a lie.
        assert "collector stopped" in window.foot.text()
        assert "proc tree vanished" in window.foot.text()
        window.resize(700, 400)
        QTest.qWait(SETTLE_MS)
        assert "collector stopped" in window.foot.text()
    finally:
        window.close()


def test_an_empty_board_is_worded_as_working_not_as_broken(qapp):
    """An app the sweep has not reached yet must not be presented as a measurement."""
    rough = snap(apps=(AppUsage(app_id="brave", label="Brave", own=1 * GIB,
                                borrowed=200 * MIB, exact=False),))
    window = open_window(qapp, FakeSource(snapshots=[rough]))
    try:
        rows = [window.legend.item(i).text() for i in range(window.legend.count())]
        assert any("up to" in row for row in rows), rows
        assert "still being measured" in window.foot.text()
    finally:
        window.close()


def test_resizing_the_window_rebuilds_the_grid(qapp):
    window = open_window(qapp)
    try:
        before = (window.frame.layout.cols, window.frame.layout.rows)
        window.resize(420, 300)
        QTest.qWait(SETTLE_MS)
        after = (window.frame.layout.cols, window.frame.layout.rows)
        assert after != before, "the board kept a grid sized for the old window"
        assert sum(b.span for b in window.frame.layout.blocks) == window.frame.layout.total_cells
    finally:
        window.close()


def test_closing_the_window_stops_the_thread(qapp):
    assert QApplication.instance() is qapp
    window = MainWindow(FakeSource(), interval=0.05)
    window.show()
    QTest.qWait(200)
    window.close()
    assert not window.collector.worker_thread.isRunning()


def test_the_theme_switch_leaves_the_geometry_alone(qapp):
    window = open_window(qapp)
    try:
        shape = [(b.bank, b.row, b.col, b.span, b.key) for b in window.frame.layout.blocks]
        window.set_theme(False)
        assert [(b.bank, b.row, b.col, b.span, b.key)
                for b in window.frame.layout.blocks] == shape
    finally:
        window.close()


def test_a_technical_detail_that_cannot_be_measured_says_so(qapp):
    no_cost = open_window(qapp, FakeSource(cost=False))
    try:
        no_cost.set_technical(True)
        assert "collector" not in no_cost.details.toPlainText()
    finally:
        no_cost.close()


def mean_color(image):
    """A region's color as it actually landed on screen, not as the palette asked for it."""
    img = image.convertToFormat(QImage.Format.Format_RGB32)
    acc = [0, 0, 0]
    seen = 0
    for y in range(1, img.height() - 1, 2):
        for x in range(1, img.width() - 1, 2):
            color = img.pixelColor(x, y)
            acc[0] += color.red()
            acc[1] += color.green()
            acc[2] += color.blue()
            seen += 1
    return tuple(v // max(seen, 1) for v in acc)


def test_a_list_swatch_is_the_color_of_the_region_it_explains(qapp):
    """The list is a picture too. A chip painted over the list's own paper comes out paler than
    the same translucent fill composited over a dark module, and then the row stops matching the
    block it is meant to name."""
    window = open_window(qapp)
    try:
        frame = window.frame
        block = next(b for b in frame.layout.blocks
                     if not b.is_temporary and b.key != "free" and b.span >= 6 and not b.show_label)
        row = next(i for i, item in enumerate(frame.legend) if item.key == block.key)
        chip = window.legend.item(row).icon().pixmap(18, 14).toImage()
        region = window.board.grab(window.board.rect_of(block).toAlignedRect()).toImage()
        painted, drawn = mean_color(chip), mean_color(region)
    finally:
        window.close()
    assert sum(abs(a - b) for a, b in zip(painted, drawn, strict=True)) < 60, (painted, drawn)


def test_the_status_bar_does_not_promise_a_measurement_permission_forbids(qapp):
    """The footer is the one sentence that is always on screen. Counting another user's process
    as "still being measured" told the user to wait for a number that only root can produce."""
    foreign = snap(apps=(AppUsage(app_id="sshd", label="sshd", own=1 * GIB,
                                  borrowed=200 * MIB, exact=False, foreign=True),))
    window = open_window(qapp, FakeSource(snapshots=[foreign]))
    try:
        assert "another user" in window.foot.text(), window.foot.text()
        assert "still being measured" not in window.foot.text(), window.foot.text()
        rows = [window.legend.item(i).text() for i in range(window.legend.count())]
        assert any("another user" in row for row in rows), rows
        assert not any("still measuring" in row for row in rows), rows
    finally:
        window.close()
