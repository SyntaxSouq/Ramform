"""PID -> application identity.

A browser is twelve processes and a desktop is forty, so grouping is the difference
between a readable board and a wall of near-duplicates. Grouping is heuristic by nature;
each rule is ordered most-trustworthy first and the fallback is always explicit rather
than silent, so a mis-grouped app is a visible bug instead of an invisible one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DESKTOP_DIRS = (
    os.path.expanduser("~/.local/share/applications"),
    "/usr/share/applications",
    "/var/lib/flatpak/exports/share/applications",
    os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
    "/usr/local/share/applications",
)

# Executables whose child processes are not separate applications.
_HELPER_HINTS = (
    "-renderer",
    "-gpu-process",
    "-broker",
    "crashpad",
    "-zygote",
    "--type=",
    "-sandboxed",
)


@dataclass(frozen=True)
class DesktopEntry:
    app_id: str
    name: str
    icon: str
    exec_basename: str
    wm_class: str


class DesktopIndex:
    """Maps running executables onto .desktop entries for names and icons.

    Built lazily and once: scanning /usr/share/applications costs a few hundred small
    file reads, which is fine at startup and unacceptable inside a 2 Hz tick.
    """

    def __init__(self, dirs: tuple[str, ...] = DESKTOP_DIRS) -> None:
        self.dirs = dirs
        self._by_exec: dict[str, DesktopEntry] = {}
        self._by_class: dict[str, DesktopEntry] = {}
        self._built = False

    def build(self) -> None:
        if self._built:
            return
        for directory in self.dirs:
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            for fname in names:
                if not fname.endswith(".desktop"):
                    continue
                entry = self._parse(os.path.join(directory, fname), fname)
                if entry is None:
                    continue
                if entry.exec_basename:
                    self._by_exec.setdefault(entry.exec_basename, entry)
                if entry.wm_class:
                    self._by_class.setdefault(entry.wm_class.lower(), entry)
        self._built = True

    @staticmethod
    def _parse(path: str, fname: str) -> DesktopEntry | None:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            return None
        fields: dict[str, str] = {}
        for line in text.splitlines():
            key, sep, val = line.partition("=")
            if sep:
                fields.setdefault(key.strip(), val.strip())
        if fields.get("NoDisplay", "").lower() == "true" or fields.get("Hidden", "").lower() == "true":
            return None
        if "Terminal=true" in text and not fields.get("Exec"):
            return None
        exec_line = fields.get("Exec", "")
        # An Exec may be wrapped (env, flatpak run, sh -c); take the real program token.
        tokens = exec_line.split()
        exe = ""
        for token in tokens:
            if token in ("env", "flatpak", "sh", "bash", "dbus-run-session", "systemd-run"):
                continue
            if "=" in token:  # VAR=value prefix
                continue
            exe = os.path.basename(token)
            break
        if not exe:
            return None
        return DesktopEntry(
            app_id=fname[: -len(".desktop")],
            name=fields.get("Name") or fname[: -len(".desktop")],
            icon=fields.get("Icon", ""),
            exec_basename=exe,
            wm_class=fields.get("StartupWMClass", ""),
        )

    def lookup(self, exe_basename: str, comm: str) -> DesktopEntry | None:
        self.build()
        for probe in (exe_basename, comm):
            if not probe:
                continue
            hit = self._by_exec.get(probe)
            if hit is not None:
                return hit
            hit = self._by_class.get(probe.lower())
            if hit is not None:
                return hit
        return None


_index: DesktopIndex | None = None


def get_index() -> DesktopIndex:
    global _index
    if _index is None:
        _index = DesktopIndex()
    return _index


def is_helper(comm: str, exe_basename: str, ppid: int) -> bool:
    """True for sandbox/renderer children that belong to a parent application."""
    if ppid <= 1:
        return False
    lowered = f"{comm} {exe_basename}".lower()
    return any(hint in lowered for hint in _HELPER_HINTS)


def resolve_app(stat, index: DesktopIndex | None = None) -> tuple[str, str, str]:
    """Return ``(app_id, label, icon_key)`` for one process.

    Falls back to the executable basename, which is wrong about branding but never
    wrong about identity: two different binaries never collapse into one block.
    """
    idx = index if index is not None else get_index()
    exe_basename = os.path.basename(stat.exe) if stat.exe else ""
    entry = idx.lookup(exe_basename, stat.comm)
    if entry is not None:
        return entry.app_id, entry.name, entry.icon
    label = exe_basename or stat.comm or f"pid-{stat.pid}"
    return f"exe:{label}", label, ""
