# ramform 0.0.1 release QA

## Verification

| Check | Result |
| --- | --- |
| `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -v` | 222 passed after fixes; 208 passed in the baseline. |
| `.venv/bin/python tools/checklist.py --show --shot .shots/qa-simple.png --technical-shot .shots/qa-technical.png --light-shot .shots/qa-light.png --about-shot .shots/qa-about.png` | 66/66 on native Wayland. Both modes fit at 800×600 in both themes. |
| Selected window tests with `QT_QPA_PLATFORM=wayland` | 5 passed, including populated slot data, About/link handling, mode switching, and legend keyboard navigation. |
| `uvx ruff@0.17.8 check --output-format=concise` | Passed. |
| `uvx pyright --pythonpath .venv/bin/python src` | No errors, warnings, or informational diagnostics in application source. |

The live desktop exposed OS-visible RAM but not DIMM inventory. Populated, empty, and unknown slots were tested with fixture data, not inferred from this machine. The live checklist used native Qt mouse and keyboard events for both hover directions, exact-region selection, Tab/Shift+Tab, arrows, Enter, the animation action, Help/About, and collector shutdown. Motion transitions and PSS/RSS labels also have fixture coverage. Native accessible roles/text were checked; this is not a certification against an external screen reader.

A live churn probe started eight short-lived processes that each allocated 24 MiB. All eight were observed while running; none remained after exit and rescan. Fixture cases also cover zero-RSS processes, PID reuse during a sweep, denied reads, incomplete counters, and a one-byte region on 2 MiB and 8 TiB maps.

## Findings and fixes

| Severity | Reproduction before the fix | Fix |
| --- | --- | --- |
| High | Rank a PID, replace it with a different start time before the detail sweep, and give the replacement a valid `smaps_rollup`. The old app could inherit the new process's PSS. | Verify the PID start time after the reads before accepting a new sample. |
| High | Run `ramform --proc-root <directory-without-meminfo>` or save a GUI frame against that directory. Missing RAM totals could produce a zero-memory reading; the implicit CLI snapshot also discarded command-line flags. | Reject missing `MemTotal`, preserve implicit CLI flags, and clearly report startup/capture failure. |
| Medium | Deny `smaps_rollup` for a PID whose owner passes the preliminary check. Its RSS bound appeared pending and could hold up full-sweep reporting. | Distinguish read denial from pending work, keep the RSS bound, and exclude confirmed denials from the readable sweep set. |
| Medium | Supply a rollup with `Pss` but no full split, or a process status with no RSS split. Missing components could be substituted with zeros. | Require the PSS split for exact app attribution; retain the stat RSS bound if the RSS split is unavailable. |
| Medium | Replay a valid `MemTotal` without `MemAvailable`, or show a snapshot without PSI. The output implied zero available memory or claimed the system had room. | Preserve unavailable headroom and withhold a recommendation without a pressure reading. |
| Medium | Fail the first collector capture, or save a PNG under a non-existent parent. The app could keep waiting or report a successful command exit without a PNG. | Surface first-capture failure and return nonzero when capture or save fails. |
| Low | Focus a mode or slot control and press Enter, or press Enter on the selected legend row. Activation was inconsistent or had no useful result. | Accept Enter on toolbar controls and focus the selected-region readout from the legend. |
| Low | Select an app at 800×600. Its exact byte count was below the first visible lines. | Move the exact count above the explanation and fit the primary detail lines at minimum size. |
| Low | Run `ramform watch --once` or read `ramform gui --help`. The command initialized the collector twice; help described the logical modules as physical sticks. The checklist also called OS-visible RAM installed. | Initialize once and use logical/OS-visible wording consistently. |
| Low | Run Pyright on `src` against the project venv. It reported 32 diagnostics, including untyped process aggregation and a QObject method shadowed by the collector thread member. | Use typed process aggregates and explicit optional-value handling; name the worker thread separately. |
| Low | Install the base package without Qt and run `ramform gui`. The recovery hint assumed a package index already hosted ramform. | Tell users how to add PySide6 to the same environment with pip or uv. |
| Low | Build and unpack the source distribution. The README's screenshots and linked QA and design documents were missing. | Include the docs, public assets, and reproducible test and checklist inputs in the source manifest. |

Release scope: Linux only. Windows and macOS native collectors are not implemented.