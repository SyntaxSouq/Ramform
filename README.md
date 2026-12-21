<img src="assets/logo.png" alt="ramform logo" width="84" align="right">

# ramform

**Real-time RAM visualizer — your memory as a board of RAM.**

A system monitor can make Linux look out of memory just because the kernel is using spare RAM as cache. ramform shows what is using RAM, what the kernel can reclaim, and how much is completely free. The live board and its legend describe the same measurements, so you can see the big picture or inspect an individual region without switching tools.

## Demo

The board primes per-app PSS over the first seconds, so regions sharpen from upper bounds into measured shares while the cache hatch shimmers:

![Animated demo of the ramform live RAM board filling in on a Linux desktop](assets/demo.gif)

## Screenshots

![ramform Simple mode in the dark theme, with a proportional RAM map and an interactive legend](assets/screenshot-simple.png)

![ramform Technical mode at 800×600, with a selected application and its PSS readout](assets/screenshot-technical.png)

Both screenshots show a live Linux session. The header says **OS-visible RAM** because the unprivileged collector could not read the machine's DIMM inventory.

## Features

- Live, proportional RAM map with a keyboard-navigable legend, light and dark themes, and selectable logical module counts.
- **Simple** explains cache and pressure in everyday language. **Technical** adds per-region accounting, pressure stall information (PSI), page faults, swap usage and rates, Transparent Huge Pages (THP), and collector progress.
- Inspect each region's byte count and purpose. App details include tracked PID count, measurement age, and whether the figure is measured proportional set size (PSS) or an upper bound based on resident set size (RSS).
- RAM totals and per-DIMM inventory when Linux exposes it. The board modules are a visual layout; they do **not** show where bytes reside on physical sticks.
- Terminal snapshots, a continuously refreshed terminal view, JSON export, and PNG capture.

## Installation

**Linux** is the only supported platform in `0.0.1` (Python 3.11 or newer). The board
is a native Qt desktop app, so the GUI needs the `[gui]` extra; the command line uses
only Python's standard library. No root/admin rights are required. Windows and macOS are
not implemented yet. `ramform` is **not published on PyPI**, so you install it from this
repository. Follow the three steps below — no programming experience needed.

### Step 1 — Install the tools (once)

Open a terminal (press the Super key, type **Terminal**, press Enter) and paste:

```sh
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
```

On other Linux, install `git` and Python 3.11+ with your package manager.

### Step 2 — Download the project

```sh
git clone https://github.com/SyntaxSouq/Ramform.git
cd Ramform
```

### Step 3 — Install and open the board

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[gui]'
ramform gui
```

The RAM board window opens. To update later, run `git pull` in this folder and repeat
Step 3. To leave this environment in a terminal, run `deactivate`.

### Optional / advanced

- **CLI only (no Qt):** install `.` instead of `'.[gui]'` in Step 3, then run
  `ramform snapshot`, `ramform watch` or `ramform json`.
- **uv (editable, for development):**

```sh
uv venv
uv pip install -e '.[gui,dev]'
.venv/bin/ramform gui
```

- **Save a PNG with no desktop** (e.g. over SSH): `QT_QPA_PLATFORM=offscreen ramform gui --save board.png`.

## How to use

1. Run `ramform gui`. Use **Simple** for a quick read on usage, cache, and headroom. Switch to **Technical** for glyphs, byte accounting, and the scrollable **Developer info** panel.
2. Read the board and legend together. Solid app blocks represent attributed anonymous memory. Hatched areas represent cache or RAM-backed files. File cache is reclaimable; tmpfs may need to move to swap. Recessed cells represent completely free memory, not all available memory. Tiny regions can appear in the legend even when they fit no cells at the current scale.
3. Hover over a block or legend row to see its counterpart highlighted. Click either to select the exact region. On the keyboard, press **Tab** to reach the legend, use **↑/↓** to select, and press **Enter** to move into the details. The **Show** menu controls themes and motion.
4. Check the RAM header. **Installed RAM** is shown only when firmware reports a credible total; otherwise the header shows the OS-visible total. Open **Slot details** when available for reported capacities, types, and locators. A missing slot is not assumed empty.

### Terminal commands

```sh
ramform snapshot --plain --explain  # one snapshot with per-bucket details
ramform watch --interval 1          # live terminal board; Ctrl+C exits
ramform json > memory.json          # machine-readable snapshot
ramform gui --save board.png        # paint one frame, save it, and exit
```

To save a PNG without a desktop on Linux, use `QT_QPA_PLATFORM=offscreen ramform gui --save board.png`.

## Architecture and measurement limits

The Linux collector reads system counters and process data from `/proc`, and hardware details from EDAC sysfs or unprivileged `dmidecode` when available. In the GUI, it publishes immutable snapshots from a background thread. A Qt-independent model divides OS-visible RAM into proportional regions; both the PySide6 GUI and the CLI render that model.

PSS divides shared pages among the processes that map them. If PSS cannot be read, ramform labels RSS as an upper bound rather than treating it as a measured share. Missing telemetry is labeled unavailable, and RAM the kernel's counters do not explain is reported separately. The collector tracks a bounded set of processes and retains sample age rather than silently presenting stale reads as new. See [SPEC.md](SPEC.md) for the accounting and collector design.

## Development and license

```sh
. .venv/bin/activate
python -m pip install -e '.[gui,dev]'
QT_QPA_PLATFORM=offscreen python -m pytest -v
python tools/checklist.py --show
QT_QPA_PLATFORM=offscreen python tools/make_demo.py --out assets/demo.gif  # needs ffmpeg
```

See [QA.md](QA.md) for the release verification and bug reproductions. ramform is developed by [SyntaxSouq](https://github.com/SyntaxSouq) under the [MIT License](LICENSE).