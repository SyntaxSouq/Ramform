"""Simple-mode wording. The copy must never contradict the numbers underneath it."""

from __future__ import annotations

import dataclasses

from test_board import GIB, MIB, snap

from ramform.model import AppUsage, Pressure, PressureKind
from ramform.voice import caveat, describe_app, describe_bucket, headline, health


def test_headline_corrects_the_cache_misreading():
    """The entire product thesis, expressed as one sentence."""
    s = snap(apps=[AppUsage(app_id="a", label="A", own=1 * GIB)])
    text = headline(s)
    assert "but only" in text
    assert "really in use" in text


def test_headline_stops_correcting_when_there_is_nothing_to_correct():
    s = snap(apps=[AppUsage(app_id="a", label="A", own=6 * GIB)], cache=0, slab=0,
             blockdev=0, free=1 * GIB)
    text = headline(s)
    assert "but only" not in text
    assert "available" in text


def test_headline_numbers_agree_with_the_model():
    s = snap(apps=[AppUsage(app_id="a", label="A", own=1 * GIB)])
    assert str(round(s.available / GIB)) in headline(s)


def test_advice_is_withheld_until_pressure_justifies_it():
    calm = snap(apps=[])
    assert health(calm)[1] == ""

    stressed = dataclasses.replace(calm, pressure=Pressure(PressureKind.PSI, some_avg10=70.0))
    title, advice = health(stressed)
    assert "stall" in title.lower()
    assert advice  # only now is "close something" honest advice


def test_app_line_shows_the_temporary_split_when_the_platform_supports_it():
    app = AppUsage(app_id="brave", label="Brave", own=1 * GIB, borrowed=2 * GIB)
    s = snap(apps=[app])
    line = describe_app(s, app, "A")
    assert "1 GiB that matters" in line
    assert "2 GiB of file copies" in line
    assert "67%" in line


def test_app_line_omits_a_trivial_cache_share():
    """Saying 'plus 2 MiB of copies' every row would teach nothing and add noise."""
    app = AppUsage(app_id="tiny", label="Tiny", own=1 * GIB, borrowed=1 * MIB)
    assert "file copies" not in describe_app(snap(apps=[app]), app, "A")


def test_app_line_degrades_when_the_os_cannot_split_it():
    app = AppUsage(app_id="x", label="X", own=500 * MIB, borrowed=2 * GIB)
    s = snap(apps=[app], caps=())
    line = describe_app(s, app, "A")
    assert "file copies" not in line  # never present a number the platform can't support
    assert "500 MiB" in line


def test_bucket_wording_never_calls_cache_wasted():
    s = snap(apps=[])
    bucket = next(b for b in s.buckets if b.kind.value == "file_cache")
    text = describe_bucket(bucket)
    assert "wasted" not in text
    assert "comes back the instant" in text


def test_caveat_names_the_unaccounted_gap():
    s = snap(apps=[AppUsage(app_id="a", label="A", own=1 * MIB)], unaccounted=200 * MIB)
    assert "not explained" in caveat(s)


def test_caveat_lists_missing_platform_capabilities():
    s = snap(apps=[], caps=())
    text = caveat(s)
    assert "cannot split each app's memory" in text
    assert "pressure here is estimated" in text


def test_clean_snapshot_produces_no_caveat():
    s = snap(apps=[AppUsage(app_id="a", label="A", own=1 * GIB, borrowed=1 * MIB)],
             unaccounted=0)
    assert caveat(s) == ""


def test_stale_app_rows_are_admitted_not_hidden():
    """The per-app sweep is budgeted, so a row can be seconds old while the totals are
    live. The product promises to state that rather than let both look equally fresh."""
    s = snap(apps=[AppUsage(app_id="a", label="A", own=1 * GIB, age_s=42.0)])
    text = caveat(s)
    assert "42 s ago" in text
    assert "totals above are live" in text
    fresh = snap(apps=[AppUsage(app_id="a", label="A", own=1 * GIB, age_s=2.0)])
    assert caveat(fresh) == ""


def test_an_unmeasured_app_is_worded_as_an_upper_bound():
    """Resident size counts shared pages in full, so an estimate is not the same claim as a
    measurement and must not be printed with the same confidence."""
    app = AppUsage(app_id="x", label="X", own=900 * MIB, exact=False)
    line = describe_app(snap(apps=[app]), app, "A")
    assert "up to 900 MiB" in line
    assert "still measuring" in line
    assert "that matters" not in line


def test_caveat_counts_the_apps_the_sweep_has_not_reached():
    s = snap(apps=[
        AppUsage(app_id="a", label="A", own=1 * GIB),
        AppUsage(app_id="b", label="B", own=1 * GIB, exact=False),
    ])
    text = caveat(s)
    assert text.startswith("1 app sizes are upper bounds")


def test_another_users_app_is_not_worded_as_still_being_measured():
    app = AppUsage(app_id="sshd", label="sshd", own=900 * MIB, exact=False, foreign=True)
    line = describe_app(snap(apps=[app]), app, "S")
    assert "up to 900 MiB" in line
    assert "another user" in line
    assert "still measuring" not in line


def test_caveat_keeps_a_permission_gap_out_of_the_count_of_pending_sizes():
    """A row that will never be refined must not be lumped into "so far", the one word that
    teaches the user that waiting helps."""
    s = snap(apps=[
        AppUsage(app_id="a", label="A", own=1 * GIB, exact=False),
        AppUsage(app_id="b", label="B", own=1 * GIB, exact=False, foreign=True),
    ])
    text = caveat(s)
    assert "1 app sizes are upper bounds so far" in text
    assert "1 app runs as another user" in text
