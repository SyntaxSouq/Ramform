"""Drive every function a person can touch, against the machine's live memory.

The pytest suite proves the parts against fixtures. This proves the whole running application: it
starts the real collector on the real /proc, sends real mouse events at the real widget, and checks
what came back. A function that only works on a fixture is not working.

Two of the checks compare two frames built from the *same* snapshot instead of two live grabs. That
is deliberate: a tick lands between any two grabs, memory moves, and the check would then be
measuring the machine rather than the code.

Usage:
    QT_QPA_PLATFORM=offscreen python tools/checklist.py      # headless
    python tools/checklist.py --show                          # on your actual desktop
    python tools/checklist.py --shot board.png                # also save what it saw
    python tools/checklist.py --show --about-shot about.png   # also save the About dialog
    python tools/checklist.py --show --technical-shot dev.png  # save Technical at 800×600
    python tools/checklist.py --show --light-shot light.png    # save light Technical at 800×600
"""

from __future__ import annotations

import os
import sys
import tempfile
from time import monotonic

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, "src")

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QThread, QTimer  # noqa: E402
from PySide6.QtGui import QImage, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox, QWidget  # noqa: E402

from ramform.cli import build_parser  # noqa: E402
from ramform.ui.frame import build_frame, legend_lines, painted_bytes, rebuild  # noqa: E402
from ramform.ui.geometry import UNKNOWN_KEY  # noqa: E402
from ramform.ui.main_window import REGION_ROLE, MainWindow  # noqa: E402
from ramform.ui.readouts import hardware_total  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, condition, detail: str = "") -> bool:
    ok = bool(condition)
    RESULTS.append((ok, name, detail))
    print(f"  [{'ok ' if ok else 'FAIL'}] {name}"
          + (f"   {detail}" if detail else ""), flush=True)
    return ok


