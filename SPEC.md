# Ramform — Design Specification

**Status:** v0 design, Linux core.
**One-line thesis:** a graphical picture of RAM that tells you which part of your
memory is *actually* being used and which part the kernel is only holding for you.

---

## 1. Problem and differentiator

Every existing monitor answers "how much RAM is used". On Linux that question is
malformed: the kernel deliberately fills RAM with reclaimable file cache, so the
conventional bar reads 80% full on an idle machine. Users conclude their computer
is out of memory when it is not, and "free up RAM" utilities exploit the confusion.

Ramform answers the question that is actually useful:

> **How much of this is gone if I kill an app, and how much comes back the instant
> something needs it?**

### Prior art (surveyed 2026-12)

| Project | Overlap | Gap we exploit |
|---|---|---|
| `egoist/omarchy-memory-usage` (QML, 22★) | Same 4-bucket model, `MemTotal-MemAvailable`, PSI pressure | Omarchy-only bar widget; per-process rows are **RSS**, and its own README admits they "should not be added up to reproduce overall usage" |
| Mission Center, Resources, rproc, System Monitoring Center | Per-app memory tables, graphs | Multi-resource generalists; cache is a footnote, not the subject |
| htop / btop | Cache/buffers sliver on a bar | Information present but buried in a sliver you must already understand |
| Windows RAMMap (Sysinternals) | Physical memory split by page state | Pages, not applications; Windows-only |
| macOS Activity Monitor / iStat Menus | Wired/Active/Inactive/Compressed + pressure | Apple's model ≠ Linux page cache; no proportional per-app map |
| `smem`, `procmemstats` | Correct PSS arithmetic | Terminal only, zero visualization |

**Novelty claim, stated narrowly enough to be true:** no tool combines (a) a
proportional physical-memory map, (b) per-application *additive* attribution, and
(c) a per-application split of irreducible vs reclaimable memory. (c) is the
differentiator: `smaps_rollup` exposes `Pss_Anon` vs `Pss_File`, so each app block
can be shaded by how much of *its own* memory is temporary.

---

## 2. Product constraints

1. **Cross-platform:** Linux, Windows, macOS from one codebase.
2. **All user types:** one model, two presentation modes (Simple / Technical).
   Not two products, not two data paths — modes never change a number.
3. **Graphical, not tabular:** a stylized memory board where geometry *is* the data.
4. **Own footprint is a feature requirement.** A memory tool that consumes 400 MB
   is self-refuting, and it should volunteer its cost rather than be asked.

   Measured, not aspired to — 12 GB desktop, kernel 6.17, Python 3.12, **~350 live
   processes**, Brave + GNOME session + an IDE running (`tools/cost.py`, shipped defaults):

   | refresh | peak RSS | CPU | median tick | attribution coverage |
   |---|---|---|---|---|
   | 1 Hz | 13.8 MB | **1.97%** | 13.2 ms (worst 108 ms) | 33 of 120 processes measured after 40 s |
   | 2 Hz | 13.9 MB | **1.99%** | 8.9 ms (worst 49 ms) | 20 of 120 processes measured after 20 s |

   Two conclusions shaped the collector. First, the cost of *reading* is essentially flat
   in refresh rate — 1.97% at 1 Hz against 1.99% at 2 Hz — because attribution is
   rate-limited per read rather than per tick, so doubling the frame rate does not double
   the kernel work. Second, the residual cost is a kernel floor, not slop: a single
   `smaps_rollup` read of a large process takes **5–19 ms (p50 9 ms) and cannot be split**
   (`tools/bench_proc.py`, 20 largest = 187 ms back to back). The worst ticks are the PID
   scan, which costs 11 ms on an idle desktop and up to 42 ms when the machine is churning
   processes, because each new PID also costs one `stat()` and one `readlink()`.
   Per-app summed PSS is therefore bought at a fixed exchange rate of CPU seconds per
   process, and the honest design is to spend it slowly and say so, which is what
   `AppUsage.age_s` and §7's tiering are for.

   A one-shot reading has no frames to protect, so `prime()` ignores the rate limit: 375–425
   ms to measure 102–103 of 120 reachable processes, which is why `ramform snapshot` is
   measured rather than estimated and why `--no-prime` exists for live mode.

