"""Render the SVG master for the repository and the desktop package.

Run with the GUI extra installed: python tools/render_logo.py
"""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    svg = ROOT / "assets/logo.svg"
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise SystemExit(f"Cannot read {svg}")
    image = QImage(512, 512, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
    png = svg.with_suffix(".png")
    if not image.save(str(png)):
        raise SystemExit(f"Cannot write {png}")
    (ROOT / "src/ramform/ui/logo.png").write_bytes(png.read_bytes())


if __name__ == "__main__":
    main()
