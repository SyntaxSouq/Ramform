"""Linux adapter tests, including the accounting facts measured on kernel 6.17.

The containment rules here contradict common documentation, so each one is pinned by a
test built from the live-system experiments in SPEC.md §6. If a future kernel changes
`Cached` semantics, these tests are what catch it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import conftest as cf

from ramform.model import BucketKind, PressureKind, Reclaim
from ramform.platforms.linux import (
    LinuxMemorySource,
    build_buckets,
    parse_meminfo,
    parse_psi,
    parse_smaps_rollup,
    parse_status,
    parse_vmstat,
)

MIB = 1024**2
GIB = 1024**3


# --------------------------------------------------------------------------- parsing


def test_meminfo_converts_kilobytes_to_bytes(meminfo_text):
    mi = parse_meminfo(meminfo_text)
    assert mi["MemTotal"] % 1024 == 0
    assert 1 * GIB < mi["MemTotal"] < 256 * GIB
    # The capture is 12 GB nominal, which shows as 11.6 GiB after kernel reservations.
    assert mi["MemFree"] < mi["MemTotal"]


def test_meminfo_ignores_non_numeric_lines():
    mi = parse_meminfo("MemTotal: 1 kB\nWhatever: text here\nBroken:\n")
    assert mi == {"MemTotal": 1024}


def test_vmstat_multiplies_page_counts_by_page_size():
    vs = parse_vmstat("nr_free_pages 100\nslab_reclaimable 5\n", page_size=4096)
    assert vs["nr_free_pages"] == 100 * 4096


def test_vmstat_supports_arm64_16k_pages():
    """A 16 kB page machine must not read as 4x memory. Testable from any box."""
    small = parse_vmstat("nr_anon_pages 1000\n", page_size=4096)
    big = parse_vmstat("nr_anon_pages 1000\n", page_size=16384)
    assert big["nr_anon_pages"] == 4 * small["nr_anon_pages"]


def test_event_counters_never_enter_the_buckets():
    """/proc/vmstat mixes resident page counts with cumulative event counts. Only the
    named page counters may influence the picture."""
    st = cf.base_state()
    mi = parse_meminfo(cf.meminfo_text_from(st))
    plain = parse_vmstat(cf.vmstat_text_from(st))
    noisy = dict(plain)
    noisy.update(dict.fromkeys(("pgpgin", "pswpout", "oom_kill", "pgscan"), 900 * GIB))
    a, ua = build_buckets(mi, plain)
    b, ub = build_buckets(mi, noisy)
    assert [(x.kind, x.nbytes) for x in a] == [(x.kind, x.nbytes) for x in b]
    assert ua == ub


def test_smaps_rollup_reads_the_pss_split(smaps_text):
    r = parse_smaps_rollup(smaps_text)
    assert r["Pss"] > 0
    # The differentiator: an app's own memory versus file copies it merely hosts.
    assert r["Pss_Anon"] + r["Pss_File"] + r["Pss_Shmem"] <= r["Pss"] + 4096 * 1024
    assert r["Swap"] >= 0


def test_smaps_rollup_tolerates_old_kernels_without_pss_dirty():
    r = parse_smaps_rollup("Rss: 100 kB\nPss: 90 kB\nPss_Anon: 60 kB\nPss_File: 30 kB\n")
    assert r == {
        "Rss": 100 * 1024,
        "Pss": 90 * 1024,
        "Pss_Dirty": 0,
        "Pss_Anon": 60 * 1024,
        "Pss_File": 30 * 1024,
        "Pss_Shmem": 0,
        "Swap": 0,
    }


def test_status_exposes_anon_file_shmem(status_text):
    st = parse_status(status_text)
    assert st["Name"]
    assert st["VmRSS"] == st["RssAnon"] + st["RssFile"] + st["RssShmem"]
    assert st["PPid"].isdigit()


def test_psi_parses_stall_percentages(psi_text):
    p = parse_psi(psi_text)
    assert p.kind is PressureKind.PSI
    assert p.some_avg10 is not None
    assert p.stalled_ms and p.stalled_ms > 0


def test_psi_of_a_stalled_machine():
    p = parse_psi(cf.PSI_STRESSED)
    assert p.some_avg10 == 42.31
    assert p.full_avg10 == 11.20
    assert p.health in ("strained", "thrashing")


def test_missing_psi_degrades_instead_of_guessing():
    p = parse_psi("")
    assert p.kind is PressureKind.UNAVAILABLE
    assert p.some_avg10 is None


# ---------------------------------------------------------------- tiling / bucket building


def test_buckets_tile_meminfo_total_exactly_on_synthetic_machine():
    st = cf.base_state()
    buckets, unaccounted = build_buckets(
        parse_meminfo(cf.meminfo_text_from(st)),
        parse_vmstat(cf.vmstat_text_from(st)),
    )
    total = sum(b.nbytes for b in buckets) + unaccounted
    assert total == parse_meminfo(cf.meminfo_text_from(st))["MemTotal"]
    assert unaccounted == st["unaccounted"]


def test_tmpfs_is_not_double_counted_inside_page_cache():
    """Verified live: writing to /dev/shm raised Cached and Shmem together, so Cached
    contains Shmem. A naive bucket sum would charge tmpfs twice."""
    st = cf.base_state(shmem=800 * MIB)
    buckets, _ = build_buckets(
        parse_meminfo(cf.meminfo_text_from(st)),
        parse_vmstat(cf.vmstat_text_from(st)),
    )
    sizes = {b.kind: b.nbytes for b in buckets}
    assert sizes[BucketKind.APP_TMPFS] == 800 * MIB
    assert sizes[BucketKind.FILE_CACHE] == st["cached"]  # shmem stripped out
    assert sizes[BucketKind.FILE_CACHE] + sizes[BucketKind.APP_TMPFS] <= st["cached"] + 800 * MIB


def test_buffers_are_separate_from_cached():
    st = cf.base_state(buffers=250 * MIB)
    buckets, _ = build_buckets(
        parse_meminfo(cf.meminfo_text_from(st)),
        parse_vmstat(cf.vmstat_text_from(st)),
    )
    sizes = {b.kind: b.nbytes for b in buckets}
    assert sizes[BucketKind.BLOCKDEV] == 250 * MIB


def test_reclaim_class_is_what_makes_the_picture_meaningful():
    st = cf.base_state()
    buckets, _ = build_buckets(
        parse_meminfo(cf.meminfo_text_from(st)),
        parse_vmstat(cf.vmstat_text_from(st)),
    )
    by_kind = {b.kind: b for b in buckets}
    assert by_kind[BucketKind.FILE_CACHE].reclaim is Reclaim.INSTANT
    assert by_kind[BucketKind.SLAB_RECLAIM].reclaim is Reclaim.INSTANT
    assert by_kind[BucketKind.APP_OWN].reclaim is Reclaim.VIA_SWAP
    assert by_kind[BucketKind.APP_TMPFS].reclaim is Reclaim.VIA_SWAP
    assert by_kind[BucketKind.KERNEL].reclaim is Reclaim.NEVER


def test_falls_back_to_meminfo_when_vmstat_is_unavailable():
    """Old kernels and non-Linux hosts lack some counters; the picture must still build."""
    st = cf.base_state()
    buckets, unaccounted = build_buckets(parse_meminfo(cf.meminfo_text_from(st)), {})
    assert buckets
    total = sum(b.nbytes for b in buckets) + unaccounted
    assert total == parse_meminfo(cf.meminfo_text_from(st))["MemTotal"]


def test_empty_meminfo_yields_no_invention():
    buckets, unaccounted = build_buckets({}, {})
    assert buckets == [] and unaccounted == 0


def test_swap_cache_does_not_vanish_from_the_board():
    """Regression: swap-cache pages live inside nr_file_pages but outside Cached.
    Without their own bucket they disappeared, leaving a ~150 MiB unexplained gap."""
    st = cf.base_state(swapcached=150 * MIB)
    buckets, unaccounted = build_buckets(
        parse_meminfo(cf.meminfo_text_from(st)),
        parse_vmstat(cf.vmstat_text_from(st)),
    )
    sizes = {b.kind: b.nbytes for b in buckets}
    assert sizes[BucketKind.SWAP_CACHE] == 150 * MIB
    assert unaccounted == st["unaccounted"]


def test_real_captured_proc_files_tile_tightly(meminfo_text, vmstat_text):
    """The live-capture regression: residual must stay well under a percent."""
    mi = parse_meminfo(meminfo_text)
    buckets, unaccounted = build_buckets(mi, parse_vmstat(vmstat_text))
    accounted = sum(b.nbytes for b in buckets)
    residual = mi["MemTotal"] - accounted
    assert residual == unaccounted
    assert abs(residual) / mi["MemTotal"] < 0.005, f"residual {residual / MIB:.0f} MiB"


# --------------------------------------------------------------------------- capture


def test_capture_against_a_fake_proc_tree(proc_tree):
    st = cf.base_state()
    root = proc_tree(
        meminfo=cf.meminfo_text_from(st),
        vmstat=cf.vmstat_text_from(st),
        procs={
            "4242": {
                "status": cf.status_text_of("brave", 900 * 1024, 200 * 1024, 10 * 1024),
                "smaps_rollup": cf.smaps_text_of(1100 * 1024, 900 * 1024, 190 * 1024, 10 * 1024),
            },
            "4243": {
                "status": cf.status_text_of("sleep", 1 * 1024, 2 * 1024, 0),
                "smaps_rollup": cf.smaps_text_of(3 * 1024, 1 * 1024, 2 * 1024),
            },
        },
    )
    snap = LinuxMemorySource(root).capture()
    assert snap.platform == "linux"
    assert snap.total == sum(b.nbytes for b in snap.buckets) + snap.unaccounted
    assert snap.check().ok, snap.check().problems
    brave = next(a for a in snap.apps if a.label == "brave")
    # PSS, not RSS: the measured split is what lets blocks be summed.
    assert brave.own == 900 * MIB
    assert brave.borrowed == 190 * MIB
    assert brave.exact
    assert snap.pressure.kind is PressureKind.PSI


def test_processes_without_smaps_are_marked_inexact(proc_tree):
    """Unreadable rows must be labelled estimated, never silently summed as truth."""
    st = cf.base_state()
    root = proc_tree(
        meminfo=cf.meminfo_text_from(st),
        vmstat=cf.vmstat_text_from(st),
        procs={"9001": {"status": cf.status_text_of("locked", 500 * 1024, 100 * 1024, 0)}},
    )
    snap = LinuxMemorySource(root).capture()
    row = next(a for a in snap.apps if a.label == "locked")
    assert not row.exact


def test_zero_time_budget_still_returns_global_buckets(proc_tree):
    """The UI must never be starved because per-process reading is expensive."""
    st = cf.base_state()
    root = proc_tree(
        meminfo=cf.meminfo_text_from(st),
        vmstat=cf.vmstat_text_from(st),
        procs={
            "7": {
                "status": cf.status_text_of("x", 100 * 1024, 10 * 1024, 0),
                "smaps_rollup": cf.smaps_text_of(110 * 1024, 100 * 1024, 10 * 1024),
            }
        },
    )
    snap = LinuxMemorySource(root, budget_ms=0.0).capture()
    assert snap.bucket(BucketKind.APP_OWN) == st["anon"]
    assert snap.apps  # falls back to RSS-based rows rather than emptying the board


def test_missing_pressure_file_is_not_fatal(proc_tree):
    st = cf.base_state()
    root = proc_tree(
        meminfo=cf.meminfo_text_from(st), vmstat=cf.vmstat_text_from(st), psi=None
    )
    snap = LinuxMemorySource(root).capture()
    assert snap.pressure.kind is PressureKind.UNAVAILABLE


def test_capabilities_declared():
    from ramform.model import Cap

    caps = LinuxMemorySource("/nonexistent").capabilities
    assert Cap.PER_APP_TEMPORARY in caps
    assert Cap.PSI in caps


# ---------------------------------------------------------------- tiered per-process sweep


def busy_tree(proc_tree, n: int = 30) -> str:
    """A machine with many same-sized services, which is where a naive sweep hurts."""
    st = cf.base_state()
    procs = {}
    for i in range(n):
        anon, file_ = (n - i) * 4096, (n - i) * 1024
        procs[str(1000 + i)] = {
            "status": cf.status_text_of(f"svc{i}", anon, file_, 0),
            "smaps_rollup": cf.smaps_text_of(anon + file_, anon, file_),
        }
    return proc_tree(
        meminfo=cf.meminfo_text_from(st), vmstat=cf.vmstat_text_from(st), procs=procs
    )


def test_the_sweep_drains_over_ticks_without_starving_any_app(proc_tree):
    """Bounding a tick may not quietly drop apps from the board: the queue has to finish."""
    src = LinuxMemorySource(busy_tree(proc_tree), budget_ms=0.05, sweep_gap=0.0)
    first = src.capture()
    measured_first = sum(1 for a in first.apps if a.exact)
    assert measured_first < len(first.apps)  # the budget really did cut the tick short
    snap = first
    for _ in range(300):
        snap = src.capture()
    assert snap.apps and all(a.exact for a in snap.apps)


def test_prime_gives_a_one_shot_reading_a_measured_board(proc_tree):
    """`ramform snapshot` has no frames to protect. Showing a board of estimates because the
    live sweep is throttled would be the collector lying about what the OS can tell it."""
    src = LinuxMemorySource(busy_tree(proc_tree, n=12), sweep_gap=1000.0)
    src.prime()
    snap = src.capture()
    assert snap.apps and all(a.exact for a in snap.apps)


def test_a_slow_read_buys_the_next_tick_some_room(proc_tree):
    """Measured on a live desktop: one smaps_rollup of a large process costs 5-19 ms and
    is not interruptible, so the collector stops for the tick after a slow read rather than
    pretending a finer millisecond budget helps. Cheap reads keep going and cover the tail."""
    root = busy_tree(proc_tree, n=12)
    slow = LinuxMemorySource(root, budget_ms=500.0, sweep_gap=1000.0, slow_read_ms=0.001)
    snap = slow.capture()
    assert all(a.exact for a in snap.apps)  # first samples are batched
    slow._rows = {pid: replace(row, checked=0.0) for pid, row in slow._rows.items()}
    slow._next_scan = 0.0
    slow.capture()
    assert slow.cost.swept == 1
    assert slow.cost.scan_ms > 0
    slow.capture()
    assert slow.cost.swept == 0  # the cooldown governs refreshes, not first samples


def test_a_tick_does_not_read_status_for_the_whole_pid_list(proc_tree, monkeypatch):
    """Regression: ranking ~340 PIDs through /proc/<pid>/status cost 48 ms a tick, which
    is more than the collector's entire budget. tools/bench_proc.py is the measurement."""
    from ramform.platforms import linux

    src = LinuxMemorySource(
        busy_tree(proc_tree, n=40), max_apps=6, max_processes=6, sweep_gap=0.0
    )
    src.capture()
    reads: list[str] = []
    real = linux._read
    monkeypatch.setattr(linux, "_read", lambda path: (reads.append(path), real(path))[1])
    src.capture()  # between scans: globals plus the budgeted PSS sweep
    assert not [p for p in reads if p.endswith("/status")]
    reads.clear()
    src._next_scan = 0.0
    src.capture()
    assert len([p for p in reads if p.endswith("/status")]) <= 6


