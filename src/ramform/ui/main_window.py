"""The window: a headline, the board, and the same numbers written as sentences.

Three rules shape this file.

* **One data path.** Simple and Technical mode are two *wordings* of one :class:`Frame`, never
  two measurements, so switching modes cannot change a number.
* **Nothing is only a picture.** Every region on the board also exists as a row in the list,
  which is what a screen reader reads and what a person who cannot tell the hues apart falls
  back on.
* **The window never measures.** It receives snapshots from :mod:`ramform.ui.collector` and
  sends geometry to :mod:`ramform.ui.frame`; if this file did any arithmetic about memory it
  would be the place the accounting went wrong.
"""

from __future__ import annotations

import sys
from functools import lru_cache
from html import escape
from importlib.resources import files

from PySide6.QtCore import QRectF, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFontDatabase,
    QIcon,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ramform.model import Snapshot, human
from ramform.platforms import current_source
from ramform.ui.board_view import BoardWidget
from ramform.ui.collector import Collector
from ramform.ui.frame import Frame, build_frame, legend_lines, mark_key
from ramform.ui.legend import LegendList
from ramform.ui.palette import Chrome, Style, chrome, health_color
from ramform.ui.readouts import developer_lines, hardware_total, region_details, slot_text
from ramform.voice import caveat, describe_bucket, headline, health

MODES = ("Simple", "Technical")
RESIZE_DEBOUNCE_MS = 90
SETTLE_MS = 250
MOTION_STEP = 0.06
REGION_ROLE = Qt.ItemDataRole.UserRole + 1
DEVELOPER_URL = "https://github.com/SyntaxSouq"
REGION_PROMPT = "Select a memory region to see its size, source, and measurement status."


def _surface() -> tuple[QWidget, QVBoxLayout]:
    widget = QWidget()
    widget.setObjectName("card")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(16, 10, 16, 10)
    layout.setSpacing(6)
    return widget, layout


