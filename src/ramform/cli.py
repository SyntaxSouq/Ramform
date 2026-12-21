"""Command line entry point.

v0 is CLI-first on purpose: the board geometry and the accounting are validated in text
before any Qt code exists, so the visualization logic stays toolkit-independent.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time

from ramform import __version__
from ramform.board import assign_letters, render_text
from ramform.model import Snapshot, human
from ramform.platforms import current_source
from ramform.voice import caveat, describe_app, describe_bucket, headline, health


def _source(args: argparse.Namespace):
    try:
        src = current_source(proc_root=args.proc_root)
    except NotImplementedError as exc:
        print(f"ramform: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc
    # One-shot commands have no frames to protect, so they get a fully measured board
    # instead of a throttled one. `watch` primes once and then maintains.
    prime = getattr(src, "prime", None)
    if callable(prime) and not args.no_prime:
        prime()
    return src


def cmd_snapshot(args: argparse.Namespace) -> int:
    src = _source(args)
    snap = src.capture()
    print(render_text(snap, width=args.width))
    if args.plain:
        print(_plain(snap))
    if args.explain:
        print("\n  where every byte went:")
        for bucket in snap.buckets:
            print(f"   - {describe_bucket(bucket)}")
        if snap.unaccounted:
            share = abs(snap.unaccounted) / snap.total if snap.total else 0.0
            if snap.unaccounted < 0:
                # Not a gap to fill: the kernel's named counters explain slightly more than
                # MemTotal holds, so saying "unaccounted: -31 MiB" would be wrong twice over.
                print(f"   - overlap: {human(-snap.unaccounted)} ({share:.2%}) is counted twice "
                      f"by the kernel's own counters and has nowhere left to go on the board")
            else:
                print(f"   - unaccounted: {human(snap.unaccounted)} "
                      f"({share:.2%} of physical RAM)")
        work = getattr(src, "work", None) or getattr(src, "cost", None)
        if work is not None:
            print(f"\n  producing this board cost the collector {work.total_ms:.1f} ms: "
                  f"{work.swept} app processes measured, {work.queued} still queued")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    if args.once:
        return cmd_snapshot(args)
    src = _source(args)
    try:
        while True:
            snap = src.capture()
            sys.stdout.write("\x1b[H\x1b[2J")
            print(render_text(snap, width=args.width))
            print(_plain(snap))
            print(f"\n  updated {time.strftime('%H:%M:%S')}  ·  Ctrl-C to quit")
            sys.stdout.flush()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def cmd_json(args: argparse.Namespace) -> int:
    snap = _source(args).capture()
    payload = dataclasses.asdict(snap)
    payload["caps"] = sorted(c.value for c in snap.caps)
    payload["check"] = dataclasses.asdict(snap.check())
    json.dump(payload, sys.stdout, indent=2, default=list)
    print()
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    """Open the board window. PySide6 is an optional extra, so say what to install."""
    try:
        from ramform.ui.main_window import main as gui_main
    except ImportError:
        print(
            "ramform: the board needs PySide6.\n"
            "  Install it in the same environment as ramform:\n"
            "    python -m pip install 'PySide6>=6.6'\n"
            "  Or use: uv pip install 'PySide6>=6.6'\n",
            file=sys.stderr,
        )
        return 4
    return gui_main([
        "--interval", str(args.interval),
        "--modules", str(args.modules),
        *(["--proc-root", args.proc_root] if args.proc_root else []),
        *(["--save", args.save] if args.save else []),
    ])


def _plain(snap: Snapshot) -> str:
    title, advice = health(snap)
    lines = ["", f"  {headline(snap)}", f"  Status: {title}." + (f" {advice}" if advice else ""), ""]
    letters = assign_letters(list(snap.top_apps))
    for app in snap.top_apps[:8]:
        lines.append("  " + describe_app(snap, app, letters.get(app.app_id, "?")))
    note = caveat(snap)
    if note:
        lines += ["", f"  Note: {note}."]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ramform", description=__doc__)
    parser.add_argument("--version", action="version", version=f"ramform {__version__}")
    parser.add_argument("--proc-root", default=None, help="read a captured /proc tree instead")
    parser.add_argument(
        "--no-prime", action="store_true", help="skip the up-front per-process read (live mode only)"
    )
    parser.add_argument("--width", type=int, default=72)

    # Repeating the global flags on every subcommand, with SUPPRESS defaults so a subcommand
    # that was not given one leaves the outer value alone. `ramform --width 40 snapshot` and
    # `ramform snapshot --width 40` both work; an interface that rejects one of them at
    # random is the kind of thing that makes a non-technical user give up.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--proc-root", default=argparse.SUPPRESS)
    common.add_argument("--no-prime", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--width", type=int, default=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="command")

    p_snap = sub.add_parser("snapshot", help="print one board", parents=[common])
    p_snap.add_argument("--plain", action="store_true", help="Simple-mode wording")
    p_snap.add_argument("--explain", action="store_true", help="per-bucket breakdown")
    p_snap.set_defaults(func=cmd_snapshot)

    p_watch = sub.add_parser("watch", help="refresh the board continuously", parents=[common])
    p_watch.add_argument("--interval", type=float, default=1.0)
    p_watch.add_argument("--once", action="store_true")
    # `watch --once` hands over to cmd_snapshot, and the live loop always prints the plain
    # wording, so the same flags exist here with the loop's behaviour as the default.
    p_watch.add_argument("--plain", action="store_true", default=True)
    p_watch.add_argument("--explain", action="store_true")
    p_watch.set_defaults(func=cmd_watch)

    p_json = sub.add_parser("json", help="dump the snapshot as JSON", parents=[common])
    p_json.set_defaults(func=cmd_json)

    p_gui = sub.add_parser("gui", help="open the RAM board window", parents=[common])
    p_gui.add_argument("--interval", type=float, default=1.0)
    p_gui.add_argument("--modules", type=int, default=0, help="logical modules (2 if unset)")
    p_gui.add_argument("--save", metavar="PNG", default=None,
                       help="paint the first board to a file and exit")
    p_gui.set_defaults(func=cmd_gui)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args((sys.argv[1:] if argv is None else argv) + ["snapshot", "--plain"])
    try:
        return args.func(args)
    except OSError as exc:
        print(f"ramform: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