def test_pending_queue_finishes_the_big_app_before_a_standalone_daemon(proc_tree):
    root = Path(busy_tree(proc_tree, n=3))
    # Two differently sized PIDs for one app, with a medium daemon between them.
    (root / "1002" / "stat").write_text(cf.stat_line_of(1002, "svc0", 1, 4096))
    source = LinuxMemorySource(str(root), budget_ms=0)
    source.capture()
    assert source._queue == [1000, 1002, 1001]
    assert source.capture_delay(1.0) == 1.0
    source.budget_ms = 25
    assert source.capture_delay(1.0) < 1.0
    assert all(app.exact for app in source.capture().apps)
    assert source.capture_delay(1.0) == 1.0


def test_fresh_samples_survive_a_scan_and_expire_even_at_the_same_rss(proc_tree, monkeypatch):
    from ramform.platforms import linux

    clock = 100.0
    monkeypatch.setattr(linux.time, "monotonic", lambda: clock)
    source = LinuxMemorySource(busy_tree(proc_tree, n=2), sweep_gap=0)
    source.capture()
    clock += source.scan_interval
    source.capture()
    assert source.cost.swept == 0
    assert source._rows[1000].checked == 100.0
    clock = 100.0 + source.stale_after
    source.capture()
    assert source.cost.swept == 2
    assert source._rows[1000].checked == clock


