"""The board widget: paints a :class:`BoardLayout` and nothing else.

Two rules keep this file small and the picture honest:

* **No data decisions.** The widget receives geometry that already tiles the machine, and it
  never merges, drops or pads a region to make the drawing look better. If a block has no
  room for its label, the label is omitted; the bytes are never changed to fit.
* **Motion never invents memory.** An updated block can fade its finish, and cache texture
  drifts under pressure. All cells, labels and hit targets use the latest snapshot immediately.

The metaphor is drawn structurally — module outline, contact fingers, the keying notch — so
the picture reads as RAM rather than as a bar chart wearing a skin.
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from ramform.ui.frame import Frame, rebuild
from ramform.ui.geometry import Block, BoardLayout, choose_grid
from ramform.ui.palette import APP_PALETTE, DARK, Style, chrome, style_for

MODULE_DARK = DARK.module
UPDATE_FADE_MS = 180
PSS_PULSE_MS = 480

MIN_CELL_PX = 6.0
LABEL_MIN_PX = 13.0


class BoardWidget(QWidget):
    """The memory board.

    ``hovered`` carries the block under the pointer so the window can name it without the
    widget owning any text. A region highlight follows its exact key across every bank.
    """

    hovered = Signal(object)  # Block | None
    clicked = Signal(str)  # app_id, for callers interested in applications only
    region_clicked = Signal(str)  # exact region key

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._frame: Frame | None = None
        self._layout: BoardLayout | None = None
        self._styles: dict[str, Style] = {}
        self._phase = 0.0
        self._dark = True
        self._motion = False
        self._selected: str | None = None
        self._selected_region: str | None = None
        self._hover_key: str | None = None
        self._legend_hover: str | None = None
        self._changed: set[Block] = set()
        self._glow = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(UPDATE_FADE_MS)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.valueChanged.connect(self._fade_to)
        self._pss_apps: set[str] = set()
        self._pulse = QVariantAnimation(self)
        self._pulse.setDuration(PSS_PULSE_MS)
        self._pulse.setStartValue(1.0)
        self._pulse.setEndValue(0.0)
        self._pulse.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse.valueChanged.connect(lambda _: self.update())
        self._pulse.finished.connect(self._pss_apps.clear)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(QSize(240, 150))
        self.setAccessibleName("Memory board")
        self.setAccessibleDescription(
            "RAM shown as logical modules, not physical slot usage. Solid colors show application "
            "and system memory; hatched regions show cache or RAM-backed files. Use the legend "
            "to explore all regions from the keyboard."
        )

    # -- model in -----------------------------------------------------------

    def set_frame(self, frame: Frame | None) -> None:
        """Show one decided frame. The widget never edits it: no merging, padding or recoloring.

        Taking the whole :class:`~ramform.ui.frame.Frame` rather than a layout means a tooltip
        and the painted region can never disagree about how many bytes are there.
        """
        previous = self._frame
        self._frame = frame
        self._layout = frame.layout if frame is not None else None
        self._styles = dict(frame.styles) if frame is not None else {}
        self._motion = bool(frame.motion) if frame is not None else False
        if previous is not frame:
            self._update_finish(previous, frame)
        self.update()

    def _update_finish(self, previous: Frame | None, current: Frame | None) -> None:
        if previous is None or current is None or not current.animate:
            self._fade.stop()
            self._changed.clear()
            self._glow = 0.0
            self._pulse.stop()
            self._pss_apps.clear()
            return
        if previous.snapshot is current.snapshot:
            return  # relayout, mode or theme changes do not start a data transition
        if current.snapshot.platform == "linux":
            pending = {app.app_id for app in previous.snapshot.apps if not app.exact}
            settled = {app.app_id for app in current.snapshot.apps if app.exact and app.app_id in pending}
            if settled:
                self._pulse.stop()
                self._pss_apps.clear()
                self._pss_apps.update(settled)
                self._pulse.start()
        a, b = previous.layout, current.layout
        if (a.banks, a.cols, a.rows) != (b.banks, b.cols, b.rows):
            self._fade.stop()
            self._changed.clear()
            self._glow = 0.0
            return
        old = set(a.blocks)
        changed = {block for block in b.blocks if block.key != "free" and block not in old}
        if changed:
            self._fade.stop()
            self._changed = changed
            self._fade_to(1.0)
            self._fade.start()

    def _fade_to(self, value: float) -> None:
        self._glow = value
        if value == 0:
            self._changed.clear()
        self.update()

    def set_dark(self, dark: bool) -> None:
        """Switch themes. The geometry is rebuilt, never resized, so a theme change cannot
        quietly move a region."""
        self._dark = dark
        if self._frame is not None:
            self.set_frame(rebuild(self._frame, dark=dark))
        self.update()

    def set_selected(self, app_id: str | None, *, key: str | None = None) -> None:
        if (app_id, key) != (self._selected, self._selected_region):
            self._selected, self._selected_region = app_id, key
            self.update()

    @property
    def selected_region(self) -> str | None:
        return self._selected_region

    def set_legend_hover(self, key: str | None) -> None:
        if key != self._legend_hover:
            self._legend_hover = key
            self.update()

    @property
    def selected(self) -> str | None:
        """The application currently highlighted, which the list keeps in step with."""
        return self._selected

    def advance(self, step: float) -> None:
        """Tick the shimmer. The window only calls this while :attr:`wants_motion` is true."""
        self._phase = (self._phase + step) % 1.0
        if self._motion:
            self.update()

    @property
    def wants_motion(self) -> bool:
        return self._motion

    @property
    def is_dark(self) -> bool:
        """The theme the window has to keep its own colors in step with."""
        return self._dark

    def board(self) -> BoardLayout | None:
        """The layout currently painted, so a test (or the tooltip code) can read it back."""
        return self._layout

    def tooltip_for(self, block: Block | None) -> str:
        return self._frame.tooltip(block) if self._frame is not None and block is not None else ""

    # -- geometry ------------------------------------------------------------

    def cell_px(self) -> float:
        if self._layout is None:
            return MIN_CELL_PX
        board = self._layout
        gutter = self.gutter()
        avail_w = (self.width() - gutter * (board.banks + 1)) / board.banks
        avail_h = self.height() - gutter * 2 - self.module_chrome()
        return max(MIN_CELL_PX, min(avail_w / board.cols, avail_h / board.rows))

    def gutter(self) -> float:
        return 10.0

    def module_chrome(self) -> float:
        """Vertical space a module needs beyond its cells: label strip above, fingers below."""
        return 26.0

    def grid(self, banks: int, *, cell_px: float = LABEL_MIN_PX) -> tuple[int, int]:
        return choose_grid(
            self.width(), self.height(), banks=banks, cell_px=cell_px,
            gutter_px=self.gutter(), chrome_px=self.module_chrome(),
        )

    def module_rect(self, bank: int) -> QRectF:
        board = self._layout
        assert board is not None
        gutter, cell = self.gutter(), self.cell_px()
        w, h = board.cols * cell, board.rows * cell + self.module_chrome()
        return QRectF(gutter + bank * (w + gutter), gutter, w, h)

    def rect_of(self, block: Block) -> QRectF:
        """Where one block is drawn, in widget coordinates (tooltips and the tests use this)."""
        return self._rect_of(block.bank, block.col, block.row, block.span)

    def _rect_of(self, bank: int, col: int, row: int, span: int) -> QRectF:
        board = self._layout
        assert board is not None
        gutter = self.gutter()
        cell = self.cell_px()
        origin_x = gutter + bank * (board.cols * cell + gutter)
        origin_y = gutter + self.module_chrome() * 0.5
        return QRectF(origin_x + col * cell, origin_y + row * cell, span * cell, cell)

    # -- painting ------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QColor(chrome(self._dark).panel))
            board = self._layout
            if board is None or not board.blocks:
                self._paint_placeholder(painter)
                return
            for bank in range(board.banks):
                self._paint_module(painter, bank)
            for block in board.blocks:
                self._paint_block(painter, block)

    def _paint_module(self, painter: QPainter, bank: int) -> None:
        """One physical module: shell, keying notch, contact fingers, bank caption."""
        rect = self.module_rect(bank)
        w = rect.width()

        path = QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        # The keying notch is not decoration: it is where a stick will not fit, so drawing it
        # at a fixed fraction of the length keeps the silhouette recognizable at any size.
        notch = QRectF(rect.center().x() - w * 0.06, rect.bottom() - 7, w * 0.12, 12)
        cut = QPainterPath()
        cut.addRect(notch)

        theme = chrome(self._dark)
        shell = QColor(*theme.module)
        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        gradient.setColorAt(0, shell.lighter(112))
        gradient.setColorAt(1, shell)
        painter.setPen(QPen(QColor(theme.stroke)))
        painter.setBrush(QBrush(gradient))
        painter.drawPath(path.subtracted(cut))

        fingers = QColor(*theme.contacts)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(fingers))
        step = max(6.0, w / 40.0)
        fx = rect.left() + step
        while fx < rect.right() - step:
            if abs(fx - notch.center().x()) > notch.width():
                painter.drawRoundedRect(QRectF(fx, rect.bottom() - 9, step * 0.55, 7), 1, 1)
            fx += step

        painter.save()
        painter.setPen(QColor(theme.muted))
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(QRectF(rect.left() + 7, rect.top() + 1, rect.width() - 14, 13),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         f"DIMM {bank + 1:02}")
        painter.restore()

    def _paint_block(self, painter: QPainter, block) -> None:
        rect = self._rect_of(block.bank, block.col, block.row, block.span)
        style = self._style_for(block)
        cell = self.cell_px()

        face = rect.adjusted(0.6, 0.75, -0.6, -0.75)
        radius = min(3.5, face.height() * 0.28)
        if block.key == "free":
            self._paint_free(painter, rect, cell)
        else:
            path = QPainterPath()
            path.addRoundedRect(face, radius, radius)
            base = QColor(*style.fill)
            if not self._selected_region and self._selected and block.app_id not in (None, self._selected):
                base.setAlpha(int(base.alpha() * 0.42))
            elif self._selected_region and block.key not in (self._selected_region, self._legend_hover,
                                                               self._hover_key):
                base.setAlpha(int(base.alpha() * 0.62))
            sheen = QLinearGradient(face.topLeft(), face.bottomLeft())
            sheen.setColorAt(0.0, base.lighter(118))
            sheen.setColorAt(0.38, base)
            sheen.setColorAt(1.0, base)
            painter.fillPath(path, QBrush(sheen))
            if self._glow and block in self._changed:
                flash = QColor(*style.edge)
                flash.setAlpha(round(60 * self._glow))
                painter.fillPath(path, flash)
            if style.hatch is not None:
                painter.save()
                painter.setClipPath(path)
                self._paint_hatch(painter, face, style)
                painter.restore()
            if block.glyph.strip() and block.show_label and cell >= LABEL_MIN_PX:
                self._paint_label(painter, rect, style, block.glyph)

        theme = chrome(self._dark)
        if self._pss_apps and block.app_id in self._pss_apps:
            pulse = QColor(theme.accent)
            pulse.setAlpha(round(210 * self._pulse.currentValue()))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(pulse, 2.0))
            painter.drawRoundedRect(face.adjusted(1, 1, -1, -1), radius, radius)
        if block.key in (self._hover_key, self._legend_hover, self._selected_region):
            selected = block.key == self._selected_region
            painter.setPen(QPen(QColor(theme.accent if selected else theme.ink), 1.8 if selected else 1.25))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(face, radius, radius)

    def _paint_free(self, painter: QPainter, rect: QRectF, cell: float) -> None:
        """Untouched memory is drawn as empty sockets, not as a colored block.

        A recess per cell is what makes "nothing is allocated here" readable at a glance; a flat
        color would be just another region, and the grid alone was invisible on a dark module.
        """
        theme = chrome(self._dark)
        deep = QColor(theme.socket)
        rim = QColor(theme.stroke)
        x = rect.left()
        while x < rect.right() - 1.0:
            socket = QRectF(x + 1.5, rect.top() + 1.5, max(1.0, cell - 3.0),
                            max(1.0, rect.height() - 3.0))
            painter.setPen(QPen(rim, 0.8))
            painter.setBrush(QBrush(deep))
            painter.drawRoundedRect(socket, 2.5, 2.5)
            x += cell

    def _paint_hatch(self, painter: QPainter, rect: QRectF, style: Style) -> None:
        """Diagonal lines stay visible at rest; the offset drifts only under pressure."""
        if style.hatch is None:
            return
        line = QColor(*style.hatch)
        line.setAlpha(150 if not self._motion else 110 + int(70 * abs(0.5 - self._phase)))
        painter.setPen(QPen(line, 1.1))
        gap = max(4.0, self.cell_px() * 0.55)
        offset = (self._phase * gap) if self._motion else 0.0
        x = rect.left() - rect.height() + offset
        while x < rect.right():
            painter.drawLine(int(x), int(rect.bottom()), int(x + rect.height()), int(rect.top()))
            x += gap

    def _paint_label(self, painter: QPainter, rect: QRectF, style: Style, glyph: str) -> None:
        painter.save()
        side = min(rect.width(), rect.height()) * 0.76
        plate = QRectF(rect.center().x() - side / 2, rect.center().y() - side / 2, side, side)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(*style.plate)))
        painter.drawRoundedRect(plate, 2, 2)
        font = QFont(painter.font())
        font.setPixelSize(max(7, int(side * 0.78)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(*style.text))
        painter.drawText(plate, Qt.AlignmentFlag.AlignCenter, glyph.strip() or "·")
        painter.restore()

    def _style_for(self, block) -> Style:
        cached = self._styles.get(block.key)
        if cached is not None:
            return cached
        style = style_for(block.key, block.label, app_id=block.app_id,
                          is_temporary=block.is_temporary, dark=self._dark)
        self._styles[block.key] = style
        return style

    def _paint_placeholder(self, painter: QPainter) -> None:
        painter.setPen(QColor(chrome(self._dark).muted))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "reading memory…")

    # -- interaction ---------------------------------------------------------

    def block_at(self, pos) -> Block | None:
        board = self._layout
        if board is None:
            return None
        cell = self.cell_px()
        gutter = self.gutter()
        origin_y = gutter + self.module_chrome() * 0.5
        bank = int((pos.x() - gutter) // (board.cols * cell + gutter))
        col = int((pos.x() - gutter - bank * (board.cols * cell + gutter)) // cell)
        row = int((pos.y() - origin_y) // cell)
        if not 0 <= bank < board.banks or not 0 <= col < board.cols or not 0 <= row < board.rows:
            return None
        return board.block_at(bank, col, row)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        block = self.block_at(event.position().toPoint())
        key = getattr(block, "key", None)
        if key != self._hover_key:
            self._hover_key = key
            self.hovered.emit(block)
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.MouseButton.LeftButton:
            block = self.block_at(event.position().toPoint())
            if block is not None:
                if block.app_id:
                    self.clicked.emit(block.app_id)
                self.region_clicked.emit(block.key)
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._hover_key is not None:
            self._hover_key = None
            self.hovered.emit(None)
            self.update()
        super().leaveEvent(event)


# Re-exported so the window can build styles without reaching into the palette's internals.
APP_HUES = APP_PALETTE
