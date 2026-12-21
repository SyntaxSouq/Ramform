"""Inventory and rate fixtures, with no dependency on the host's firmware or privileges."""

import subprocess
from pathlib import Path

from test_linux import busy_tree

from ramform.model import MemorySlot
from ramform.platforms import linux, linux_hardware
from ramform.platforms.linux import LinuxMemorySource, parse_psi, vmstat_rates
from ramform.platforms.linux_hardware import parse_dmi, read_inventory, read_thp

GIB = 1024**3

DMI = """\
Handle 0x0001, DMI type 16, 23 bytes
Physical Memory Array
    Use: System Memory
    Number Of Devices: 3
Handle 0x0002, DMI type 17, 92 bytes
Memory Device
    Array Handle: 0x0001
    Size: 8 GB
    Locator: DIMM_A1
    Type: DDR4
Handle 0x0003, DMI type 17, 92 bytes
Memory Device
    Array Handle: 0x0001
    Size: 16 GB
    Bank Locator: DIMM_B1
    Type: DDR4
Handle 0x0004, DMI type 17, 92 bytes
Memory Device
    Array Handle: 0x0001
    Size: No Module Installed
    Locator: DIMM_B2
    Type: Unknown
Handle 0x0005, DMI type 16, 23 bytes
Physical Memory Array
    Use: Video Memory
    Number Of Devices: 1
Handle 0x0006, DMI type 17, 92 bytes
Memory Device
    Array Handle: 0x0005
    Size: 4 GB
    Locator: Video RAM
"""


def test_dmi_reports_mixed_capacities_explicitly_empty_slots_and_only_system_ram():
    result = parse_dmi(DMI)
    assert result.source == "SMBIOS"
    assert result.installed == 24 * GIB
    assert result.slots == (
        MemorySlot("DIMM_A1", 8 * GIB, "DDR4"), MemorySlot("DIMM_B1", 16 * GIB, "DDR4"),
        MemorySlot("DIMM_B2", 0),
    )


def test_partial_dmi_never_promotes_missing_sizes_or_slots_to_zero():
    result = parse_dmi(DMI.replace("16 GB", "Unknown").replace("Devices: 3", "Devices: 4"))
    assert result.installed is None and result.slots[1].capacity is None
    assert len(result.slots) == 3
    assert parse_dmi("Permission denied") is None


def test_unprivileged_firmware_failure_falls_back_to_only_the_reported_edac_dimms(tmp_path, monkeypatch):
    controller = tmp_path / "devices/system/edac/mc/mc0"
    dimm = controller / "dimm0"
    dimm.mkdir(parents=True)
    (dimm / "size").write_text("8192\n")
    (dimm / "dimm_label").write_text("ChannelA-DIMM0\n")
    (dimm / "dimm_mem_type").write_text("DDR4\n")
    rank = controller / "rank1"
    rank.mkdir()
    (rank / "size").write_text("8192\n")
    monkeypatch.setattr(linux_hardware.shutil, "which", lambda _: "/usr/sbin/dmidecode")

    def no_access(args, **kwargs):
        assert args == ["/usr/sbin/dmidecode", "--type", "16,17"]
        assert kwargs["timeout"] < 1
        return subprocess.CompletedProcess(args, 1, "", "Permission denied")

    monkeypatch.setattr(linux_hardware.subprocess, "run", no_access)
    result = read_inventory(tmp_path, use_firmware=True)
    assert result.source == "Linux EDAC" and result.installed is None
    assert result.slots == (MemorySlot("ChannelA-DIMM0", 8 * GIB, "DDR4"),)
    assert read_inventory(tmp_path / "missing", use_firmware=True) is None


def test_thp_status_reports_the_active_choice_only(tmp_path):
    assert read_thp(tmp_path) is None
    policy = tmp_path / "kernel/mm/transparent_hugepage/enabled"
    policy.parent.mkdir(parents=True)
    policy.write_text("always [madvise] never\n")
    assert read_thp(tmp_path) == "madvise"


def test_psi_distinguishes_missing_averages_from_real_zeroes():
    p = parse_psi("some avg10=0.00 avg60=1.20 avg300=2.30 total=90000\n"
                  "full avg10=0.00 avg300=0.25 total=45000\n")
    assert (p.some_avg10, p.some_avg60, p.some_avg300) == (0.0, 1.2, 2.3)
    assert (p.full_avg10, p.full_avg60, p.full_avg300) == (0.0, None, 0.25)
    assert p.stalled_ms == 45


def test_rates_use_fault_events_and_convert_swap_pages_without_filling_missing_data():
    previous = {"pgfault": 100, "pgmajfault": 20, "pswpin": 4, "pswpout": 10}
    current = {"pgfault": 148, "pgmajfault": 24, "pswpin": 8, "pswpout": 2}
    assert vmstat_rates(previous, current, 2.0, 16384) == {
        "minor_faults_s": 22.0, "major_faults_s": 2.0, "swap_in_bytes_s": 32768.0,
        "swap_out_bytes_s": None,
    }
    assert all(rate is None for rate in vmstat_rates(previous, current, 0.0, 4096).values())
    assert vmstat_rates(previous, {"pgfault": 160}, 2.0, 4096)["minor_faults_s"] is None


def test_capture_stats_and_full_sweep_completion(proc_tree, tmp_path, monkeypatch):
    root = Path(busy_tree(proc_tree, n=3))
    current = 10.0
    monkeypatch.setattr(linux.time, "monotonic", lambda: current)
    src = LinuxMemorySource(str(root), max_apps=2, max_processes=2, budget_ms=0, sys_root=tmp_path / "sys")
    vmstat = root / "vmstat"
    original = vmstat.read_text()
    vmstat.write_text(original + "pgfault 10\npgmajfault 2\npswpin 0\npswpout 0\n")
    with (root / "meminfo").open("a") as meminfo:
        meminfo.write("SwapTotal: 1024 kB\nSwapFree: 768 kB\n")
    first = src.capture().developer
    assert first.minor_faults_s is None and first.swap_used == 256 * 1024
    assert first.collector.scanned == 3 and first.collector.tracked == 2
    assert first.collector.budget_remaining_ms == 0 and first.collector.full_sweep_age_s is None
    current = 12.0
    src.budget_ms = 100
    vmstat.write_text(original + "pgfault 18\npgmajfault 4\npswpin 0\npswpout 0\n")
    second = src.capture().developer
    assert second.minor_faults_s == 3 and second.major_faults_s == 1 and second.swap_in_bytes_s == 0
    assert second.collector.full_sweep_age_s == 0
    assert 0 <= second.collector.budget_remaining_ms <= src.budget_ms
    current = 13.0
    assert src.capture().developer.collector.full_sweep_age_s == 1.0
    assert first.collector.full_sweep_age_s is None