def test_rss_movement_refreshes_a_sample_before_expiry(proc_tree):
    root = Path(busy_tree(proc_tree, n=2))
    source = LinuxMemorySource(str(root))
    source.capture()
    (root / "1001" / "stat").write_text(cf.stat_line_of(1001, "svc1", 1, 16 * 1024**2))
    source._next_scan = 0.0
    source.capture()
    assert source.cost.swept == 1
    assert source._rss_at_read[1001] == 16 * 1024**2


def test_churn_bypasses_refresh_cooldown_and_never_reuses_a_recycled_pid(proc_tree):
    root = Path(busy_tree(proc_tree, n=2))
    source = LinuxMemorySource(str(root))
    source.capture()
    before = source._rows[1000]
    stat = root / "1000" / "stat"
    head, _, tail = stat.read_text().rpartition(") ")
    fields = tail.split()
    fields[19] = "1"  # unchanged RSS, new process identity
    stat.write_text(f"{head}) {' '.join(fields)}\n")
    (root / "1000" / "smaps_rollup").write_text(cf.smaps_text_of(4096, 4096, 0))
    source._next_scan = 0.0
    source._next_sweep = float("inf")
    source.capture()
    assert source.cost.swept == 1
    assert source._rows[1000].pss_anon == 4096 * 1024 != before.pss_anon
    assert source._rows[1000].checked >= before.checked