def _label(text: str, role: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName(role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _update_readout(view: QPlainTextEdit, text: str, *, preserve: bool) -> None:
    if view.toPlainText() == text:
        return
    cursor = view.textCursor()
    anchor, position = cursor.anchor(), cursor.position()
    scroll = view.verticalScrollBar().value()
    view.setPlainText(text)
    if preserve:
        end = view.document().characterCount() - 1
        update = view.textCursor()
        update.setPosition(min(anchor, end))
        update.setPosition(min(position, end), QTextCursor.MoveMode.KeepAnchor)
        view.setTextCursor(update)
        view.verticalScrollBar().setValue(scroll)


def _stylesheet(c: Chrome) -> str:
    return f"""
        QMainWindow {{ background: {c.canvas}; color: {c.ink}; }}
        QWidget#card, QWidget#segments {{ background: {c.panel}; border: 1px solid {c.stroke}; }}
        QWidget#card {{ border-radius: 14px; }}
        QWidget#segments {{ border-radius: 10px; }}
        QLabel {{ color: {c.ink}; }}
        QLabel#brand {{ font-size: 20pt; font-weight: 650; }}
        QDialog#aboutDialog {{ background: {c.panel}; }}
        QDialog#aboutDialog QPushButton {{ background: {c.raised}; color: {c.ink};
            border: 1px solid {c.stroke}; border-radius: 7px; padding: 6px 16px; }}
        QDialog#aboutDialog QPushButton:hover {{ background: {c.selection}; }}
        QDialog#aboutDialog QPushButton:focus {{ border-color: {c.accent}; }}
        QLabel#developerLink:focus {{ outline: 1px solid {c.accent}; }}
        QLabel#section {{ font-size: 11pt; font-weight: 650; }}
        QLabel#headline {{ font-size: 13pt; font-weight: 600; }}
        QLabel#ramTotal {{ font-size: 14pt; font-weight: 650; color: {c.ink}; }}
        QLabel#muted {{ color: {c.muted}; font-size: 9pt; }}
        QToolButton#slotDetails {{ padding: 2px 8px; border-color: {c.stroke}; font-size: 9pt; }}
        QToolButton#slotDetails:focus {{ border-color: {c.accent}; }}
        QToolButton {{ padding: 6px 12px; border: 1px solid transparent; border-radius: 7px;
                       color: {c.muted}; font-weight: 600; }}
        QToolButton:hover {{ background: {c.raised}; color: {c.ink}; }}
        QToolButton:checked {{ background: {c.selection}; color: {c.ink}; }}
        QToolButton:focus {{ border-color: {c.accent}; }}
        QListWidget {{ background: {c.panel}; color: {c.ink}; border: 0; border-radius: 8px;
                       outline: 0; }}
        QListWidget::item {{ padding: 6px 5px; border-radius: 6px; border: 1px solid transparent; }}
        QListWidget::item:hover {{ background: {c.raised}; }}
        QListWidget::item:selected {{ background: {c.selection}; color: {c.ink};
                                     border-left: 2px solid {c.accent}; padding-left: 4px; }}
        QListWidget::item:focus {{ border-color: {c.accent}; }}
        QScrollBar:vertical {{ background: {c.panel}; width: 8px; margin: 1px; }}
        QScrollBar::handle:vertical {{ background: {c.stroke}; min-height: 28px; border-radius: 3px; }}
        QScrollBar::handle:vertical:hover {{ background: {c.muted}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QPlainTextEdit {{ background: {c.panel}; border: 1px solid {c.stroke}; color: {c.ink};
                          border-radius: 10px; padding: 6px; }}
        QPlainTextEdit#regionReadout {{ background: {c.raised}; font-size: 9pt; padding: 4px 6px; }}
        QPlainTextEdit:focus {{ border-color: {c.accent}; }}
        QMenuBar, QMenu, QStatusBar {{ background: {c.canvas}; color: {c.muted}; }}
        QMenuBar::item {{ padding: 5px 10px; }}
        QMenuBar::item:selected, QMenu::item:selected {{ background: {c.selection}; color: {c.ink}; }}
        QMenu {{ border: 1px solid {c.stroke}; }}
        QToolTip {{ background: {c.raised}; color: {c.ink}; border: 1px solid {c.stroke}; padding: 4px; }}
    """


class _ToolbarButton(QToolButton):
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt naming
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class MainWindow(QMainWindow):
    def __init__(
        self, source=None, *, interval: float = 1.0, banks: int = 2, interactive: bool = True,
    ) -> None:
        super().__init__()
        self.setWindowTitle("ramform — your memory as a board of RAM")
        logo = QPixmap()
        logo.loadFromData(files(__package__).joinpath("logo.png").read_bytes(), "PNG")
        self.setWindowIcon(QIcon(logo))
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
        font.setFamilies(["Inter", font.family(), "sans-serif"])
        font.setPointSize(10)
        self.setFont(font)
        self.resize(1120, 650)

        self._banks = banks
        self._technical = False
        self._animate = True
        self._frame: Frame | None = None
        self._snap: Snapshot | None = None
        self._trouble = ""
        self._legend_rows: dict[str, QListWidgetItem] = {}
        self._board_hover: str | None = None
        self._detail_key: str | None = None

        self.board = BoardWidget()
        self.board.clicked.connect(self._focus_app)
        self.board.region_clicked.connect(self._focus_region)
        self.board.hovered.connect(self._hovered)

        self.chip = QLabel()
        self.chip.setFixedSize(10, 10)
        self.title = _label("Reading memory…", "headline")
        # The headline is the whole point of Simple mode: a person who never reads another label
        # still learns whether they are out of memory. Wrapping beats clipping at any width.
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.sub = _label("Measuring which apps are using RAM.", "muted")
        self.sub.setWordWrap(True)

        self.legend = LegendList()
        self.legend.setWordWrap(True)
        self.legend.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.legend.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.legend.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.legend.setIconSize(QSize(16, 14))
        self.legend.setMinimumHeight(72)
        self.legend.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.legend.setAccessibleName("Memory used by each application")
        self.legend.setAccessibleDescription("Use the arrow keys to select a region and show its details.")
        self.legend.itemSelectionChanged.connect(self._list_selection)
        self.legend.hovered.connect(self._legend_hovered)

        self.region_readout = QPlainTextEdit(REGION_PROMPT)
        self.region_readout.setObjectName("regionReadout")
        self.region_readout.setAccessibleName("Selected memory region details")
        self.region_readout.setReadOnly(True)
        self.region_readout.setTabChangesFocus(True)
        self.region_readout.setFixedHeight(90)
        self.legend.itemActivated.connect(lambda: self.region_readout.setFocus())

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setTabChangesFocus(True)
        self.details.setAccessibleName("Developer info")
        self.details.setAccessibleDescription("Scrollable telemetry. Missing values are labeled.")
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setPointSize(9)
        self.details.setFont(mono)
        self.details.setMinimumHeight(60)
        self.details.setMaximumHeight(140)
        self.details.setPlaceholderText("Waiting for memory telemetry…")
        self._details_heading = QWidget()
        details_title = QHBoxLayout(self._details_heading)
        details_title.setContentsMargins(0, 0, 0, 0)
        details_title.addWidget(_label("Developer info", "section"))
        details_title.addStretch()
        details_title.addWidget(_label("Scroll for swap, THP, collector, and board fill", "muted"))

        self.foot = _label("", "muted")
        self.foot.setWordWrap(True)

        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        for index, name in enumerate(MODES):
            button = _ToolbarButton()
            button.setText(name)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setChecked(index == 0)
            button.setAccessibleName(f"{name} mode")
            button.setToolTip(
                "Plain words, no numbers you have to interpret."
                if index == 0
                else "Per-bucket accounting, measured cost, and the letters on the board."
            )
            self.mode_group.addButton(button, index)
            if index == 0:
                button.clicked.connect(lambda: self.set_technical(False))
            else:
                button.clicked.connect(lambda: self.set_technical(True))

        root = QWidget()
        body = QVBoxLayout(root)
        body.setContentsMargins(20, 10, 20, 10)
        body.setSpacing(10)
        body.addLayout(self._toolbar())

        overview, summary = _surface()
        reading = QHBoxLayout()
        reading.setSpacing(10)
        reading.addWidget(self.chip)
        reading.addWidget(self.title, 1)
        summary.addLayout(reading)
        summary.addWidget(self.sub)
        hardware = QHBoxLayout()
        self._slot_summary = _label("Reading memory hardware…", "muted")
        self._slot_summary.setWordWrap(True)
        hardware.addWidget(self._slot_summary, 1)
        self._slot_details = _ToolbarButton()
        self._slot_details.setObjectName("slotDetails")
        self._slot_details.setText("Slot details")
        self._slot_details.setAccessibleName("Show memory slot details")
        self._slot_details.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._slot_details.clicked.connect(self._show_slots)
        self._slot_details.hide()
        hardware.addWidget(self._slot_details)
        summary.addLayout(hardware)
        body.addWidget(overview)

        picture = QHBoxLayout()
        picture.setSpacing(12)
        map_card, primary = _surface()
        primary.addWidget(_label("Memory map", "section"))
        self._map_meta = _label("Physical RAM", "muted")
        primary.addWidget(self._map_meta)
        primary.addWidget(self.board, 1)
        key = _label("Hatched · Cache or RAM-backed files     Recessed · Free memory", "muted")
        key.setWordWrap(True)
        primary.addWidget(key)
        picture.addWidget(map_card, 3)

        legend_card, side = _surface()
        legend_card.setMinimumWidth(254)
        side.addWidget(_label("Memory breakdown", "section"))
        side.addWidget(_label("Largest first · select a region to inspect it", "muted"))
        side.addWidget(self.legend, 1)
        side.addWidget(self.region_readout)
        picture.addWidget(legend_card, 2)
        body.addLayout(picture, 1)
        body.addWidget(self._details_heading)
        body.addWidget(self.details)
        self._details_heading.hide()
        self.details.hide()
        body.addWidget(self.foot)
        self.setCentralWidget(root)

        self._build_menu()
        self.statusBar().setSizeGripEnabled(False)
        self._apply_chrome(True)

        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(RESIZE_DEBOUNCE_MS)
        self._resize_timer.timeout.connect(self._relayout)

        # Motion is a gauge, not a screensaver: the timer only runs while the board says the
        # machine is actually reclaiming, and it stops the moment the pressure drops.
        self._motion_timer = QTimer(self)
        self._motion_timer.setInterval(50)
        self._motion_timer.timeout.connect(self._tick)

        self._source = source if source is not None else current_source()
        self.collector = Collector(
            self._source, interval=interval, interactive=interactive, max_frames=0 if interactive else 1,
        )
        self.collector.snapshot.connect(self._accept)
        self.collector.trouble.connect(self._failed)
        self.collector.start()

    # -- window chrome -------------------------------------------------------

    def _logo_label(self, size: int, role: str) -> QLabel:
        mark = _label("", role)
        mark.setFixedSize(size, size)
        mark.setPixmap(self.windowIcon().pixmap(QSize(size, size), self.devicePixelRatioF()))
        return mark

    def _toolbar(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(self._logo_label(38, "brandMark"))
        header.addWidget(_label("ramform", "brand"))
        header.addSpacing(6)
        spec = QVBoxLayout()
        spec.setSpacing(0)
        self._ram_total = _label("—", "ramTotal")
        self._ram_basis = _label("system RAM", "muted")
        spec.addWidget(self._ram_total)
        spec.addWidget(self._ram_basis)
        header.addLayout(spec)
        header.addStretch()
        segments = QWidget()
        segments.setObjectName("segments")
        buttons = QHBoxLayout(segments)
        buttons.setContentsMargins(4, 4, 4, 4)
        buttons.setSpacing(2)
        for index in range(len(MODES)):
            buttons.addWidget(self.mode_group.button(index))
        header.addWidget(segments)
        return header

    def _apply_chrome(self, dark: bool) -> None:
        theme = chrome(dark)
        palette = self.palette()
        for role, color in (
            (QPalette.ColorRole.Window, theme.canvas),
            (QPalette.ColorRole.WindowText, theme.ink),
            (QPalette.ColorRole.Base, theme.panel),
            (QPalette.ColorRole.Text, theme.ink),
            (QPalette.ColorRole.Button, theme.raised),
            (QPalette.ColorRole.ButtonText, theme.ink),
            (QPalette.ColorRole.Highlight, theme.selection),
            (QPalette.ColorRole.HighlightedText, theme.ink),
        ):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self.setStyleSheet(_stylesheet(theme))

    def _build_menu(self) -> None:
        bar = self.menuBar()
        modules = bar.addMenu("Modules")
        modules.setToolTip(
            "Choose how many logical modules to draw. This does not change the detected "
            "hardware inventory or indicate physical placement."
        )
        for count in (1, 2, 4):
            action = modules.addAction(f"{count} module{'s' if count > 1 else ''}")
            action.setCheckable(True)
            action.setChecked(count == self._banks)
            action.triggered.connect(lambda _=False, n=count: self._set_banks(n))
        shown = bar.addMenu("Show")
        motion = shown.addAction("Animate borrowed memory")
        motion.setCheckable(True)
        motion.setChecked(self._animate)
        motion.setToolTip("Enable cache shimmer, redraw fades, and first-measurement pulses")
        motion.toggled.connect(self._toggle_motion)
        shown.addSeparator()
        shown.addAction("Dark theme", lambda: self.set_theme(True))
        shown.addAction("Light theme", lambda: self.set_theme(False))
        help_menu = bar.addMenu("Help")
        help_menu.addAction("How to read this board", self._explain)
        help_menu.addAction("About ramform", self._about)
        help_menu.addSeparator()
        quit_action = QAction("Quit", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        help_menu.addAction(quit_action)

    # -- incoming data --------------------------------------------------------

    @property
    def frame(self) -> Frame | None:
        """The frame on screen, so the window's claims can be read without a private poke."""
        return self._frame

    def _accept(self, snap: Snapshot) -> None:
        """Take a finished frame from the collector thread and paint it.

        Rebuilding the geometry every frame rather than patching the old one is deliberate: a
        board that keeps stale cells around is how a picture ends up showing memory that has
        already been freed.
        """
        self._snap = snap
        self._trouble = ""
        self._relayout()

    def _failed(self, message: str) -> None:
        self._trouble = message
        self._refresh_foot()

    def _relayout(self) -> None:
        if self._snap is None:
            return
        cols, rows = self.board.grid(self._banks)
        self._frame = build_frame(
            self._snap, cols=cols, rows=rows, banks=self._banks,
            dark=self.board.is_dark, animate=self._animate,
        )
        self._show(self._frame)

    def _show(self, frame: Frame) -> None:
        self.board.set_frame(frame)
        self._paint_header(frame.snapshot)
        modules = frame.layout.banks
        self._map_meta.setText(f"{human(frame.snapshot.total)} OS-visible  ·  {modules} "
                               f"logical module{'s' if modules != 1 else ''}")
        self._fill_legend(frame)
        self._fill_details(frame)
        self._list_selection()
        if frame.motion and not self._motion_timer.isActive():
            self._motion_timer.start()

    def _paint_header(self, snap: Snapshot) -> None:
        title, advice = health(snap)
        color = QColor(*health_color(snap.pressure.health))
        self.chip.setStyleSheet(
            f"background: {color.name()}; border-radius: 5px; border: 1px solid "
            f"{color.darker(150).name()};"
        )
        self.chip.setToolTip(f"{title} · {snap.pressure.health}")
        self.title.setText(headline(snap) if not self._technical else title)
        sub = advice or ("No recommendation without a pressure reading." if snap.pressure.health == "unknown"
                         else "Nothing to close — the system has room.")
        note = caveat(snap)
        self.sub.setText(sub + (f"\n{note}" if self._technical and note else ""))
        total, basis = hardware_total(snap)
        self._ram_total.setText(total)
        self._ram_total.setAccessibleName(f"{total} {basis}")
        self._ram_basis.setText(basis)
        inventory = snap.inventory
        self._slot_details.setVisible(bool(inventory and inventory.slots))
        if inventory and inventory.slots:
            rows = [slot_text(i, slot) for i, slot in enumerate(inventory.slots[:3], 1)]
            if len(inventory.slots) > 3:
                rows.append(f"+{len(inventory.slots) - 3} more reported")
            self._slot_summary.setText("  ·  ".join(rows))
        else:
            note = "Per-slot details unavailable."
            if snap.platform == "linux":
                note += " This hardware may require elevated access."
            self._slot_summary.setText(note)

    def _show_slots(self) -> None:
        inventory = self._snap.inventory if self._snap is not None else None
        if inventory is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Memory slot details")
        dialog.setObjectName("aboutDialog")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        note = "Slot numbers follow the reported order. Unreported positions are not assumed empty."
        label = _label(f"Source: {inventory.source}\n{note}", "muted")
        label.setWordWrap(True)
        layout.addWidget(label)
        slots = QPlainTextEdit("\n".join(slot_text(i, slot, locator=True)
                                        for i, slot in enumerate(inventory.slots, 1)))
        slots.setReadOnly(True)
        slots.setTabChangesFocus(True)
        slots.setAccessibleName("Reported memory slots")
        layout.addWidget(slots)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(485, 240)
        dialog.open()

    def _fill_legend(self, frame: Frame) -> None:
        previous = self.legend.currentItem()
        selected_key = previous.data(REGION_ROLE) if previous is not None and previous.isSelected() else None
        scroll = self.legend.verticalScrollBar()
        offset = scroll.value()
        selected_visible = selected_key is not None and self.legend.visualItemRect(previous).intersects(
            self.legend.viewport().rect()
        )
        self.legend.blockSignals(True)
        reordered = tuple(self._legend_rows) != tuple(item.key for item in frame.legend)
        if reordered:
            self._legend_rows.clear()
            self.legend.clear()
        for item, text in zip(frame.legend, legend_lines(frame, technical=self._technical), strict=True):
            row = self._legend_rows.get(item.key)
            if row is None:
                row = QListWidgetItem()
                row.setData(Qt.ItemDataRole.UserRole, item.app_id or "")
                row.setData(REGION_ROLE, item.key)
                self.legend.addItem(row)
                self._legend_rows[item.key] = row
            copy = region_details(frame, item)
            row.setText(text)
            row.setIcon(self._swatch(frame.styles[item.key]))
            row.setToolTip("<qt>" + escape(copy).replace("\n", "<br>") + "</qt>")
            row.setData(Qt.ItemDataRole.AccessibleTextRole, text)
            row.setData(Qt.ItemDataRole.AccessibleDescriptionRole, copy)
        if reordered and selected_key in self._legend_rows:
            self.legend.setCurrentItem(self._legend_rows[selected_key])
        scroll.setValue(offset)
        if reordered and selected_visible and selected_key in self._legend_rows:
            self.legend.scrollToItem(self._legend_rows[selected_key])
        self.legend.blockSignals(False)
        self._style_hovered_row(self._board_hover)
        self.legend.refresh_hover()

    @staticmethod
    @lru_cache(maxsize=256)
    def _swatch(style: Style) -> QIcon:
        pm = QPixmap(16, 14)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, 15, 13), 3, 3)
        painter.fillPath(path, QColor(*style.fill))
        painter.setClipPath(path)
        if style.hatch is not None:
            painter.setPen(QColor(*style.hatch))
            x = -14
            while x < pm.width():
                painter.drawLine(x, 14, x + 14, 0)
                x += 4
        painter.setPen(QColor(*style.edge))
        painter.drawPath(path)
        painter.end()
        return QIcon(pm)

    def _fill_details(self, frame: Frame) -> None:
        self._details_heading.setVisible(self._technical)
        if not self._technical:
            self.details.setPlainText("")
            self.details.hide()
            self._refresh_foot()
            return
        self.details.show()
        snap = frame.snapshot
        lines = [*developer_lines(frame), "", "Memory accounting", mark_key(), ""]
        lines += [describe_bucket(bucket) for bucket in snap.buckets]
        if snap.unaccounted:
            lines.append(
                f"{'overlap' if snap.unaccounted < 0 else 'unaccounted'}: "
                f"{human(abs(snap.unaccounted))} of {human(snap.total)}"
            )
        work = self.collector.cost
        if work is not None:
            lines.append(
                f"collector: {work.total_ms:.1f} ms cumulative · {work.swept} successful reads · "
                f"{work.queued} queued"
            )
        _update_readout(self.details, "\n".join(lines), preserve=True)
        self._refresh_foot()

    def _refresh_foot(self) -> None:
        """One place writes the status line, so a relayout cannot silently swallow a failure.

        The trouble message used to live in the same label and be overwritten by the next
        repaint: a collector that had died would be hidden by a window resize.
        """
        if self._snap is None:
            if self._trouble:
                self.title.setText("Memory measurements unavailable")
                self.sub.setText(self._trouble)
                self._ram_total.setText("Unavailable")
                self._slot_summary.setText("No memory snapshot received.")
            return
        parts = [self._status_line(self._snap)]
        if self._trouble:
            parts.append(f"collector stopped: {self._trouble} — showing the last good board")
        self.foot.setText(" · ".join(parts))

    def _status_line(self, snap: Snapshot) -> str:
        # Only a bound the sweep will refine belongs in "still being measured". A process owned
        # by another user is a permission gap that never closes, and counting it here would have
        # the status bar promise a number that is never going to arrive.
        pending = sum(1 for app in snap.top_apps if not app.exact and not app.permission_bounded)
        foreign = sum(1 for app in snap.top_apps if app.foreign)
        parts = [f"{len(snap.apps)} applications", f"platform {snap.platform}"]
        if pending:
            parts.append(f"{pending} still being measured")
        if foreign:
            parts.append(f"{foreign} owned by another user")
        denied = sum(app.pss_denied and not app.foreign for app in snap.top_apps)
        if denied:
            parts.append(f"{denied} PSS access denied")
        return " · ".join(parts)

    # -- interaction ----------------------------------------------------------

    def _style_hovered_row(self, key: str | None) -> None:
        previous = self._legend_rows.get(self._board_hover or "")
        if previous is not None:
            previous.setBackground(QBrush())
        self._board_hover = key
        row = self._legend_rows.get(key or "")
        if row is not None:
            row.setBackground(QBrush(QColor(chrome(self.board.is_dark).raised)))

    def _hovered(self, block) -> None:
        self._style_hovered_row(block.key if block is not None else None)
        self.statusBar().showMessage(self.board.tooltip_for(block))

    def _legend_hovered(self, row: QListWidgetItem | None) -> None:
        self.board.set_legend_hover(row.data(REGION_ROLE) if row is not None else None)

    def _focus_app(self, app_id: str | None) -> None:
        key = next((key for key, row in self._legend_rows.items()
                    if row.data(Qt.ItemDataRole.UserRole) == app_id), None)
        self._focus_region(key)

    def _focus_region(self, key: str | None) -> None:
        """Select the exact board region, including cache and system rows."""
        row = self._legend_rows.get(key or "")
        if row is None:
            self.legend.setCurrentRow(-1)
            self.legend.clearSelection()
        else:
            self.legend.setCurrentItem(row)
            self.legend.scrollToItem(row)

    def _list_selection(self) -> None:
        rows = self.legend.selectedItems()
        row = rows[0] if rows else None
        key = row.data(REGION_ROLE) if row is not None else None
        owner = row.data(Qt.ItemDataRole.UserRole) if row is not None else None
        self.board.set_selected(owner or None, key=key)
        text = row.data(Qt.ItemDataRole.AccessibleDescriptionRole) if row is not None else REGION_PROMPT
        _update_readout(self.region_readout, text, preserve=(key == self._detail_key))
        self._detail_key = key

    def set_technical(self, technical: bool) -> None:
        """Change the wording, never the measurement: the frame is reused, not rebuilt."""
        if technical == self._technical:
            return
        self._technical = technical
        self.mode_group.button(int(technical)).setChecked(True)
        if self._frame is not None:
            self._show(self._frame)
            self._resize_timer.start()

    def _set_banks(self, count: int) -> None:
        self._banks = count
        QSettings("ramform", "ramform").setValue("modules", count)
        self._relayout()

    def _toggle_motion(self, checked: bool) -> None:
        self._animate = checked
        self._relayout()

    def set_theme(self, dark: bool) -> None:
        """Change the theme here rather than on the widget alone: the list's swatches are the
        window's, and half a window repainting in each theme is worse than either one."""
        self._apply_chrome(dark)
        self.board.set_dark(dark)
        self._relayout()

    def _tick(self) -> None:
        if self.board.wants_motion:
            self.board.advance(MOTION_STEP)
        else:
            self._motion_timer.stop()

    def _explain(self) -> None:
        QMessageBox.information(
            self,
            "How to read this board",
            "Each module shows the same proportional RAM map. It does not show where bytes live "
            "on physical sticks. Hover a legend row or select it with the arrow keys to explore.\n\n"
            "· A solid color is a program that is really using that memory.\n"
            "· Most hatched areas are spare file copies that the system can drop when needed. "
            "RAM-backed files (tmpfs) are different: their contents may need to move to swap.\n"
            "· Empty sockets are untouched memory.\n\n"
            "A letter on the board is the same program's name in the list beside it, in lower "
            "case for its spare copies. Programs too small to earn a letter are marked * and are "
            "still named in full in the list.\n\n"
            "So a full-looking board does not mean a full machine: only the solid colors are "
            "yours to free, and the list names every region.",
        )

    def _about(self) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("aboutDialog")
        dialog.setWindowTitle("About ramform")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setPalette(self.palette())

        content = QVBoxLayout(dialog)
        content.setContentsMargins(24, 20, 24, 18)
        content.setSpacing(16)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(self._logo_label(72, "aboutMark"), alignment=Qt.AlignmentFlag.AlignTop)
        copy = QVBoxLayout()
        copy.setSpacing(5)
        copy.addWidget(_label("ramform", "brand"))
        description = _label("Real-time RAM visualizer — your memory as a board of RAM", "description")
        description.setWordWrap(True)
        copy.addWidget(description)
        copy.addSpacing(6)
        copy.addWidget(_label("Developed by SyntaxSouq", "muted"))
        link = QLabel(f'<a href="{DEVELOPER_URL}" style="color: {chrome(self.board.is_dark).accent}">'
                      f'{DEVELOPER_URL}</a>')
        link.setObjectName("developerLink")
        link.setTextFormat(Qt.TextFormat.RichText)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        link.setOpenExternalLinks(True)
        copy.addWidget(link)
        header.addLayout(copy, 1)
        content.addLayout(header)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        close_button.setIcon(QIcon())
        buttons.rejected.connect(dialog.reject)
        content.addWidget(buttons)
        dialog.resize(512, dialog.sizeHint().height())
        close_button.setFocus()
        dialog.open()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._resize_timer.start()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.collector.stop()
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="ramform gui", description="Open the memory board")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--proc-root", default=None, help="read a captured /proc tree instead")
    parser.add_argument("--modules", type=int, default=0, help="logical modules (2 if unset)")
    parser.add_argument("--once", action="store_true", help="capture one frame, paint, and exit")
    parser.add_argument("--save", default=None, metavar="PNG", help="write the board to a file")
    args = parser.parse_args(argv)

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("ramform")
    app.setOrganizationName("ramform")
    settings = QSettings("ramform", "ramform")
    saved_modules = settings.value("modules", 2, type=int)
    modules = args.modules or (saved_modules if isinstance(saved_modules, int) and saved_modules > 0 else 2)

    try:
        source = current_source(proc_root=args.proc_root)
    except NotImplementedError as exc:
        QMessageBox.critical(None, "ramform", str(exc))
        return 3

    interactive = not (args.once or args.save)
    window = MainWindow(source, interval=args.interval, banks=modules, interactive=interactive)
    if interactive:
        window.show()
        return app.exec()

    # One-shot mode exists so the board can be captured in a test, in CI, or on a headless box
    # without owning a display server for the whole run. It exits on the first frame rather than
    # after a fixed delay, so a slow machine gets a measured board instead of a blank one.
    def capture() -> None:
        ok = not args.save or window.grab().save(args.save)
        if args.save:
            print(f"{'wrote' if ok else 'failed to write'} {args.save}",
                  file=sys.stdout if ok else sys.stderr)
        window.close()
        app.exit(0 if ok else 1)

    def fail(message: str) -> None:
        print(f"ramform: {message}", file=sys.stderr)
        window.close()
        app.exit(1)

    def finish(_snap) -> None:
        window.collector.snapshot.disconnect(finish)
        # A frame is not the same as a painted frame. The layout needs one pass at its final size
        # before the grab, or the headline is saved clipped to a single line.
        QTimer.singleShot(SETTLE_MS, capture)

    window.collector.snapshot.connect(finish)
    window.collector.failed.connect(fail)
    window.show()
    return app.exec()