def hover(board_widget, point: QPoint) -> None:
    """Move the pointer with a real Qt event rather than a warped cursor.

    ``QTest.mouseMove`` asks the window system to move the hardware cursor, which Wayland refuses
    without the pointer-warp-v1 protocol. On a real desktop the hover state would then never change
    and the check would be measuring the compositor instead of the application.
    """
    event = QMouseEvent(
        QEvent.Type.MouseMove, QPointF(point), board_widget.mapToGlobal(point),
        Qt.MouseButton.NoButton, Qt.MouseButtons.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(board_widget, event)


def snapshots_arrived(window: MainWindow, count: int = 1, timeout_ms: int = 60_000) -> tuple[int, float]:
    """Let the collector thread do its work on the real machine, and report what actually came.

    Returning the count rather than a bool is the point: "no snapshot" and "one snapshot in 30 s"
    are different failures, and only one of them is the application being broken.
    """
    seen = 0
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def bump(_snap):
        nonlocal seen
        seen += 1
        if seen >= count:
            loop.quit()

    # A Python polling loop around QTest.qWait can hold the GIL and starve the collector.
    # Let Qt idle normally, as it does when a person opens the application.
    window.collector.snapshot.connect(bump)
    start = monotonic()
    timeout.start(timeout_ms)
    loop.exec()
    timeout.stop()
    window.collector.snapshot.disconnect(bump)
    return seen, monotonic() - start


def grab(widget: QWidget) -> QImage:
    """A comparable bitmap of what is actually on screen."""
    return widget.grab().toImage()


def painted_differences(a: QImage, b: QImage) -> int:
    """How many pixels two grabs disagree on. A cheap way to ask 'did anything happen?'."""
    if a.size() != b.size():
        return -1
    return sum(
        1
        for y in range(0, a.height(), 4)
        for x in range(0, a.width(), 4)
        if a.pixel(x, y) != b.pixel(x, y)
    )


def distinct_colors(image: QImage, stride: int = 11) -> int:
    return len({image.pixel(x, y)
                for y in range(0, image.height(), stride)
                for x in range(0, image.width(), stride)})


def board_tiles(f) -> bool:
    """Every cell claimed, and the numbers on it sum to the machine."""
    layout = f.layout
    return (sum(b.span for b in layout.blocks) == layout.total_cells
            and painted_bytes(f) == f.snapshot.total)


def drawn_keys(f) -> set[str]:
    """Which regions the grid actually has room for, read back from the blocks."""
    return {b.key for b in f.layout.blocks} - {UNKNOWN_KEY}


def theme_moves_nothing(window: MainWindow) -> tuple[bool, str]:
    """Flip the theme on the frame on screen and diff the picture the other theme would draw.

    :func:`ramform.ui.frame.rebuild` is the seam the window itself uses, so this is testing the
    real path: a cosmetic setting that resized, recoloured or renamed a region would be a data bug
    wearing a theme's clothes.
    """
    frozen = window.frame
    flipped = rebuild(frozen, dark=not window.board.is_dark)

    def shape(f):
        return [(b.key, b.bank, b.row, b.col, b.span) for b in f.layout.blocks]

    same_board = shape(frozen) == shape(flipped)
    same_rows = [i.key for i in frozen.legend] == [i.key for i in flipped.legend]
    same_bytes = frozen.bytes_by_key == flipped.bytes_by_key
    detail = f"{len(frozen.layout.blocks)} blocks, {len(frozen.legend)} rows"
    if not same_bytes:
        detail += " -- bytes changed"
    return same_board and same_rows and same_bytes, detail


def resize_contract(window: MainWindow) -> tuple[set[str], set[str], list[str]]:
    """One snapshot, drawn on a fine grid and on a coarse one.

    The list must name the same regions at both sizes and both boards must tile exactly. A region
    is allowed to lose its *cells* -- on an 11 GB machine an 8-cell board puts every cell worth
    1.4 GB -- but not its row, because the list is the accessible alternative to the picture.
    """
    snapshot = window.frame.snapshot
    wide = build_frame(snapshot, cols=48, rows=10, banks=2, dark=True)
    small = build_frame(snapshot, cols=8, rows=3, banks=2, dark=True)
    complaints = []
    for name, f in (("wide", wide), ("coarse", small)):
        if not board_tiles(f):
            complaints.append(f"{name} board does not tile the machine")
        if {i.key for i in f.legend if i.drawn} != drawn_keys(f):
            complaints.append(f"{name}: list and picture disagree about what is drawn")
    return {i.key for i in wide.legend}, {i.key for i in small.legend}, complaints


def open_help(window: MainWindow) -> tuple[bool, str]:
    """Press the Help action and read the dialog.

    ``QMessageBox.information`` is modal: it runs its own event loop, so the dialog has to be
    caught from inside that loop instead of looked for once the call returns.
    """
    found: list[str] = []

    def catch() -> None:
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, QMessageBox):
                found.append(f"{widget.text()} {widget.informativeText()}")
                widget.done(0)
                return
        QTimer.singleShot(30, catch)

    QTimer.singleShot(30, catch)
    window._explain()
    QTest.qWait(200)
    return bool(found), " ".join(found)[:2000]


def check_about(window: MainWindow, shot: str | None) -> None:
    mark = window.findChild(QLabel, "brandMark")
    check("the DIMM logo renders in the header and window icon",
          mark is not None and distinct_colors(grab(mark), stride=3) > 12
          and not window.windowIcon().pixmap(128, 128).isNull())

    menu_actions = window.menuBar().actions()
    help_menu = next((action.menu() for action in menu_actions if action.text() == "Help"), None)
    if help_menu is not None:
        about = next((action for action in help_menu.actions() if action.text() == "About ramform"), None)
        if about is not None:
            about.trigger()
            QApplication.processEvents()
    dialog = window.findChild(QDialog, "aboutDialog")
    if not check("Help → About ramform opens the About dialog",
                 dialog is not None and dialog.isVisible() and dialog.windowTitle() == "About ramform"):
        return
    labels = [label.text() for label in dialog.findChildren(QLabel)]
    check("About shows the project description and credits SyntaxSouq",
          "ramform" in labels and "Developed by SyntaxSouq" in labels
          and "Real-time RAM visualizer — your memory as a board of RAM" in labels)
    link = dialog.findChild(QLabel, "developerLink")
    check("the GitHub profile is a clickable and keyboard-accessible link",
          link is not None and 'href="https://github.com/SyntaxSouq"' in link.text()
          and link.openExternalLinks() and bool(link.textInteractionFlags()
                                                & Qt.TextInteractionFlag.LinksAccessibleByKeyboard))
    mark = dialog.findChild(QLabel, "aboutMark")
    check("the DIMM logo renders in About", mark is not None and distinct_colors(grab(mark), stride=3) > 12)
    if shot:
        check("the About dialog can be saved for a human to look at", dialog.grab().save(shot), shot)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    check("Escape closes About and returns to the board", not dialog.isVisible() and window.isVisible())


