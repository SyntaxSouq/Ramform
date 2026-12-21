"""Palette tests. The palette is a claim about perception, so it is checked as one: what
survives losing color, whether labels are actually readable, and whether the contrast formula
the palette uses agrees with an independent implementation."""

from __future__ import annotations

import pytest

from ramform.ui.palette import (
    AA_RATIO,
    APP_PALETTE,
    HEALTH_COLORS,
    SYSTEM_HUES,
    app_hue,
    assign_hues,
    chrome,
    contrast_ratio,
    health_color,
    hue_for,
    label_plate,
    style_for,
    text_on,
)

SAMPLE_IDS = [f"app-{i}" for i in range(200)]


def wcag(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    """An independent WCAG 2 ratio. Deliberately not the palette's own function: a wrong
    luminance formula would otherwise pass its own test."""

    def lum(c: tuple[int, int, int]) -> float:
        def ch(v: int) -> float:
            v /= 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])

    a, b = lum(fg), lum(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def test_temporary_memory_never_relies_on_color_alone():
    """SPEC §8: texture carries `temporary`. Drop the color entirely and the two regions must
    still be distinguishable — which is what this asserts."""
    own = style_for("brave", "Brave", app_id="brave", is_temporary=False)
    borrowed = style_for("cache:brave", "Brave cache", app_id="brave", is_temporary=True)
    assert not own.is_hatched
    assert borrowed.is_hatched
    assert own.fill[:3] != borrowed.fill[:3]
    assert borrowed.fill[3] < own.fill[3]


def test_an_app_keeps_the_same_hue_whatever_the_board_does_next():
    """Stable across calls and across processes: `hash()` would be salted per run and repaint
    every app on restart, which is the one thing a color-keyed board must not do."""
    assert app_hue("brave") == app_hue("brave")
    assert all(app_hue(name) in APP_PALETTE for name in SAMPLE_IDS)
    used = {app_hue(name) for name in SAMPLE_IDS}
    assert len(used) >= len(APP_PALETTE) - 1  # the hash actually covers the palette


def test_the_palette_is_wide_enough_to_be_worth_using():
    """The claim is about the palette itself, so it is checked as data: every pair has to be
    far enough apart that two neighboring regions are not read as one app."""
    distances = [
        sum((a - b) ** 2 for a, b in zip(c1, c2, strict=True)) ** 0.5
        for i, c1 in enumerate(APP_PALETTE)
        for c2 in APP_PALETTE[i + 1:]
    ]
    assert min(distances) >= 60


def test_visible_apps_get_different_hues_even_when_hashing_would_not():
    """40 concurrent apps is the real case. Fifteen fit the palette distinctly; an id that
    hashes onto a taken slot probes to the next one rather than duplicating its neighbor."""
    fifteen = assign_hues([f"pid-{i}" for i in range(len(APP_PALETTE))])
    assert len(set(fifteen.values())) == len(APP_PALETTE)
    assert len(assign_hues([])) == 0
    # Ordering by id, not by size: a rank change must not repaint an untouched app.
    forward = assign_hues(["brave", "qoder", "shell"])
    reordered = assign_hues(["shell", "brave", "qoder"])
    assert forward == reordered


def test_an_apps_cache_wears_the_apps_own_hue():
    """A block and its hatched neighbor are one application seen two ways, so they must not
    look like two applications."""
    hues = assign_hues(["brave", "qoder"])
    assert hue_for("cache:brave", "brave", hues) == hues["brave"]
    assert hue_for("brave", "brave", hues) == hues["brave"]
    assert hue_for("kernel", None, hues) == SYSTEM_HUES["kernel"]
    assert hue_for("brave", "brave") == app_hue("brave")  # no assignment map still works


def test_labels_over_every_fill_clear_aa_contrast():
    """The board puts a letter on each region. A mid-tone hue clears 4.5:1 with neither black
    nor white, so the label sits on a plate that `label_plate` has pushed far enough."""
    fills = list(SYSTEM_HUES.values()) + list(APP_PALETTE)
    for rgb in fills:
        plate, text = label_plate(rgb)
        assert contrast_ratio(text, plate) >= AA_RATIO, f"{rgb} -> {plate}"
        assert contrast_ratio(text, plate) == pytest.approx(wcag(text, plate), abs=0.01)
        assert contrast_ratio(text_on(rgb), rgb) == pytest.approx(wcag(text_on(rgb), rgb), abs=0.01)


def test_light_and_dark_palettes_are_not_the_same_colors():
    dark = style_for("cache:brave", "Brave", app_id="brave", is_temporary=True, dark=True)
    light = style_for("cache:brave", "Brave", app_id="brave", is_temporary=True, dark=False)
    assert dark.fill[:3] != light.fill[:3]
    # Both themes still have to be readable, not just the one that looks better in a screenshot.
    assert contrast_ratio(dark.text, dark.plate) >= AA_RATIO
    assert contrast_ratio(light.text, light.plate) >= AA_RATIO


@pytest.mark.parametrize("dark", [True, False])
def test_window_chrome_text_meets_aa_on_its_surfaces(dark):
    def rgb(color):
        return tuple(bytes.fromhex(color.lstrip("#")))

    theme = chrome(dark)
    for foreground in (theme.ink, theme.muted, theme.accent):
        for background in (theme.canvas, theme.panel, theme.raised, theme.selection):
            assert wcag(rgb(foreground), rgb(background)) >= AA_RATIO


def test_every_health_band_has_a_color():
    """A missing band would paint the most visible chip in the window an arbitrary color."""
    for health in ("comfortable", "busy", "strained", "thrashing", "unknown"):
        assert health_color(health) in HEALTH_COLORS.values()
    assert health_color("nonsense") == health_color("unknown")


def test_the_ownerless_cache_wears_the_system_hue_not_an_app_hue():
    """`cache:system` is the disk cache nobody mapped. Treating "system" as an app id handed the
    largest borrowed region a color that no row of the list explained."""
    assert hue_for("cache:system", None) == SYSTEM_HUES["cache:system"]
    assert hue_for("cache:brave", "brave") == app_hue("brave")


def test_a_system_region_drawn_solid_is_not_one_of_the_app_hues():
    """Hatched regions are told apart by texture, so only the solid system buckets have to keep
    their distance from the app palette: a shared hue there reads as "the same program, twice"."""
    solid = {k: SYSTEM_HUES[k] for k in ("kernel", "other-apps", "unaccounted", "free")}
    for key, color in solid.items():
        near = min(max(abs(a - b) for a, b in zip(color, app, strict=True)) for app in APP_PALETTE)
        assert near >= 45, f"{key} is only {near} away from an application hue"
