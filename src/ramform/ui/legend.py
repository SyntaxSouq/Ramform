"""Native list semantics with an independent pointer highlight."""

from PySide6.QtCore import QEvent, QPoint, Signal
from PySide6.QtWidgets import QListWidget


class LegendList(QListWidget):
    hovered = Signal(object)  # QListWidgetItem | None

    def __init__(self) -> None:
        super().__init__()
        self._pointer: QPoint | None = None
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.verticalScrollBar().valueChanged.connect(self.refresh_hover)

    def refresh_hover(self) -> None:
        self.hovered.emit(self.itemAt(self._pointer) if self._pointer is not None else None)

    def viewportEvent(self, event) -> bool:  # noqa: N802 - Qt naming
        if event.type() == QEvent.Type.MouseMove:
            self._pointer = event.position().toPoint()
            self.refresh_hover()
        elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
            self._pointer = None
            self.refresh_hover()
        return super().viewportEvent(event)
