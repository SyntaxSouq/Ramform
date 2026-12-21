"""Shared fixtures: real captured /proc text, plus a synthetic /proc tree builder.

The synthetic system is generated from one set of byte values so that the meminfo and
vmstat views are always mutually consistent under the containment identity verified in
SPEC.md §6. Tests then break exactly one number at a time.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
SRC = ROOT.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

KB = 1024
MB = KB * 1024
GB = MB * 1024
PAGE = 4096
FIXTURES = ROOT / "fixtures" / "linux"


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- real captures


@pytest.fixture(scope="session")
def meminfo_text() -> str:
    return read("meminfo.txt")


@pytest.fixture(scope="session")
def vmstat_text() -> str:
    return read("vmstat.txt")


@pytest.fixture(scope="session")
def smaps_text() -> str:
    return read("smaps_rollup_browser.txt")


@pytest.fixture(scope="session")
def status_text() -> str:
    return read("status_browser.txt")


@pytest.fixture(scope="session")
def psi_text() -> str:
    return read("psi_memory.txt")


# ----------------------------------------------------------------------- synthetic machine


def base_state(**overrides: int) -> dict[str, int]:
    """A plausible 8 GiB desktop, in bytes, with a large reclaimable cache."""
    st = {
        "free": 1 * GB,
        "anon": 3 * GB,
        "cached": 2 * GB,          # page cache excluding shmem and buffers
        "buffers": 100 * MB,
        "shmem": 300 * MB,
        "swapcached": 50 * MB,
        "slab_reclaimable": 200 * MB,
        "slab_unreclaimable": 400 * MB,
        "kernel_stack": 20 * MB,
        "page_tables": 60 * MB,
        "percpu": 4 * MB,
        "available": 4 * GB,
        "unaccounted": 16 * MB,
    }
    st.update(overrides)
    return st


def file_backed(st: dict[str, int]) -> int:
    """nr_file_pages = Cached(incl. Shmem) + Buffers + SwapCached, from the verified
    identity Cached_meminfo == nr_file_pages - SwapCached - Buffers."""
    return st["cached"] + st["shmem"] + st["buffers"] + st["swapcached"]


def meminfo_text_from(st: dict[str, int]) -> str:
    total = st["free"] + st["anon"] + file_backed(st) + st["slab_reclaimable"] + \
        st["slab_unreclaimable"] + st["kernel_stack"] + st["page_tables"] + st["percpu"] + \
        st["unaccounted"]
    rows = [
        ("MemTotal", total),
        ("MemFree", st["free"]),
        ("MemAvailable", st["available"]),
        ("Buffers", st["buffers"]),
        ("Cached", st["cached"] + st["shmem"]),  # kernel counts tmpfs inside Cached
        ("SwapCached", st["swapcached"]),
        ("AnonPages", st["anon"]),
        ("Shmem", st["shmem"]),
        ("SReclaimable", st["slab_reclaimable"]),
        ("SUnreclaim", st["slab_unreclaimable"]),
        ("Slab", st["slab_reclaimable"] + st["slab_unreclaimable"]),
        ("KernelStack", st["kernel_stack"]),
        ("PageTables", st["page_tables"]),
        ("Percpu", st["percpu"]),
        ("HugePages_Total", 0),
        ("Hugepagesize", 2048),
    ]
    return "".join(f"{k}: {v // KB} kB\n" for k, v in rows)


def vmstat_text_from(st: dict[str, int]) -> str:
    rows = [
        ("nr_free_pages", st["free"]),
        ("nr_anon_pages", st["anon"]),
        ("nr_file_pages", file_backed(st)),
        ("nr_shmem", st["shmem"]),
        ("slab_reclaimable", st["slab_reclaimable"]),
        ("slab_unreclaimable", st["slab_unreclaimable"]),
        ("nr_dirty", 8 * MB),
    ]
    body = "".join(f"{k} {v // PAGE}\n" for k, v in rows)
    return body + "pgpgin 99123\npswpout 4242\n"  # event counters must not become bytes


PSI_CALM = "some avg10=0.00 avg60=0.00 avg300=0.00 total=32275166\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=16620426\n"  # noqa: E501
PSI_STRESSED = "some avg10=42.31 avg60=18.02 avg300=6.10 total=999888\nfull avg10=11.20 avg60=4.00 avg300=1.00 total=500111\n"  # noqa: E501


def status_text_of(name: str, rss_anon_kb: int, rss_file_kb: int, rss_shmem_kb: int,
                   swap_kb: int = 0, ppid: int = 1) -> str:
    return (
        f"Name:\t{name}\nState:\tR (running)\nTgid:\t1\nPPid:\t{ppid}\n"
        f"Uid:\t1000\t1000\t1000\t1000\n"
        f"VmRSS:\t{rss_anon_kb + rss_file_kb + rss_shmem_kb} kB\n"
        f"RssAnon:\t{rss_anon_kb} kB\nRssFile:\t{rss_file_kb} kB\n"
        f"RssShmem:\t{rss_shmem_kb} kB\nVmSwap:\t{swap_kb} kB\n"
    )


def smaps_text_of(pss_kb: int, anon_kb: int, file_kb: int, shmem_kb: int = 0,
                  swap_kb: int = 0) -> str:
    return (
        f"Rss:\t{pss_kb} kB\nPss:\t{pss_kb} kB\nPss_Dirty:\t{anon_kb} kB\n"
        f"Pss_Anon:\t{anon_kb} kB\nPss_File:\t{file_kb} kB\nPss_Shmem:\t{shmem_kb} kB\n"
        f"Swap:\t{swap_kb} kB\n"
    )


def status_field(text: str, key: str) -> str:
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip() == key:
            parts = value.split()
            return parts[0] if parts else ""
    return ""


def stat_line_of(pid: int, name: str, ppid: int, rss_bytes: int) -> str:
    """A /proc/<pid>/stat line, matching the real field numbering.

    Field 2 is the parenthesised comm, field 4 the parent pid and field 24 the resident
    size in pages, which is index 21 of everything after the closing bracket. The collector
    ranks processes with this line only, so the fixture has to be as correct about it as
    about status.
    """
    tail = ["S", str(ppid)] + ["0"] * 19 + [str(rss_bytes // PAGE)] + ["0"] * 45
    return f"{pid} ({name}) " + " ".join(tail) + "\n"


@pytest.fixture
def proc_tree(tmp_path):
    """Materialize a /proc-shaped directory so the collector never touches the real one."""

    def build(*, meminfo: str, vmstat: str, psi: str | None = PSI_CALM,
              procs: dict[str, dict[str, str]] | None = None) -> str:
        (tmp_path / "meminfo").write_text(meminfo, encoding="utf-8")
        (tmp_path / "vmstat").write_text(vmstat, encoding="utf-8")
        if psi is not None:
            (tmp_path / "pressure").mkdir(exist_ok=True)
            (tmp_path / "pressure" / "memory").write_text(psi, encoding="utf-8")
        for pid, files in (procs or {}).items():
            d = tmp_path / pid
            d.mkdir(exist_ok=True)
            for fname, body in files.items():
                (d / fname).write_text(body, encoding="utf-8")
            if "stat" not in files and "status" in files:
                # Real /proc always offers both; a tree without stat would hide the ranking
                # pass from every test.
                (d / "stat").write_text(
                    stat_line_of(
                        int(pid),
                        status_field(files["status"], "Name") or "proc",
                        int(status_field(files["status"], "PPid") or 1),
                        int(status_field(files["status"], "VmRSS") or 0) * KB,
                    ),
                    encoding="utf-8",
                )
        return str(tmp_path)

    return build