def test_failed_refresh_does_not_reset_age_or_enter_a_busy_retry_loop(proc_tree):
    root = Path(busy_tree(proc_tree, n=2))
    source = LinuxMemorySource(str(root))
    source.capture()
    before = source._rows[1000]
    (root / "1000" / "stat").write_text(cf.stat_line_of(1000, "svc0", 1, 16 * 1024**2))
    (root / "1000" / "smaps_rollup").write_text("")
    source._next_scan = 0.0
    source.capture()
    assert source.cost.swept == 0
    assert source._rows[1000] == before
    assert 1000 in source._retry_at
    source._next_scan = 0.0
    source.capture()
    assert 1000 not in source._queue


def test_exited_processes_leave_the_board(proc_tree):
    import shutil

    st = cf.base_state()
    root = Path(proc_tree(
        meminfo=cf.meminfo_text_from(st),
        vmstat=cf.vmstat_text_from(st),
        procs={
            "501": {
                "status": cf.status_text_of("one", 500 * 1024, 100 * 1024, 0),
                "smaps_rollup": cf.smaps_text_of(600 * 1024, 500 * 1024, 100 * 1024),
            }
        },
    ))
    src = LinuxMemorySource(str(root))
    assert [a.label for a in src.capture().apps] == ["one"]
    shutil.rmtree(root / "501")
    src._next_scan = 0.0
    assert src.capture().apps == ()