def check_exploration(window: MainWindow, shot: str | None, light_shot: str | None) -> None:
    print("hardware and exploration")
    snap = window.frame.snapshot
    total, basis = hardware_total(snap)
    check("the header distinguishes installed RAM from OS-visible RAM",
          window._ram_total.text() == total and window._ram_basis.text() == basis, f"{total} {basis}")
    inventory = snap.inventory
    check("slot details are reported or explicitly unavailable",
          (window._slot_details.isVisible() and "Slot 1" in window._slot_summary.text())
          if inventory and inventory.slots else "Per-slot details unavailable" in window._slot_summary.text())
    QApplication.sendEvent(window.board, QEvent(QEvent.Type.Leave))
    QApplication.sendEvent(window.legend.viewport(), QEvent(QEvent.Type.Leave))
    for dark in (False, True):
        window.set_theme(dark)
        for technical in (False, True):
            QTest.mouseClick(window.mode_group.button(int(technical)), Qt.MouseButton.LeftButton)
            window.resize(800, 600)
            QTest.qWait(300)
            check(f"800×600 remains usable in {'dark' if dark else 'light'} "
                  f"{'Technical' if technical else 'Simple'} mode",
                  (window.width(), window.height()) == (800, 600)
                  and window.legend.viewport().height() >= 65 and window.board.height() >= 150
                  and window.details.isVisible() == technical,
                  f"{window.width()}×{window.height()}, legend {window.legend.viewport().height()} px")
            if light_shot and not dark and technical:
                os.makedirs(os.path.dirname(os.path.abspath(light_shot)), exist_ok=True)
                check("the 800×600 light Technical view can be saved",
                      window.grab().save(light_shot), light_shot)
    copy = window.details.toPlainText()
    check("Technical shows PSI, faults, swap, THP, sweep progress and logical board fill",
          all(name in copy for name in ("PSI some", "PSI full", "page faults", "Swap in", "Swap used",
                                       "Transparent huge pages", "Last full PSS sweep", "Board module 01")))
    row = window._legend_rows.get("cache:system") or window.legend.item(0)
    window.legend.scrollToItem(row)
    point = window.legend.visualItemRect(row).center()
    key = row.data(REGION_ROLE)
    hover(window.legend.viewport(), point)
    check("hovering the legend highlights a region without selecting it",
          window.board._legend_hover == key and window.board.selected_region is None, key)
    QTest.mouseClick(window.legend.viewport(), Qt.MouseButton.LeftButton, pos=point)
    selected = window.legend.currentItem()
    check("clicking a legend swatch or row opens its byte count and explanation",
          selected is not None and selected.data(REGION_ROLE) == window.board.selected_region == key
          and " bytes" in window.region_readout.toPlainText())
    window.legend.setFocus()
    QTest.keyClick(window.legend, Qt.Key.Key_Tab)
    check("Tab moves from the selected row to the region readout",
          window.focusWidget() is window.region_readout)
    QTest.keyClick(window.region_readout, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
    check("Shift+Tab returns from the readout to the legend", window.focusWidget() is window.legend)
    QTest.keyClick(window.legend, Qt.Key.Key_Up if window.legend.currentRow() else Qt.Key.Key_Down)
    selected = window.legend.currentItem()
    check("keyboard selection keeps the board and native accessible text in step",
          selected is not None and selected.data(REGION_ROLE) == window.board.selected_region != key
          and selected.data(Qt.ItemDataRole.AccessibleDescriptionRole) == window.region_readout.toPlainText())
    QTest.keyClick(window.legend, Qt.Key.Key_Return)
    check("Enter activates the legend row and focuses its readout",
          window.focusWidget() is window.region_readout)
    if shot:
        app_key = next((item.key for item in window.frame.legend if item.app_id and item.exact), None)
        if app_key is not None:
            window._focus_region(app_key)
        QApplication.sendEvent(window.legend.viewport(), QEvent(QEvent.Type.Leave))
        QApplication.sendEvent(window.board, QEvent(QEvent.Type.Leave))
        os.makedirs(os.path.dirname(os.path.abspath(shot)), exist_ok=True)
        check("the 800×600 Technical view can be saved", window.grab().save(shot), shot)
    window._focus_app(None)
    window.set_technical(False)
    window.resize(1100, 640)
    QTest.qWait(200)


def main() -> int:
    show = "--show" in sys.argv
    shot = None
    if "--shot" in sys.argv:
        shot = sys.argv[sys.argv.index("--shot") + 1]
    about_shot = sys.argv[sys.argv.index("--about-shot") + 1] if "--about-shot" in sys.argv else None
    tech_shot = sys.argv[sys.argv.index("--technical-shot") + 1] if "--technical-shot" in sys.argv else None
    light_shot = sys.argv[sys.argv.index("--light-shot") + 1] if "--light-shot" in sys.argv else None
    if show:
        os.environ.pop("QT_QPA_PLATFORM", None)
    app = QApplication(sys.argv)
    app.setApplicationName("ramform")

    window = MainWindow(interval=0.5, banks=2)
    window.resize(1100, 640)
    window.show()
    QTest.qWaitForWindowExposed(window)

    print("collector")
    seen, seconds = snapshots_arrived(window, 2)
    check("live snapshots keep arriving from the real /proc", seen >= 2,
          f"{seen} snapshots in {seconds:.1f} s")
    # One frame, read once: every claim below is about that frame's own numbers, because a tick
    # landing mid-check would compare a board against yesterday's machine.
    f = window.frame
    if f is None:
        print("no board to check against; stopping")
        return 1
    snap = f.snapshot
    report = snap.check()
    check("the live snapshot satisfies its own invariants", report.ok,
          "; ".join(report.problems))
    check("the accounting residual stays inside the honesty band",
          abs(snap.unaccounted) / max(snap.total, 1) < 0.05,
          f"residual {abs(snap.unaccounted) / max(snap.total, 1):.2%} of {snap.total / 1024**2:.0f} MiB")
    check("applications were grouped, not listed per process", len(snap.apps) > 3,
          f"{len(snap.apps)} apps")
    board = window.board.board()
    check("the board has regions to draw", board is not None and len(board.blocks) > 10,
          f"{len(board.blocks) if board else 0} blocks")
    listed = sum(i.nbytes for i in f.legend)
    measured = sum(i.nbytes for i in f.legend if i.exact)
    check("the rows that were actually measured never over-claim the machine",
          measured <= snap.total,
          f"{measured / 1024**3:.2f} GiB measured of {snap.total / 1024**3:.2f} GiB OS-visible, "
          f"{len(snap.apps) - sum(1 for a in snap.apps if a.exact)} apps still bounded")
    row_text = legend_lines(f)
    bounds = [i for i in f.legend if not i.exact]
    check("a region that is only an upper bound says so in the list",
          all("up to" in row_text[f.legend.index(item)] for item in bounds),
          f"{len(bounds)} of {len(f.legend)} rows are bounds, {(listed - measured) / 1024**2:.0f} MiB "
          "of the list is not measured yet")
    # The two reasons a row is bounded differ in time, and only one of them rewards waiting.
    foreign = [i for i in f.legend if i.foreign]
    pending_rows = [i for i in f.legend if not i.exact and not i.permission_bounded]
    check("a bound that permission keeps is worded as a permission gap, not as a timer",
          all("another user" in row_text[f.legend.index(i)]
              and "still measuring" not in row_text[f.legend.index(i)] for i in foreign),
          f"{len(foreign)} rows belong to other users, {len(pending_rows)} are still being read")
    pending = sum(1 for a in snap.top_apps if not a.exact and not a.permission_bounded)
    check("the status bar only promises measuring for rows the sweep will refine",
          ("still being measured" in window.foot.text()) == (pending > 0),
          f"{pending} pending · {window.foot.text()}")

    print("picture")
    before = grab(window)
    check("the window paints a real picture, not a blank", distinct_colors(before) > 12,
          f"{before.width()}x{before.height()}, {distinct_colors(before)} colors sampled")
    check("the board itself carries several regions",
          distinct_colors(grab(window.board)) > 8,
          f"{distinct_colors(grab(window.board))} distinct colors")
    check("the board tiles every cell of every module", board_tiles(window.frame))

    print("modes")
    window.set_technical(False)
    QTest.qWait(400)
    simple_title, simple_details = window.title.text(), window.details.toPlainText()
    window.set_technical(True)
    QTest.qWait(400)
    tech_title, tech_details = window.title.text(), window.details.toPlainText()
    check("Simple and Technical word the same machine differently",
          simple_title != tech_title, f"{simple_title!r} vs {tech_title!r}")
    check("Technical mode reveals accounting the Simple mode hides",
          len(tech_details) > len(simple_details) and "marks:" in tech_details,
          f"{len(tech_details)} chars vs {len(simple_details)}")
    check("the mark key appears in the technical details",
          all(mark in tech_details for mark in ("*", "+", ".", "K", "S", "T")))
    frame_now = window.frame
    check("every region the board drew has a row in the list",
          {i.key for i in frame_now.legend if i.drawn} == drawn_keys(frame_now),
          f"{len(frame_now.legend)} rows, {len(drawn_keys(frame_now))} drawn regions")
    window.set_technical(False)
    QTest.qWait(300)

    print("theme")
    window.set_theme(True)
    QTest.qWait(400)
    dark = grab(window)
    window.set_theme(False)
    QTest.qWait(400)
    light = grab(window)
    check("switching theme changes the picture", painted_differences(dark, light) > 50,
          f"{painted_differences(dark, light)} sampled pixels differ")
    quiet, detail = theme_moves_nothing(window)
    window.set_theme(True)
    QTest.qWait(400)
    check("a theme change moves no bytes", quiet, detail)
    frame_now = window.frame
    undrawn = [i for i in frame_now.legend if not i.drawn]
    lines = legend_lines(frame_now)
    check("a region the grid cannot draw is still named in the list",
          all("too small" in lines[frame_now.legend.index(item)] for item in undrawn),
          f"{len(undrawn)} of {len(frame_now.legend)} rows are text-only at this size")

    print("modules")
    for count in (1, 2, 4):
        window._set_banks(count)
        QTest.qWait(500)
        f = window.frame
        check(f"{count} module{'s' if count > 1 else ''} draws {count} bank(s) and still tiles",
              f.layout.banks == count and board_tiles(f), f"{len(f.layout.blocks)} blocks")
    window._set_banks(2)

    print("interaction")
    board = window.board.board()
    target = next((b for b in board.blocks if b.app_id and not b.is_temporary), None)
    if target is None:
        check("there is an application region to click", False)
    else:
        rect = window.board.rect_of(target)
        point = QPoint(int(rect.center().x()), int(rect.center().y()))
        hover(window.board, point)
        QTest.qWait(200)
        hover_key = window.board._hover_key
        check("hovering a region highlights exactly that region and tints its legend row",
              hover_key == target.key == window._board_hover
              and window._legend_rows[target.key].background().style() != Qt.BrushStyle.NoBrush,
              f"{hover_key!r} vs {target.key!r}")
        tip = window.board.tooltip_for(target)
        check("the tooltip names the region and a size",
              tip and target.label.split()[0] in tip
              and any(unit in tip for unit in ("GiB", "MiB", "KiB", "B")),
              tip.replace("\n", " | ")[:90])
        QTest.mouseClick(window.board, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, point)
        QTest.qWait(200)
        check("clicking an app region selects that app",
              window.board.selected == target.app_id, f"{window.board.selected!r}")
        rows = [window.legend.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(window.legend.count())]
        check("the legend carries the app the board just selected", target.app_id in rows,
              f"{len(rows)} rows")
        window.legend.setCurrentRow(rows.index(target.app_id))
        QTest.qWait(200)
        check("selecting in the list highlights the same app on the board",
              window.board.selected == target.app_id,
              f"board says {window.board.selected!r}, list says {rows[window.legend.currentRow()]!r}")
        window._focus_app(None)
        QTest.qWait(200)
        current = window.legend.currentItem()
        wanted = (current.data(Qt.ItemDataRole.UserRole) or None) if current else None
        check("the board's highlight and the list's selection agree",
              window.board.selected == wanted, f"board {window.board.selected!r}, list {wanted!r}")

    check_exploration(window, tech_shot, light_shot)

    print("motion")
    show_menu = window.menuBar().actions()[1].menu()
    animation = show_menu.actions()[0]
    animation.trigger()
    QTest.qWait(200)
    check("turning animation off stops the shimmer timer",
          not (window._motion_timer.isActive() and window.board.wants_motion))
    animation.trigger()
    QTest.qWait(200)
    check("animation is only wanted while the machine is reclaiming",
          window.board.wants_motion == window.frame.motion,
          f"wants_motion={window.board.wants_motion}, pressure says {window.frame.motion}")

    print("geometry")
    wide, small, complaints = resize_contract(window)
    check("resizing never loses a named region", not (wide - small) and not complaints,
          f"{len(wide)} rows fine vs {len(small)} coarse"
          + (f"; {('; '.join(complaints))[:90]}" if complaints else ""))
    big = window.board.board()
    square = all(
        abs(r.width() / max(b.span, 1) - r.height()) < 0.75
        for b, r in ((b, window.board.rect_of(b)) for b in big.blocks[:40])
    )
    check("cells stay square so a small region cannot look large", square,
          f"{window.board.rect_of(big.blocks[0]).width():.1f}x"
          f"{window.board.rect_of(big.blocks[0]).height():.1f} for a 1-cell block")
    window.resize(760, 500)
    QTest.qWait(600)
    check("a real resize relays out without leaving cells empty", board_tiles(window.frame),
          f"{window.frame.layout.cols}x{window.frame.layout.rows} at 760x500")
    window.resize(1100, 640)
    QTest.qWait(600)

    print("help")
    opened, copy = open_help(window)
    check("the explanation dialog opens", opened)
    check("it explains borrowed memory and the unlettered programs",
          "*" in copy and ("spare copies" in copy or "cache" in copy.lower()),
          f"{len(copy)} chars of copy")
    check_about(window, about_shot)

    print("menus")
    menus = [a.text() for a in window.menuBar().actions()]
    check("Modules, Show and Help are all reachable",
          all(m.replace("&", "") in menus for m in ("Modules", "Show", "Help")), str(menus))

    print("accessibility")
    check("the board announces itself to assistive technology",
          window.board.accessibleName() == "Memory board"
          and len(window.board.accessibleDescription()) > 40,
          window.board.accessibleDescription()[:70])
    check("the list has an accessible name", bool(window.legend.accessibleName()),
          window.legend.accessibleName())
    check("every legend row has words a screen reader can read",
          all(window.legend.item(i).text().strip() for i in range(window.legend.count())),
          f"{window.legend.count()} rows")

    print("saving")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "board.png")
        parsed = build_parser().parse_args(["gui", "--save", path])
        check("--save is a real option on the gui subcommand", parsed.save == path, path)
        saved = MainWindow(interval=0.5, banks=2)
        saved.show()
        QTest.qWaitForWindowExposed(saved)
        snapshots_arrived(saved, 1)
        QTest.qWait(800)
        ok = saved.grab().save(path)
        check("--save writes a real PNG", ok and os.path.getsize(path) > 20_000,
              f"{os.path.getsize(path)} bytes" if os.path.exists(path) else "missing")
        saved.close()
        QTest.qWait(400)

    if shot:
        os.makedirs(os.path.dirname(os.path.abspath(shot)), exist_ok=True)
        check("the picture can be saved for a human to look at",
              window.grab().save(shot), shot)

    print("shutdown")
    thread: QThread = window.collector.worker_thread
    window.close()
    QTest.qWait(900)
    check("closing stops the collector thread", not thread.isRunning(),
          f"isRunning={thread.isRunning()}")
    check("the thread finished on its own", thread.wait(3000), "gave it 3 s")

    app.processEvents()
    failed = [name for ok, name, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} functions verified")
    if failed:
        print("FAILED: " + ", ".join(failed))
        return 1
    if show:
        print("(--show: the window closes now; run `ramform gui` to keep it open)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
