"""Source entry formatting through the existing review page imports."""

import pytest

from corpuslm import review_page


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (None, ""),
        ("45", ""),
        (0, ""),
        (-1, ""),
        (45.9, "45 s"),
        (60, "1 min"),
        (3599, "59 min"),
        (8460, "2 h 21 min"),
    ],
)
def test_duration_units_and_unknown_values(seconds, expected):
    assert review_page._duration(seconds) == expected


@pytest.mark.parametrize(
    "title, heading",
    [
        ("  Morning walk  ", "Morning walk"),
        ("", "Thu 1970-01-01 01:01 · bee:1"),
        (None, "Thu 1970-01-01 01:01 · bee:1"),
    ],
)
def test_source_entry_keeps_local_clock_and_absolute_sort_time(title, heading):
    source = {
        "id": "bee:1",
        "title": title,
        "published_at": "1970-01-01T01:01:00+01:00",
        "duration_seconds": 8460,
    }
    assert review_page._source_entry(source) == {
        "id": "bee:1",
        "heading": heading,
        "recorded": "Thu 1970-01-01 01:01",
        "sort": 60.0,
        "duration": "2 h 21 min",
    }


@pytest.mark.parametrize("published_at", [None, "", "not-a-time"])
def test_source_entry_falls_back_to_id_without_a_readable_time(published_at):
    source = {"id": "bee:1", "published_at": published_at}
    assert review_page._source_entry(source) == {
        "id": "bee:1",
        "heading": "bee:1",
        "recorded": "",
        "sort": 0,
        "duration": "",
    }