def test_ranking_uses_the_stat_line_field_numbering(proc_tree):
    """If the rss field index is wrong, every process looks either tiny or enormous and
    the board shows the wrong apps. The fixture writes stat with real field numbers."""
    st = cf.base_state()
    root = proc_tree(
        meminfo=cf.meminfo_text_from(st),
        vmstat=cf.vmstat_text_from(st),
        procs={
            "601": {"status": cf.status_text_of("big", 9000 * 1024, 0, 0)},
            "602": {"status": cf.status_text_of("small", 5 * 1024, 0, 0)},
        },
    )
    src = LinuxMemorySource(root, budget_ms=0.0, page_size=cf.PAGE)
    ranked = src._procs()
    sizes = {comm: rss for _pid, comm, _ppid, rss, _start in ranked}
    assert sizes["big"] == 9000 * 1024 * 1024
    assert sizes["small"] == 5 * 1024 * 1024
    assert [a.label for a in src.capture().apps] == ["big", "small"]


def test_the_kernel_stack_counter_is_kilobytes_so_it_cannot_be_read_as_pages():
    """Regression measured on kernel 6.17: /proc/vmstat's nr_kernel_stack is kB, not pages.

    1807 threads x 16 kB is exactly meminfo's KernelStack, so folding the vmstat line into the
    page counters the board tiles with invents three quarters of the kernel's stack memory.
    """
    st = cf.base_state()
    trap = st["kernel_stack"] // cf.PAGE  # what a page-count reader would believe
    vmstat = cf.vmstat_text_from(st) + f"nr_kernel_stack {trap}\n"
    buckets, _ = build_buckets(parse_meminfo(cf.meminfo_text_from(st)), parse_vmstat(vmstat))
    kernel = next(b for b in buckets if b.kind is BucketKind.KERNEL)
    assert kernel.nbytes == st["slab_unreclaimable"] + st["kernel_stack"] + st["page_tables"] \
        + st["percpu"]


