"""Platform adapters. Selected by :func:`current_source`; each is a pure parser plus a
thin capture layer, so any adapter can be tested from any operating system."""

from __future__ import annotations

import sys

from ramform.platforms.base import MemorySource
from ramform.platforms.linux import LinuxMemorySource


def current_source(*, proc_root: str | None = None) -> MemorySource:
    """Return the adapter for the running OS.

    Only Linux is implemented in v0. The others raise a precise message rather than
    silently degrading to a wrong platform's arithmetic, which is the failure mode that
    would make the whole picture untrustworthy.
    """
    if sys.platform.startswith("linux"):
        return LinuxMemorySource() if proc_root is None else LinuxMemorySource(proc_root)
    if sys.platform == "darwin":
        raise NotImplementedError(
            "macOS adapter pending: vm_stat/host_statistics64 + proc_pid_rusage. "
            "See SPEC.md §4 for the capability differences it must honour."
        )
    if sys.platform.startswith("win"):
        raise NotImplementedError(
            "Windows adapter pending: GlobalMemoryStatusEx + PDH counters + "
            "GetProcessMemoryInfo. See SPEC.md §4."
        )
    raise NotImplementedError(f"unsupported platform: {sys.platform}")


__all__ = ["LinuxMemorySource", "MemorySource", "current_source"]
