"""Unprivileged Linux hardware inventory; never infer empty slots from missing files."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from ramform.model import MemoryInventory, MemorySlot

_DMI_HEADER = re.compile(r"^Handle .*?, DMI type (\d+),", flags=re.MULTILINE)
_SIZE = re.compile(r"(\d+)\s+(kB|MB|GB|TB)", flags=re.IGNORECASE)
_POWERS = {"kb": 1, "mb": 2, "gb": 3, "tb": 4}


def clean(value: str) -> str:
    value = " ".join(value.split())
    return "" if value.lower() in {"unknown", "not specified", "not provided", "none", "other"} else value


def parse_dmi(text: str) -> MemoryInventory | None:
    """Use memory-array records to exclude known non-system devices and verify completeness."""
    arrays: dict[str, tuple[str, int | None]] = {}
    devices: list[tuple[str, MemorySlot]] = []
    headers = list(_DMI_HEADER.finditer(text))
    for index, header in enumerate(headers):
        kind = header[1]
        if kind not in {"16", "17"}:
            continue
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        fields = {}
        for line in text[header.end():end].splitlines():
            key, sep, value = line.strip().partition(":")
            if sep:
                fields[key] = value.strip()
        if kind == "16":
            handle = header[0].split()[1].rstrip(",")
            count = fields.get("Number Of Devices", "")
            arrays[handle] = (fields.get("Use", ""), int(count) if count.isdecimal() else None)
            continue
        size = fields.get("Size", "")
        match = _SIZE.fullmatch(size)
        capacity = int(match[1]) * 1024 ** _POWERS[match[2].lower()] if match else None
        if size in {"No Module Installed", "Not Installed"}:
            capacity = 0
        locator = clean(fields.get("Locator", "")) or clean(fields.get("Bank Locator", ""))
        devices.append((fields.get("Array Handle", ""), MemorySlot(locator, capacity,
                                                                    clean(fields.get("Type", "")))))

    system = {handle for handle, (use, _) in arrays.items() if use == "System Memory"}
    if arrays and not system:
        return None
    slots = tuple(slot for handle, slot in devices if not arrays or handle in system)
    if not slots or not any(slot.capacity is not None for slot in slots):
        return None
    complete = bool(system) and len(arrays) == sum(bool(use) for use, _ in arrays.values())
    complete = complete and all(
        sum(array == handle for array, _ in devices) == arrays[handle][1] for handle in system
    )
    complete = complete and all(handle in arrays for handle, _ in devices)
    installed = sum(slot.capacity or 0 for slot in slots) if complete and all(
        slot.capacity is not None for slot in slots
    ) else 0
    return MemoryInventory("SMBIOS", slots, installed or None)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def read_edac(sys_root: Path) -> MemoryInventory | None:
    slots = []
    root = sys_root / "devices/system/edac/mc"
    controllers = sorted(root.glob("mc[0-9]*"))
    for controller in controllers:
        # Rank nodes are not physical DIMM slots; never multiply-count a multi-rank stick.
        for dimm in sorted(controller.glob("dimm[0-9]*")):
            size = _read(dimm / "size")
            if not size.isdecimal():
                continue
            label = clean(_read(dimm / "dimm_label")) or f"{controller.name}/{dimm.name}"
            slots.append(MemorySlot(label, int(size) * 1024**2, clean(_read(dimm / "dimm_mem_type"))))
    return MemoryInventory("Linux EDAC", tuple(slots)) if slots else None


def read_inventory(sys_root: Path, *, use_firmware: bool) -> MemoryInventory | None:
    edac = read_edac(sys_root)
    tool = shutil.which("dmidecode") if use_firmware else None
    if not tool:
        return edac
    try:
        result = subprocess.run(
            [tool, "--type", "16,17"], capture_output=True, timeout=0.5, check=False,
            encoding="utf-8", errors="replace", env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return edac
    dmi = parse_dmi(result.stdout) if result.returncode == 0 else None
    return dmi if dmi and (dmi.installed is not None or edac is None) else edac


def read_thp(sys_root: Path) -> str | None:
    text = _read(sys_root / "kernel/mm/transparent_hugepage/enabled")
    match = re.search(r"\[([a-z_]+)\]", text)
    return match[1] if match else None
