"""The Qt layer, kept optional.

``ramform snapshot`` has to work on a machine with no GUI packages installed, so nothing in
this package's import line may pull in PySide6 — the toolkit is imported by the modules
below when the GUI actually starts, and :func:`run_gui` is the only entry point.

Two modules are deliberately Qt-free and unit-tested without a display:

* :mod:`ramform.ui.geometry` — cells to rectangles.
* :mod:`ramform.ui.palette` — colors and textures as plain RGBA tuples.
"""

from __future__ import annotations

__all__ = ["run_gui"]


def run_gui(argv: list[str] | None = None) -> int:
    """Start the board window. Imported lazily so the core never needs PySide6."""
    from ramform.ui.main_window import main

    return main(argv)