---

## 3. Tech stack (locked)

**Python 3.11+ / PySide6 (Qt 6) / QPainter, pytest suite, ruff.**

Decided by elimination against this machine and the product constraints:

- **Rust stacks (Tauri, Slint, egui)** — rejected: no `cargo`/`rustc` on the
  development machine, so they cannot be built or tested here at all.
- **Electron** — rejected: 300–500 MB resident contradicts constraint §2.4.
- **GTK4/PyGObject** — right answer for Linux-only, wrong for this scope: no native
  feel on Windows, second-class macOS build.
- **Flutter** — genuine runner-up (better animation ceiling, cleaner bundles) at the
  cost of a ~1 GB SDK and a new language for the whole test suite. Revisit only if
  painting becomes the bottleneck.
- **PySide6** — `pip install` only, identical QPainter output on all three OSes, LGPL,
  and it preserves the pure-view-model + paint-layer split used successfully in Acta.

`psutil` is available (5.9.8) and used **only as a fallback** where a platform lacks a
native source; it is never the primary path because it does not expose PSS or the
reclaimable split.

---

## 4. Cross-platform reality (the main risk, stated up front)

The three kernels do not offer equivalent accounting. This is a hard constraint, not
an implementation backlog item.

| Capability | Linux | macOS | Windows |
|---|---|---|---|
| System temporary-vs-real split | **Exact** — page cache / reclaimable slab | **Good** — `file-backed`, `purgeable`, `compressed` | **Partial** — Standby/Modified/Cache via PDH |
| Per-app irreducible cost | PSS (`smaps_rollup`) | `phys_footprint` (`proc_pid_rusage`) | Private Working Set |
| Per-app temporary split | ✅ `Pss_File` / `Pss_Anon` | ✅ `external` / `internal` | ⚠️ derivable only as `WS − PrivateWS` |
| System-wide file cache attributable to an app | no (global) | partially (purgeable) | **no** |
| True pressure signal | ✅ PSI stall ms | ⚠️ derived (compressor + swapouts) | ⚠️ derived (hard faults/s) |
| Root/admin needed for per-app data | no (verified on 6.17, Yama=1) | no, same-uid | no for Process counters; **yes** for RAMMap-grade section enumeration |

