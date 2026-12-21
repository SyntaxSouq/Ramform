"""Collector thread: the only place the GUI touches the operating system.

The paint must never wait on a read. On Linux one exact per-process measurement costs 5-19 ms
and cannot be interrupted, so a GUI that captured inside the event loop would stall the window
for the length of a kernel read. The worker lives on its own thread and posts finished
snapshots across; the interface only ever handles an immutable :class:`Snapshot` that is already
complete.

Two details are load-bearing:

* the sleep between frames is a :class:`threading.Event` wait, not ``msleep``, so
  :meth:`Collector.stop` interrupts it instead of joining up to a full interval later;
* a capture that raises reports trouble and leaves the previous frame on screen. A blank board
  would read as "this machine has no memory", which is the worst thing this picture can say.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QThread, Signal, Slot

from ramform.model import Snapshot
from ramform.platforms.base import MemorySource


class CollectWorker(QObject):
    """Runs the source's ``capture()`` on whatever thread it was moved to."""

    frame = Signal(object)  # Snapshot
    trouble = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        source: MemorySource,
        *,
        interval: float = 1.0,
        prime: bool = True,
        interactive: bool = True,
        max_frames: int = 0,
    ) -> None:
        super().__init__()
        self._source = source
        self._interval = max(0.05, interval)
        self._prime = prime
        self._interactive = interactive
        self._max_frames = max_frames
        self._wake = threading.Event()

    @Slot()
    def run(self) -> None:
        self._prepare()
        delay = getattr(self._source, "capture_delay", None) if self._interactive else None
        frames = 0
        while not self._wake.is_set():
            try:
                snap = self._source.capture()
            except Exception as exc:  # noqa: BLE001 - the frame we have beats the error we don't
                self.failed.emit(str(exc))
                return
            self.frame.emit(snap)
            frames += 1
            if self._max_frames and frames >= self._max_frames:
                return
            interval = delay(self._interval) if callable(delay) else self._interval
            self._wake.wait(interval if isinstance(interval, (int, float)) else self._interval)

    def _prepare(self) -> None:
        if not self._prime:
            return
        priming = getattr(self._source, "prime_live", None) if self._interactive else None
        if not callable(priming):
            priming = getattr(self._source, "prime", None)
        if not callable(priming):
            return
        try:
            priming()
        except Exception as exc:  # noqa: BLE001 - an unmeasured board is still an honest board
            self.trouble.emit(f"first measurement incomplete: {exc}")

    def stop(self) -> None:
        """Called from the GUI thread on purpose: it only sets a flag, which is what makes the
        wait above interruptible."""
        self._wake.set()


class Collector(QObject):
    """Owns the worker and its thread, so the window never manages a QThread."""

    snapshot = Signal(object)
    trouble = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        source: MemorySource,
        *,
        interval: float = 1.0,
        prime: bool = True,
        interactive: bool = True,
        max_frames: int = 0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._source = source
        self.worker = CollectWorker(
            source, interval=interval, prime=prime, interactive=interactive, max_frames=max_frames,
        )
        self.worker_thread = QThread(self)
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.frame.connect(self._accept)
        self.worker.trouble.connect(self.trouble)
        self.worker.failed.connect(self.trouble)
        self.worker.failed.connect(self.failed)
        self.last: Snapshot | None = None

    def _accept(self, snap: Snapshot) -> None:
        self.last = snap
        self.snapshot.emit(snap)

    @property
    def cost(self):
        """What the collector has spent so far, when the platform reports it."""
        return getattr(self._source, "work", None) or getattr(self._source, "cost", None)

    def start(self) -> None:
        if not self.worker_thread.isRunning():
            self.worker_thread.start()

    def stop(self, wait_ms: int = 5000) -> bool:
        self.worker.stop()
        self.worker_thread.quit()
        return self.worker_thread.wait(wait_ms)
