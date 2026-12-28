from datetime import datetime

import pytest

from backup_hub.schedule import describe, next_after, parse


def at(text):
    return datetime.fromisoformat(text)


@pytest.mark.parametrize("schedule, moment, expected", [
    ("hourly", "2026-12-23 10:00:00", "2026-12-23 11:00:00"),
    ("hourly", "2026-12-23 10:59:59", "2026-12-23 11:00:00"),
    ("hourly", "2026-12-31 23:30:00", "2027-01-01 00:00:00"),
    ("daily 03:00", "2026-12-23 02:59:59", "2026-12-23 03:00:00"),
    ("daily 03:00", "2026-12-23 03:00:00", "2026-12-24 03:00:00"),
    ("daily 23:59", "2026-12-31 23:59:30", "2027-01-01 23:59:00"),
    ("weekly 6 02:00", "2026-12-27 01:00:00", "2026-12-27 02:00:00"),  # Sonntag
    ("weekly 6 02:00", "2026-12-27 02:00:00", "2027-01-03 02:00:00"),
    ("weekly 0 08:30", "2026-12-23 12:00:00", "2026-12-28 08:30:00"),
])
def test_next_after(schedule, moment, expected):
    assert next_after(parse(schedule), at(moment)) == at(expected)


@pytest.mark.parametrize("text", ["manual", "connect"])
def test_these_have_no_fixed_time(text):
    assert next_after(parse(text), at("2026-12-23 10:00")) is None


@pytest.mark.parametrize("text", ["", "daily", "daily 24:00", "daily 3:0", "weekly 03:00", "weekly 7 02:00",
                                  "hourly 03:00", "*-*-* 03:00:00", "manual x"])
def test_parse_rejects(text):
    with pytest.raises(ValueError, match="Zeitplan"):
        parse(text)


@pytest.mark.parametrize("text, words", [
    ("connect", "Bei jedem Anschließen"), ("manual", "Nur von Hand"), ("hourly", "Stündlich"),
    ("daily 03:00", "Täglich um 03:00"), ("weekly 6 02:00", "Sonntags um 02:00"),
])
def test_describe(text, words):
    assert describe(parse(text)) == words