**Policy: never fabricate parity.** The model carries an explicit capability set; the
renderer degrades a missing sub-split into an unlabeled neutral region, and the
Technical view names the limitation in the UI ("Windows does not attribute the system
file cache to individual processes — this figure is system-wide"). A user must never be
able to reconcile our number against Task Manager/Activity Monitor and find a lie.

---

## 5. Unified data model

Everything above the platform seam is platform-blind. Sizes in **bytes** internally;
`/proc` reports kB, `vm_stat` reports pages — convert at the adapter edge.

```python
BucketKind = APP_OWN | APP_TMPFS | FILE_CACHE | SWAP_CACHE | BLOCKDEV | SLAB_RECLAIM | KERNEL | FREE
Reclaim    = INSTANT | VIA_SWAP | NEVER
Cap        = PER_APP_TEMPORARY | PSI | COMPRESSED | SWAP_ATTRIBUTION

# There is deliberately no UNACCOUNTED bucket kind: the gap between the counters and the
# physical total is a number to report on Snapshot, not a region to color.

@dataclass(frozen=True)
class Bucket:
    kind: BucketKind
    nbytes: int
    reclaim: Reclaim        # what happens to this memory when pressure arrives
    label: str              # Technical-view name
    plain: str              # Simple-view sentence fragment

@dataclass(frozen=True)
class AppUsage:
    app_id: str             # stable grouping key, not a PID
    label: str              # display name
    icon_key: str | None
    own: int                # disappears if the app is killed
    borrowed: int           # file-backed; kernel keeps it for speed
    tmpfs: int              # in RAM, no disk copy, needs swap
    swapped: int            # currently out to swap/compressor
    pids: tuple[int, ...]
    exact: bool             # False => resident-size upper bound, not additive (see §7)
    foreign: bool           # that bound is permanent: the process belongs to another user (§7)
    age_s: float            # how long ago the underlying processes were last read

@dataclass(frozen=True)
class Snapshot:
    ts: float
    total: int
    buckets: tuple[Bucket, ...]
    apps: tuple[AppUsage, ...]
    pressure: Pressure      # value + source tag (PSI / derived / unavailable)
    available: int          # platform's honest "you can still use this much"
    caps: frozenset[Cap]
    unaccounted: int        # total - sum(buckets); a reported number, never hidden
```

### Invariants (enforced by tests, and surfaced in the UI)

1. `sum(b.nbytes for b in buckets) + unaccounted == total` — the board must tile
   exactly, and any accounting error is drawn as a dim region rather than distributed
   silently into another bucket. `unaccounted` may come out slightly *negative*, because
   the OS's own counters can describe the same pages twice (§6); that is stated as a
   note rather than padded into a bucket to make the arithmetic look clean.
1b. A *positive* residual is graded, not binary, because it is a measurement lag rather than
   a missing bucket (§6). Above 1% it is a note; above 5% it fails the snapshot, which is the
   size a dropped or doubled bucket reaches. The exact per-bucket assertions live in the
   fixture tests, where a wrong bucket is caught to the byte instead of by a threshold.
2. `sum(app.own for app in apps if app.exact) <= APP_OWN + APP_TMPFS + FILE_CACHE` —
   per-app figures cannot exceed the pool they are drawn from.
3. `available <= total` and `pressure.kind != PSI` implies the Simple view shows a
   derived-estimate marker, never a bare number presented as fact.

Invariant 1 is what no existing tool honors, and it is why their bars feel wrong.

---

## 6. Verified Linux accounting (measured on 6.17.0-20-generic, 12 GB)

Established by live experiments (`tools/memprobe.py`), **not** by documentation lore —
the common blog description of these fields is wrong on this kernel:

- Writing 300 MB to `/dev/shm` raised `Cached` and `Shmem` by the same amount ⇒
  **`Cached` includes `Shmem`** (tmpfs). Most write-ups claim otherwise.
- Identity held exactly, to the kB, on a quiet capture and again under churn:
  `Cached == nr_file_pages − SwapCached − Buffers`
  ⇒ `Cached` **excludes** `Buffers`, and
  `nr_file_pages` = Cached + Buffers + SwapCached, with Shmem **inside** Cached. Subtracting
  shmem from `nr_file_pages` therefore leaves the page cache proper, and the tmpfs bucket
  picks up exactly the bytes that one gave up: the two cancel instead of compounding.
- `SReclaimable + SUnreclaim == Slab` (exact).
- Tiling residual: **−0.19%** using vmstat `nr_*` page counters
  (`nr_free_pages + nr_anon_pages + nr_file_pages + slab_reclaimable + slab_unreclaimable + KernelStack + PageTables + Percpu`)
  versus **1.546%** using `/proc/meminfo` alone (which double-counts Buffers/Shmem and
  omits Percpu).

**Consequence:** the bucket tiling is computed from `/proc/vmstat` page counters, and
`/proc/meminfo` supplies the descriptive subdivisions (`MemAvailable`, `Shmem`,
`Dirty`, `SwapCached`) that vmstat lacks. Per-app data comes from
`/proc/<pid>/smaps_rollup` (`Pss`, `Pss_Anon`, `Pss_File`, `Pss_Shmem`, `Pss_Dirty`),
which was verified readable **without root** for same-uid, non-child processes
(Brave, gnome-software, Qoder) despite `kernel.yama.ptrace_scope=1`.

`MemAvailable` is used for the headline "you can still use this much" figure and is
never derived from `MemFree`, because `MemFree` is small on a healthy Linux machine.

### Two tempting buckets are wrong (measured with `tools/residual.py`)

`residual.py` prints every counter that meminfo and vmstat both report, side by side, then
scores each candidate for closing the leftover against a quiet capture and a live one:

| candidate | quiet capture | live | verdict |
|---|---|---|---|
| as coded | −0.19% | +0.93% | **kept** |
| `nr_memmap_boot_pages` (the `struct page` array, 192 MB) | −1.81% | −0.69% | rejected |
| `VmallocUsed` beyond kernel stacks | −0.48% | +0.64% | rejected |
| `nr_kernel_stack` instead of `KernelStack` | −0.81% | +0.20% | rejected: kB, not pages |

The memmap counter is the trap — it is real memory, it is in `/proc`, and it is 192 MB on a
12 GB machine, almost exactly the gap a busy desktop shows. But adding it pushes a *quiet*
capture to −1.8%, which proves `MemTotal` never held those bytes. `nr_kernel_stack` is the
other trap: reading it as a page count inflates it fourfold (1807 threads × 16 kB equals
`KernelStack` exactly, while the vmstat line divided by page size is 4.01× that).

What is left over is churn. Freeing 1 GiB of anonymous memory moved `nr_anon_pages` down by
1068 MB while `nr_free_pages` rose by only 938 MB; the 130 MB difference decayed back to
~137 MB over the next fifteen seconds as the kernel's per-cpu stat batches drained. The
board draws it as `.` and names it, because padding a named bucket to make the arithmetic
look clean would be the actual lie.

### The counters overlap by ~0.3% (measured with `tools/overlap.py`)

On a busy desktop the vmstat tiling **overshoots** MemTotal rather than undershooting it:
`unaccounted` came out at −31 MiB (−0.26% of 11,856 MiB) and was stable across seven
reads, so it is not read skew between the files. The probe perturbs one thing at a time
and watches which counters move together, to find which region is the container:

| perturbation | moved | did not move |
|---|---|---|
| 400 extra threads alive | `nr_kernel_stack` +2.4 MiB (≈400 × 6 KiB) | `nr_slab_unreclaimable` flat |
| 2 GiB freshly touched anonymous memory | `PageTables` +6.9 MiB | `SUnreclaim` −0.6 MiB (noise) |

Neither kernel stacks nor page tables nest inside the slab counters, so the overlap is a
structural property of what `/proc` chooses to report, not one field hiding inside another
that the model could subtract.

**Consequence:** `Snapshot.check()` tolerates an overlap up to `COUNTER_OVERLAP_TOLERANCE`
(1%, roughly 3× the measured value) and renders it as a note in the Technical view; past
that it is treated as the adapter double counting for real and fails the snapshot. Hiding
it behind a `max(0, ...)` would break invariant 1 in the one direction users would
actually notice — the board would silently claim more certainty than `/proc` has.

---

## 7. Collection strategy

Full `smaps_rollup` enumeration across ~400 processes is too slow for a 2 Hz tick — and,
per §2.4, one read of a big process is already longer than a frame — so collection is
tiered by *cadence*, and the expensive tier is a queue rather than a loop:

| Tier | Source | Measured cost | Rate | Scope |
|---|---|---|---|---|
| 0 | `/proc/meminfo`, `/proc/vmstat`, `/proc/pressure/memory` | 3 small reads, ~0.6 ms | every tick | always |
| 1 | `/proc/<pid>/stat` (RSS and start time) | 11 ms idle, up to 42 ms under process churn | every `scan_interval` (2.5 s) | all PIDs, capped at `max_processes` (120) for detail |
| 2 | `/proc/<pid>/status` + `/proc/<pid>/smaps_rollup` (`RssAnon`/`RssFile`, `Pss*`) | 0.03 ms + 5–19 ms per large process in earlier profiling | 25 ms soft budget per tick; first samples bypass the 350 ms refresh cooldown | finish visible apps first; age out long waits |

Tier 1 used to be tier 2's status read for every PID, which cost 48 ms a tick; ranking on
the single `stat` line and moving the rest into a rate-limited queue is what took the
collector from ~7% to ~2% CPU in the initial implementation. The live GUI now primes with
two concurrent kernel walks for up to 350 ms plus the last batch, then publishes follow-up
batches at roughly 120 ms intervals when first samples are queued. One-shot captures retain
a longer deadline. Already measured processes keep their last PSS sample and its age. A
material RSS change prompts an early refresh, but even unchanged RSS is resampled after
45 seconds: it does not prove that the shared-page split is unchanged. Failed reads back off,
and recycled PIDs do not inherit old samples on rescan. Processes never measured use the
RSS upper bound (`exact=False`); `caveat()` also reports when displayed PSS is old.

**Two kinds of bound, and only one of them ends.** `smaps_rollup` is owner-or-root, so on an
ordinary desktop session the system daemons and every other login can never be measured —
measured live: 14 of 40 applications on a developer machine, and 10 of 53 board regions. The
adapter records that as `ProcStat.readable`, which keeps such rows out of the sweep queue
(their age grows forever, so the oldest-first boost would have a root daemon holding first
place for the whole session, starving readable apps of budget) and rolls up to
`AppUsage.foreign`. Wording follows the flag: a pending row reads "up to *X* (still
measuring)", an unreadable one "up to *X* (another user's process)", and the status line
counts only the former. Presenting a permission gap as work in progress is the one dishonesty
a user can never resolve by waiting.

Grouping by executable name is insufficient (a browser is 12 processes), so PID→app
roll-up is its own module: Linux via `.desktop` matching (`StartupWMClass`/`Exec`) and
cgroup scope when available; macOS via bundle id + parent chain; Windows via
`AppUserModelID` / main-window ownership. This is the highest-effort module and the
usual source of "why do I have six Chromes" complaints.

The collector publishes what it just spent (`TickCost`: scan ms, sweep ms, processes read,
queue depth) and the Technical view prints it, so the numbers in §2.4 are checkable from
inside the app instead of only from this document.

The collector runs off the UI thread; the Qt layer receives immutable `Snapshot`
objects and never touches `/proc` during paint.

---

## 8. Visualization

A stylized **memory board**: the metaphor is structural, not decorative — the shape
and the data are the same object, so no region is ornamental.

- **Geometry:** `banks × rows` grid of cells, one cell = one memory quantum, chosen
  so the grid tiles `total` exactly (quantum = total / cell_count). Multi-bank layout
  mirrors channel striping: on a real dual-channel system an app's pages are spread
  across both modules, so drawing each app as a run within one bank would be fiction.
- **Encoding — texture carries `temporary`, not color.** Each app block is solid and
  saturated for `own`, and the same hue at low alpha with a diagonal hatch for
  `borrowed`. Colorblind-safe by construction: `own` vs `borrowed` remains legible in
  grayscale, which red/green coding would not.
- **Free** = empty sockets, one recess per cell, so "nothing is allocated here" reads as a
  shape rather than as a color. A flat fill made the untouched memory look like another region.
- **The accounting residual gets its own region, marked `.`.** This is a deliberate change from
  the first draft of this spec, which said "print it as a number, draw nothing": a board that
  silently omits the gap is claiming a completeness the counters do not support. It is muted,
  never colored like an application, and named "Unaccounted" in the list. A *negative* residual
  (§6, counters overlapping) is still only a number, because there is no such thing as negative
  space on a board.
- **A bound says how long it will stay a bound.** "Still measuring" and "not allowed to read"
  are different claims about the same bytes, and only the first rewards waiting, so both the
  list and the tooltip carry the reason (`§7`): *up to 55 MiB (another user's process)*.
- **The rows add up to the pool they came from.** Per-app borrowed figures overlap — one shared
  library is claimed by every process that maps it — so the cache pool is apportioned *into* the
  apps in proportion to their claims, and whatever no measured process claimed becomes an explicit
  "Disk cache (no owner app)" region. Scaling the claims up to fill the pool and then adding the
  unclaimed remainder on top made the live list report 6.7 GiB of cache on a machine holding
  3.8 GiB (§11).
- **Motion never changes the accounting.** Borrowed regions shimmer only under pressure.
  Changed blocks can fade a highlight over 180 ms using the latest geometry immediately.
  A separate outline pulse marks a Linux app moving from a bound to fully measured PSS;
  ordinary PSS refreshes do not trigger it. The motion control disables both effects.
- **Marks carry what hue cannot.** The alphabet is the last channel left once two programs share
  one of fifteen colors, so a letter names a program (`a`..`z` for its borrowed half), and the
  letters `K`, `S`, `T` are reserved for the kernel, the ownerless cache and tmpfs. A program
  past the alphabet is drawn `*` — named in the list, too small for a letter — rather than
  handed a letter another program already wears.
- **Modes.** *Simple*: a headline and plain-language copy. *Technical*: same board plus
  PSI some/full (10, 60, 300 seconds), major and minor fault rates, swap usage and transfer
  rates, THP policy, PSS sweep stats, board fill, and accounting. Rates use consecutive
  monotonic counter samples; missing/reset counters and the first sample are unavailable.
  A full sweep means every currently readable tracked PID received a new PSS sample since
  the prior completed sweep; inaccessible PIDs and failed reads do not count as successes.
- **Hardware inventory.** Read EDAC DIMM devices and attempt `dmidecode` without elevation.
  A complete, consistent SMBIOS system-memory inventory can state installed capacity; otherwise
  the header labels `MemTotal` as OS-visible RAM. Report only exposed slots and call a slot empty
  only if the source says so. Board module fill is the fraction of visual cells not marked free,
  including cache, and does not estimate actual DIMM occupancy.
- **Legend exploration.** Hover highlights the same region across every logical module. Click a
  region or select a legend row with the arrow keys to inspect its name, size, purpose, and
  measurement status. Region copy is also exposed as native accessible description text.

Accessibility: the list beside the board is a **complete text alternative** to the picture —
every region drawn has a row, every row names a region, and a region the grid cannot fit keeps its
row worded as such ("too small to show at this size" / "rounded to zero cells at this grid size").
The last part is the one that costs something: at a coarse grid an 11.6 GiB machine rounds dozens of
regions away, and a text alternative that shrinks when the window does is not an alternative. The
swatch is composited over the same module background the board uses, so a row and a block are
visibly the same color. AA-level contrast is enforced per label (`label_plate` darkens the chip
until it clears 4.5:1 rather than settling for 3:1), and no information is carried by hue alone.
Changing the theme recolors the frame without touching its geometry: a theme is not allowed to move
memory, which is asserted by rebuilding one frame in two themes and diffing the blocks.

The ramform icon reuses the board’s solid runs, hatched cache, recessed socket, and DIMM contacts.
`assets/logo.svg` is the master; `python tools/render_logo.py` regenerates the public 512×512 PNG
and the packaged icon. **Help → About ramform** credits SyntaxSouq and links to
<https://github.com/SyntaxSouq>. The link opens in the system browser only when activated.

---

## 9. Testing strategy

The design maximizes what is testable **from one machine**: every platform adapter is a
pure parser over recorded text/binary fixtures, so the Windows and macOS parsing paths
run on Linux in CI today; the 3-OS matrix only validates that live capture produces
parseable bytes.

- `tests/fixtures/{linux,macos,windows}/` — real captured output, plus adversarial cases:
  tmpfs-heavy, swap-active, zram, 4 kB vs 16 kB page size, locale-varied `vm_stat`.
  Only `linux/` exists today: the other two need captures from real machines, which is
  milestone 3 and the reason `current_source()` raises instead of reusing Linux arithmetic.
- Property tests on the invariants (§5) over randomized snapshots.
- Golden tests for the ASCII board renderer (the model→layout seam is pure).
- CI: copy `tracezero/.github/workflows/ci.yml` matrix (`ubuntu/macos/windows × 3.11/3.12`),
  add an `offscreen` Qt job (`QT_QPA_PLATFORM=offscreen`) for widget tests.
  Per Acta's experience, headless GTK/Qt windows make focus assertions unusable as
  oracles — widget tests assert on model state and paint output, not focus.

---

## 10. Packaging

PyInstaller onedir per OS (`ramform` console entry point), plus:
Linux AppImage (matches existing portfolio habits), macOS `.app` bundle,
Windows installer or portable zip. No network access at runtime; all reads are local
`/proc`, sysctl/ctypes, or PDH. State (history ring buffer) in a per-user data dir.

## 11. Milestones

1. **Linux core** *(done)* — model, vmstat/meminfo/smaps adapters, tiered collection,
   invariants, ASCII board. Validated before any Qt code exists: 89 tests, ruff clean,
   cost measured in §2.4, and the accounting surprises (§6 overlap) settled by experiment
   rather than by assumption.
2. **Qt board** *(done)* — QPainter rendering, semantic motion, Simple/Technical switch,
   collector on its own thread. 182 tests, ruff clean. The three seams under the widget are
   Qt-free and asserted without a display (`ui/geometry.py`, `ui/palette.py`, `ui/frame.py`),
   so the honesty of the picture is a data test and only the painting is a GUI test.
   Rendering the live board to PNG and *looking at it* found five defects no assertion had
   caught: a clipped headline, a dead band from sizing the grid with margins the painter did not
   use, letters repeated down every row of a run, an invisible free region, and reused marks.
   Deferred: per-monitor DPI handling, window-position restore, and the tray.

   A live pass over the real desktop (`tools/checklist.py`, 44 checks driving the collector,
   both modes, three module counts, hover/click/tooltip/list selection, motion, resize, the help
   dialog, the accessibility names, `--save` and shutdown) then found three honesty defects that no
   fixture had produced. The cache attribution above over-claimed by 76% because per-app claims
   overlap; a coarse grid silently deleted regions from the list, so shrinking the window removed
   rows from the one place a screen reader has to go; and the sweep reported every bound it would
   never refine as work in progress. All three are fixed and locked by tests
   (`test_the_rows_add_up_to_the_machine_at_every_grid_size`,
   `test_a_grid_too_coarse_for_a_region_names_it_anyway`,
   `test_a_bound_that_permission_keeps_is_not_worded_as_work_in_progress`).

   The same pass settled the accounting residual: it is graded now (a note above 1% of the machine,
   a problem above 5%) because the live value moves with what the machine is doing — 0.2% idle,
   up to 2% while a gigabyte of page cache is read or a gigabyte of anonymous memory is freed,
   decaying back over ~15 s. That is per-CPU batched counter lag, not a missing bucket, and a
   runtime check that cried "a bucket is missing" on a healthy machine would train the user to
   ignore the one number that tells them whether to trust the board. Strict per-bucket tiling is
   asserted where it can be, against frozen captures (§6, `tools/residual.py`).
3. **macOS + Windows adapters** — fixture-first, real capture confirmed in CI. Nothing is
   silently shared with Linux: each adapter declares its `Cap` set, and the UI changes
   rendering (hatching, "not measured here" wording) rather than the numbers.
4. **Packaging** + autostart/minimize.
5. **Extensions** — history sparklines, PSI-threshold alerts, per-app reclaim forecast,
   "what evicted my cache" timeline, thermal/power overlay.

## 12. Open questions

- `Buffers` containment verified indirectly via the `nr_file_pages` identity; a direct
  raw-block-device probe is still outstanding (needs read permission on a block device).
- Swap-cache pages may be counted in both `nr_anon_pages` and `nr_file_pages`; the
  0.19% residual (§6) is too small to settle this. Needs a swap-load experiment.
- macOS: whether `purgeable` should fold into `FILE_CACHE` or its own bucket —
  it is reclaimable *without* eviction by its owner's contract, which is closer to
  `INSTANT` than `VIA_SWAP`.
- Project name is provisional. `ramform` and `memscape` are free on PyPI (verified, 404);
  `volatile` and `reclaim` are taken.