def test_the_struct_page_array_stays_out_of_the_tiling():
    """nr_memmap_boot_pages (192 MB here) was measured and rejected as a kernel bucket.

    Adding it turns a quiet capture's -0.19% residual into -1.8%, which means MemTotal never
    held those bytes. The counter is in /proc, so a reader looking for a missing bucket will
    find it and be wrong: the board must ignore it and leave the bytes unattributed.
    """
    st = cf.base_state()
    plain = build_buckets(parse_meminfo(cf.meminfo_text_from(st)),
                          parse_vmstat(cf.vmstat_text_from(st)))
    with_memmap = build_buckets(
        parse_meminfo(cf.meminfo_text_from(st)),
        parse_vmstat(cf.vmstat_text_from(st)
                     + f"nr_memmap_boot_pages {48 * cf.GB // cf.PAGE}\n"),
    )
    assert plain == with_memmap


def test_the_real_capture_confirms_the_file_pages_identity(meminfo_text, vmstat_text):
    """Cached + Buffers + SwapCached == nr_file_pages to the kB, so no bucket may assume Shmem
    sits outside Cached."""
    mi = parse_meminfo(meminfo_text)
    vs = parse_vmstat(vmstat_text)
    assert vs["nr_file_pages"] == mi["Cached"] + mi["Buffers"] + mi["SwapCached"]
    assert vs["nr_shmem"] == mi["Shmem"] < mi["Cached"]


