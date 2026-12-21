"""Color and texture policy, kept free of Qt so it can be asserted on plain tuples.

The rule from SPEC.md §8 is that **texture carries "temporary", not hue**. Two consequences
drive this module:

* An app's hue must survive being renamed, re-ranked or colorblind-simulated, so hues come
  from a stable hash of the app id rather than a position in a list that shuffles every
  time a browser spawns another process.
* Fill alpha is not allowed to be the only signal for a borrowed region — the hatch is what
  says "the kernel hands this back", and it is drawn even at full opacity so grayscale and
  deuteranopia both keep the distinction.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass

# The lightness a label has to clear WCAG AA against. A mid-tone fill can reach 4.5:1 with
# neither black nor white, so `label_plate` darkens the chip behind the letter until it does
# instead of the spec quietly dropping to 3:1.
AA_RATIO = 4.5


@dataclass(frozen=True)
class Chrome:
    canvas: str
    panel: str
    raised: str
    stroke: str
    ink: str
    muted: str
    accent: str
    selection: str
    socket: str
    module: tuple[int, int, int]
    contacts: tuple[int, int, int]


DARK = Chrome(
    "#10131a", "#171c26", "#222a38", "#303a4d", "#f0f4fb", "#aebad0", "#a9b8ff",
    "#323f67", "#10151f", (35, 44, 60), (163, 138, 88),
)
LIGHT = Chrome(
    "#eef1f7", "#fbfcff", "#e7ecf7", "#cdd5e5", "#172236", "#4c5a72", "#3d529b",
    "#dbe3fa", "#d2dae8", (227, 233, 245), (153, 118, 50),
)


def chrome(dark: bool) -> Chrome:
    return DARK if dark else LIGHT

# System categories get fixed hues; applications get stable ones derived from their id, so
# the same app is the same color in every frame and on every machine.
SYSTEM_HUES: dict[str, tuple[int, int, int]] = {
    "tmpfs": (182, 137, 237),         # orchid: RAM-backed files, not file cache
    "cache:system": (68, 171, 164),   # teal with a hatch: disk cache with no owner
    "kernel": (114, 135, 165),        # steel: memory needed by the operating system
    "free": (54, 63, 81),             # slate recesses; painted as sockets
    "unknown": (70, 76, 90),
    # Not a kind of memory: the bytes the kernel's counters did not place. It gets its own
    # muted tone so the board can show a shortfall without silently coloring it as an app.
    "unaccounted": (212, 137, 110),    # copper: an accounting gap, not a reclaimable pool
    "other-apps": (170, 162, 145),   # stone: processes without a dedicated app row
}

HEALTH_COLORS: dict[str, tuple[int, int, int]] = {
    "comfortable": (72, 176, 128),
    "busy": (214, 176, 82),
    "strained": (226, 130, 70),
    "thrashing": (224, 84, 84),
    "unknown": (128, 132, 146),
}

# Fifteen hues chosen so that every pair is at least 60 units apart in RGB (asserted in the
# tests). A generated wheel cannot promise that: two of 40 hashed hues land 8 units apart,
# which reads as "the same app in two places". Past fifteen visible apps two share a hue and
# the letter is what separates them — the honest limit of any RGB palette.
APP_PALETTE: tuple[tuple[int, int, int], ...] = (
    (228, 167, 53), (97, 183, 232), (41, 157, 110), (239, 220, 117), (31, 112, 166),
    (208, 99, 41), (218, 134, 175), (144, 111, 224), (147, 193, 79), (40, 173, 180),
    (224, 88, 121), (157, 103, 77), (79, 101, 214), (184, 74, 189), (113, 215, 162),
)


@dataclass(frozen=True)
class Style:
    """Everything the painter needs for one block, in plain RGBA tuples.

    ``hue`` is the app's or category's color before any softening, so the list beside the board
    can show an application and its cached region as the same thing drawn two ways.
    """

    fill: tuple[int, int, int, int]
    hatch: tuple[int, int, int] | None  # None means "solid: this memory is not on loan"
    edge: tuple[int, int, int]
    label: str
    plate: tuple[int, int, int]  # chip behind the glyph, see label_plate()
    text: tuple[int, int, int]
    hue: tuple[int, int, int] | None = None

    @property
    def is_hatched(self) -> bool:
        return self.hatch is not None


def app_hue(app_id: str) -> tuple[int, int, int]:
    """A stable hue for one application id, independent of what else is on screen.

    ``zlib.crc32`` rather than :func:`hash`, because CPython salts string hashes per process
    and an app that changes color between runs defeats the point of a stable hue. A window
    showing several apps should use :func:`assign_hues` instead, which keeps them apart.
    """
    return APP_PALETTE[zlib.crc32(app_id.encode("utf-8")) % len(APP_PALETTE)]


def assign_hues(app_ids: list[str] | tuple[str, ...]) -> dict[str, tuple[int, int, int]]:
    """One distinct hue per visible application, decided without looking at memory.

    The ordering is by id rather than by size, because an application must not change color
    merely because something else started using more RAM — that would make the board's most
    obvious visual property the least stable one.
    """
    slots = len(APP_PALETTE)
    taken: set[int] = set()
    out: dict[str, tuple[int, int, int]] = {}
    for app_id in sorted(set(app_ids)):
        start = zlib.crc32(app_id.encode("utf-8")) % slots
        probe = next((p for p in ((start + i) % slots for i in range(slots)) if p not in taken),
                     start)
        taken.add(probe)
        out[app_id] = APP_PALETTE[probe]
    return out


def hue_for(
    key: str,
    app_id: str | None,
    hues: dict[str, tuple[int, int, int]] | None = None,
) -> tuple[int, int, int]:
    def for_app(identifier: str) -> tuple[int, int, int]:
        return (hues or {}).get(identifier) or app_hue(identifier)

    if key in SYSTEM_HUES:
        return SYSTEM_HUES[key]
    if key.startswith("cache:"):
        # The cache run of an app keeps its app hue, so a block and its hatched neighbor read
        # as one thing seen two ways rather than as two applications.
        return for_app(key.split(":", 1)[1])
    if app_id:
        return for_app(app_id)
    return SYSTEM_HUES.get(key, (120, 124, 138))


def style_for(
    key: str,
    label: str,
    *,
    app_id: str | None = None,
    is_temporary: bool = False,
    dark: bool = True,
    hues: dict[str, tuple[int, int, int]] | None = None,
) -> Style:
    """One block's fill/hatch/edge.

    ``is_temporary`` decides the texture; the fill alpha only softens it. A borrowed region at
    full opacity would still be hatched, and that is the part a colorblind user relies on.
    """
    r, g, b = hue_for(key, app_id, hues)
    edge = _mix((r, g, b), (255, 255, 255) if dark else (0, 0, 0), 0.22)
    plate, text = label_plate((r, g, b), dark=dark)
    if not is_temporary:
        return Style(fill=(r, g, b, 255), hatch=None, edge=edge, label=label,
                     plate=plate, text=text, hue=(r, g, b))
    soft = _mix((r, g, b), (27, 34, 49) if dark else (250, 250, 252), 0.45)
    return Style(fill=(*soft, 198), hatch=edge, edge=edge, label=label,
                 plate=plate, text=text, hue=(r, g, b))


def label_plate(
    bg: tuple[int, int, int],
    *,
    dark: bool = True,
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Push a fill toward the theme's extreme until its label clears AA.

    Mid-tone hues clear 4.5:1 with neither black nor white, and a hue that only appears once
    the app list is long is exactly the one nobody expects to be unreadable. Returning the
    (plate, text) pair keeps the guarantee checkable without a painter or a display.
    """
    toward = (10, 11, 15) if dark else (255, 255, 255)
    for step in range(13):
        candidate = _mix(bg, toward, step / 12.0)
        text = text_on(candidate)
        if contrast_ratio(text, candidate) >= AA_RATIO:
            return candidate, text
    return toward, text_on(toward)


def contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    """WCAG 2 contrast ratio, so the palette's promise is a number and not an opinion."""
    a, b = _luminance(fg), _luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def health_color(health: str) -> tuple[int, int, int]:
    return HEALTH_COLORS.get(health, HEALTH_COLORS["unknown"])


def text_on(bg: tuple[int, int, int]) -> tuple[int, int, int]:
    """Black or white text, whichever is farther from the fill in WCAG luminance."""
    dark, light = (16, 18, 24), (244, 246, 250)
    return dark if _luminance(bg) > 0.42 else light


def _luminance(c: tuple[int, int, int]) -> float:
    def ch(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def _mix(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[int, int, int]:
    r, g, bl = (round(x + (y - x) * t) for x, y in zip(a, b, strict=True))
    return r, g, bl
