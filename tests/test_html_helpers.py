"""Tests for web.routes.html time-display helpers (timezone localization)."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from web.helpers import format_age, format_day, format_relative_date, format_reset
from web.routes.html import group_items_by_date

PARIS = ZoneInfo("Europe/Paris")


@pytest.mark.parametrize(
    "fake_now_utc,event_dt,expected",
    [
        (
            datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc),
            datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc),
            "10:30",
        ),
        (
            datetime(2026, 1, 13, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 1, 12, 23, 30, tzinfo=timezone.utc),
            "00:30",
        ),
        (
            datetime(2026, 1, 14, 11, 0, tzinfo=timezone.utc),
            datetime(2026, 1, 13, 15, 0, tzinfo=timezone.utc),
            "hier, 16:00",
        ),
        (
            datetime(2026, 7, 15, 10, 0, tzinfo=timezone.utc),
            datetime(2026, 7, 15, 8, 0, tzinfo=timezone.utc),
            "10:00",
        ),
        (
            datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc),
            datetime(2026, 1, 13, 14, 0, tzinfo=timezone.utc),
            "mardi 15:00",
        ),
        (
            datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc),
            datetime(2025, 12, 25, 20, 0, tzinfo=timezone.utc),
            "25/12/2025 à 21:00",
        ),
    ],
)
def test_format_relative_date_paris(mocker, fake_now_utc, event_dt, expected):
    mocker.patch("web.helpers.now_local", return_value=fake_now_utc.astimezone(PARIS))
    assert format_relative_date(event_dt) == expected


def test_group_items_late_utc_bucket(mocker):
    fake_now = datetime(2026, 1, 13, 0, 0, tzinfo=timezone.utc)
    mocker.patch("web.helpers.now_local", return_value=fake_now.astimezone(PARIS))
    items = [{"sort_date": datetime(2026, 1, 12, 23, 30, tzinfo=timezone.utc)}]
    groups = group_items_by_date(items)
    assert "aujourd'hui" in groups
    assert len(groups["aujourd'hui"]) == 1


@pytest.mark.parametrize(
    ("day", "expected"),
    [(date(2026, 12, 14), "lundi 14 décembre 2026"), (date(2027, 8, 1), "dimanche 1er août 2027")],
)
def test_format_day_writes_the_day_in_full(day, expected):
    assert format_day(day) == expected


@pytest.mark.parametrize(
    "reset, expected",
    [
        (datetime(2026, 12, 25, 23, 40, tzinfo=timezone.utc), "à 0 h 40"),
        (datetime(2026, 12, 25, 21, 5, tzinfo=timezone.utc), "à 22 h 05"),
        (datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc), "samedi à 5 h"),
        (datetime(2027, 1, 1, 4, 0, tzinfo=timezone.utc), "vendredi à 5 h"),
    ],
)
def test_a_reset_is_told_in_paris_time_with_its_day_when_far(mocker, reset, expected):
    mocker.patch("web.helpers.utcnow", return_value=datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc))

    assert format_reset(reset).replace("\u00a0", " ") == expected


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (30, "à l'instant"),
        (12 * 60, "il y a 12 min"),
        (3 * 3600 + 1800, "il y a 3 h"),
        (50 * 3600, "il y a 2 j"),
    ],
)
def test_an_age_is_told_in_its_largest_unit(mocker, seconds, expected):
    now = datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc)
    mocker.patch("web.helpers.utcnow", return_value=now)

    assert format_age(now - timedelta(seconds=seconds)).replace("\u00a0", " ") == expected