def test_a_process_we_are_not_allowed_to_read_stops_looking_like_pending_work(proc_tree, monkeypatch):
    """Unprivileged ``smaps_rollup`` is owner-or-root only, so other users' processes stay bounded
    for the life of the process. Queuing them anyway starved the readable apps of sweep budget --
    their age grows forever, which is exactly the urgency term meant for a stalled row -- and
    labelling them "still measuring" promised a number that only root can deliver."""
    st = cf.base_state()
    root = proc_tree(
        meminfo=cf.meminfo_text_from(st),
        vmstat=cf.vmstat_text_from(st),
        procs={
            "4242": {
                "status": cf.status_text_of("ours", 40 * 1024, 8 * 1024, 0),
                "smaps_rollup": cf.smaps_text_of(48 * 1024, 40 * 1024, 8 * 1024),
            },
            "4243": {
                "status": cf.status_text_of("theirs", 900 * 1024, 40 * 1024, 0),
                "smaps_rollup": cf.smaps_text_of(940 * 1024, 900 * 1024, 40 * 1024),
            },
        },
    )
    src = LinuxMemorySource(root, budget_ms=0.001)
    ours_uid = (Path(root) / "4242").stat().st_uid
    monkeypatch.setattr(src, "_uid_of", lambda pid: 65534 if pid == 4243 else ours_uid)
    snap = src.capture()

    theirs = next(a for a in snap.apps if a.label == "theirs")
    ours = next(a for a in snap.apps if a.label == "ours")
    assert theirs.foreign and not theirs.exact
    assert not ours.foreign
    assert 4243 not in src._queue, "an unreadable row is queued work it can never finish"
    assert not src._rows[4243].measured
    # It stays on the board, as the bound it is: unreadable is not the same as absent.
    assert theirs.total > 0


def test_same_owner_permission_denial_keeps_rss_and_excludes_pid_from_full_sweep(proc_tree, monkeypatch):
    from ramform.platforms import linux

    root = busy_tree(proc_tree, n=2)
    source = LinuxMemorySource(root)
    real_open = linux.os.open

    def denied(path, *args, **kwargs):
        if str(path).endswith("1000/smaps_rollup"):
            raise PermissionError(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(linux.os, "open", denied)
    snap = source.capture()
    app = next(app for app in snap.apps if app.label == "svc0")
    assert not app.exact and app.pss_denied and not app.foreign
    assert app.total == 10 * MIB and app.rss_age_s is not None
    assert snap.developer.collector.readable == 1
    assert snap.developer.collector.full_sweep_age_s is not None


def test_a_partial_pss_split_keeps_the_rss_bound(proc_tree):
    root = Path(busy_tree(proc_tree, n=1))
    (root / "1000" / "smaps_rollup").write_text("Pss: 4 kB\nPss_Anon: 2 kB\n")
    (root / "1000" / "status").write_text("Name: svc0\nVmRSS: 5120 kB\n")
    app = LinuxMemorySource(str(root)).capture().apps[0]
    assert app.total == 5 * MIB and not app.exact and not app.permission_bounded


def test_pid_recycled_between_rank_and_sample_is_not_given_the_old_name(proc_tree):
    root = Path(busy_tree(proc_tree, n=1))
    source = LinuxMemorySource(str(root), budget_ms=0)
    source.capture()
    stat = root / "1000" / "stat"
    head, _, tail = cf.stat_line_of(1000, "replacement", 1, 16 * MIB).rpartition(") ")
    fields = tail.split()
    fields[19] = "123"
    stat.write_text(f"{head}) {' '.join(fields)}\n")
    (root / "1000" / "smaps_rollup").write_text(cf.smaps_text_of(4096, 4096, 0))
    source.budget_ms = 25
    assert all(not app.exact for app in source.capture().apps)
    source._next_scan = 0.0
    current = source.capture().apps[0]
    assert current.label == "replacement" and current.exact and current.own == 4 * MIB


def test_zero_rss_processes_count_as_scanned_but_do_not_take_a_slot(proc_tree):
    root = Path(busy_tree(proc_tree, n=2))
    (root / "1001" / "stat").write_text(cf.stat_line_of(1001, "zombie", 1, 0))
    snap = LinuxMemorySource(str(root)).capture()
    assert [app.label for app in snap.apps] == ["svc0"]
    assert (snap.developer.collector.scanned, snap.developer.collector.tracked) == (2, 1)
