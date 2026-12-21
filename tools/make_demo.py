"""Render a short animated demo of the live board into a GIF.

The board is most convincing in motion: the collector primes per-app PSS over the
first seconds (regions sharpen from upper bounds to measured), the cache hatch
shimmers while the kernel is reclaiming, and the legend re-sorts as apps grow.
This tool grabs consecutive frames from the offscreen GUI while that happens and
stitches them with ffmpeg using a two-pass palette so the colours stay crisp at a
small file size.

Requires the optional [gui] extra (PySide6) and ``ffmpeg`` on PATH:

    QT_QPA_PLATFORM=offscreen python tools/make_demo.py --out assets/demo.gif

The captured frames are the real rendered window, so the demo shows exactly what
``ramform gui`` paints — no fabricated data.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _capture_frames(window, frames_dir: Path, count: int, step_ms: int) -> int:
    """Grab ``count`` window frames ``step_ms`` apart; return how many were written."""
    from PySide6.QtTest import QTest

    written = 0
    for index in range(count):
        QTest.qWait(step_ms)
        path = frames_dir / f"f{index:03d}.png"
        if window.grab().save(str(path)):
            written += 1
    return written


def _stitch(frames_dir: Path, out: Path, fps: float, width: int) -> None:
    """Two-pass ffmpeg encode: build a palette, then apply it to an animated GIF."""
    palette = frames_dir / "palette.png"
    scaled = f"scale={width}:-1:flags=lanczos"
    series = str(frames_dir / "f%03d.png")

    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", f"{fps}", "-i", series,
            "-vf", f"{scaled},palettegen=stats_mode=diff", str(palette),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", f"{fps}", "-i", series, "-i", str(palette),
            "-lavfi", f"{scaled}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3",
            str(out),
        ],
        check=True,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="assets/demo.gif", help="destination GIF path")
    ap.add_argument("--frames", type=int, default=48, help="number of frames to capture")
    ap.add_argument("--fps", type=float, default=12.0, help="playback frame rate")
    ap.add_argument("--width", type=int, default=1100, help="window width to render")
    ap.add_argument("--height", type=int, default=640, help="window height to render")
    ap.add_argument("--interval", type=float, default=0.4, help="collector refresh seconds")
    ap.add_argument("--gif-width", type=int, default=900, help="scaled GIF width")
    ap.add_argument("--proc-root", default=None, help="replay a captured /proc tree")
    args = ap.parse_args(argv)

    if shutil.which("ffmpeg") is None:
        print("ramform: ffmpeg is required to build the demo GIF.", file=sys.stderr)
        return 2

    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest

    from ramform.platforms import current_source
    from ramform.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("ramform")

    source = current_source(proc_root=args.proc_root) if args.proc_root else None
    window = MainWindow(source, interval=args.interval, banks=2)
    window.resize(args.width, args.height)
    window.show()
    QTest.qWaitForWindowExposed(window)
    QTest.qWait(1200)  # let the first snapshots land before recording

    frames_dir = Path(tempfile.mkdtemp(prefix="ramform-demo-"))
    try:
        count = _capture_frames(window, frames_dir, args.frames, int(1000 / args.fps))
        if count < 2:
            print("ramform: not enough frames were captured.", file=sys.stderr)
            return 1
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        _stitch(frames_dir, out, args.fps, args.gif_width)
        print(f"wrote {out} ({count} frames @ {args.fps:g} fps)")
    finally:
        window.close()
        shutil.rmtree(frames_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
