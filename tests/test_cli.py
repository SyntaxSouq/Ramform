"""CLI wording tests.

Until the Qt board exists the command line *is* the interface, so the sentences that admit
what the collector could not measure are asserted here instead of eyeballed in a terminal.
"""

from __future__ import annotations

import sys
from dataclasses import replace

import ramform.cli as cli
from ramform.model import (
    AppUsage,
    Bucket,
    BucketKind,
    Cap,
    Pressure,
    PressureKind,
    Reclaim,
    Snapshot,
)
from ramform.platforms.linux import TickCost

MIB = 1024**2
GIB = 1024**3


def make_snapshot(unaccounted: int) -> Snapshot:
    buckets = (
        Bucket(BucketKind.APP_OWN, 3 * GIB, Reclaim.VIA_SWAP, "apps"),
        Bucket(BucketKind.FILE_CACHE, 3 * GIB, Reclaim.INSTANT, "cache"),
        Bucket(BucketKind.FREE, 2 * GIB, Reclaim.NEVER, "free"),
    )
    return Snapshot(
        ts=1.0,
        total=sum(b.nbytes for b in buckets) + unaccounted,
        buckets=buckets,
        apps=(AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=200 * MIB),),
        pressure=Pressure(PressureKind.PSI, some_avg10=0.2),
        available=4 * GIB,
        caps=frozenset({Cap.PER_APP_TEMPORARY, Cap.PSI}),
        unaccounted=unaccounted,
        platform="linux",
    )


class FakeSource:
    """Stands in for an adapter, including the optional `work` extension the CLI reads."""

    name = "linux"
    capabilities = frozenset({Cap.PER_APP_TEMPORARY})

    def __init__(self, snapshot: Snapshot, work: TickCost | None = None) -> None:
        self.snapshot = snapshot
        self.cost = TickCost()
        self.work = work or TickCost()

    def capture(self) -> Snapshot:
        return self.snapshot


def run_snapshot(monkeypatch, capsys, snapshot, work=None):
    monkeypatch.setattr(cli, "current_source", lambda **_: FakeSource(snapshot, work))
    assert cli.main(["snapshot", "--plain", "--explain"]) == 0
    return capsys.readouterr().out


def test_global_flags_work_on_either_side_of_the_subcommand():
    """Both orders have to parse. Argparse's default behaviour accepts them but lets the
    subparser reset the outer value, which shows up as `--width` silently doing nothing."""
    parser = cli.build_parser()
    assert parser.parse_args(["--width", "40", "snapshot"]).width == 40
    assert parser.parse_args(["snapshot", "--width", "40"]).width == 40
    assert parser.parse_args(["--proc-root", "/tmp/x", "snapshot"]).proc_root == "/tmp/x"
    assert parser.parse_args(["snapshot"]).proc_root is None
    assert parser.parse_args(["snapshot", "--no-prime"]).no_prime is True
    assert parser.parse_args(["snapshot"]).no_prime is False
    assert parser.parse_args(["watch", "--once"]).plain is True


def test_a_positive_residual_is_reported_as_unaccounted(monkeypatch, capsys):
    out = run_snapshot(monkeypatch, capsys, make_snapshot(20 * MIB))
    assert "unaccounted: 20 MiB" in out
    assert "overlap" not in out


def test_a_negative_residual_is_reported_as_an_overlap_not_a_gap(monkeypatch, capsys):
    """"-30 MiB unaccounted" would be wrong twice over: nothing is missing, something is
    counted twice. The wording has to carry that or the Technical view misleads people."""
    out = run_snapshot(monkeypatch, capsys, make_snapshot(-30 * MIB))
    assert "overlap: 30 MiB" in out
    assert "unaccounted:" not in out
    assert "invariant problems" not in out


def test_the_cost_line_reports_cumulative_work_not_the_last_tick(monkeypatch, capsys):
    """A one-shot reading is prime plus one tick. Reporting only the tick claimed the board
    had measured nothing when 99 processes had just been read."""
    out = run_snapshot(
        monkeypatch,
        capsys,
        make_snapshot(16 * MIB),
        work=TickCost(scan_ms=12.0, sweep_ms=360.0, group_ms=2.0, swept=99, queued=21),
    )
    assert "374.0 ms" in out
    assert "99 app processes measured, 21 still queued" in out


def test_watch_once_only_initializes_one_source(monkeypatch, capsys):
    calls = []

    def source(**kwargs):
        calls.append(kwargs)
        return FakeSource(make_snapshot(0))

    monkeypatch.setattr(cli, "current_source", source)
    assert cli.main(["watch", "--once"]) == 0
    assert len(calls) == 1
    assert "RAM" in capsys.readouterr().out


def test_implicit_snapshot_preserves_invoked_flags_and_reports_missing_total(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["ramform", "--proc-root", str(tmp_path)])
    assert cli.main() == 1
    assert "no valid MemTotal" in capsys.readouterr().err


def test_unreported_available_memory_is_never_shown_as_zero(monkeypatch, capsys):
    out = run_snapshot(monkeypatch, capsys, replace(make_snapshot(0), available=None))
    assert "available not reported" in out
    assert "Available RAM not reported" in out


def test_gui_install_hint_works_without_a_ramform_index_release(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "ramform.ui.main_window", None)
    assert cli.main(["gui"]) == 4
    err = capsys.readouterr().err
    assert "python -m pip install 'PySide6>=6.6'" in err
    assert "uv pip install 'PySide6>=6.6'" in err
