from datetime import datetime, timezone

import pytest

from app.scheduler import convert_dow, next_runs, validate_cron


@pytest.mark.parametrize("expr", ["0 6 * * *", "*/15 * * * *", "30 7 * * 1-5", "0 2 * * 0", "0 2 * * 7",
                                  "0 3 1 * *", "0 0 * * sun", "5 4 * jan,jul *", "0 */6 * * *"])
def test_valid_cron(expr):
    assert validate_cron(expr) is None


@pytest.mark.parametrize("expr,fragment", [
    ("0 6 * *", "5 fields"),
    ("0 6 * * * *", "5 fields"),
    ("61 * * * *", "invalid cron"),
    ("0 25 * * *", "invalid cron"),
    ("0 6 1 * 1", "either day-of-month or day-of-week"),
    ("0 6 * * 8", "day-of-week"),
    ("0 6 * * 5-1", "backwards"),
    ("abc", "5 fields"),
])
def test_invalid_cron(expr, fragment):
    error = validate_cron(expr)
    assert error is not None and fragment in error


@pytest.mark.parametrize("field,expected", [
    ("*", "*"), ("0", "sun"), ("7", "sun"), ("1-5", "mon,tue,wed,thu,fri"), ("5-7", "sun,fri,sat"),
    ("0,6", "sun,sat"), ("*/2", "sun,tue,thu,sat"), ("mon-fri", "mon,tue,wed,thu,fri"), ("0-6", "*"),
])
def test_convert_dow_uses_cron_numbering(field, expected):
    assert convert_dow(field) == expected


def test_sunday_schedule_fires_on_sunday():
    # 2026-11-16 is a Monday. Cron "0" must mean Sunday, not APScheduler's Monday.
    start = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
    runs = next_runs("0 2 * * 0", count=2, now=start, timezone=timezone.utc)
    assert [r.weekday() for r in runs] == [6, 6]
    assert runs[0] == datetime(2026, 11, 22, 2, 0, tzinfo=timezone.utc)


def test_next_runs_every_six_hours():
    start = datetime(2026, 11, 16, 1, 30, tzinfo=timezone.utc)
    runs = next_runs("0 */6 * * *", count=3, now=start, timezone=timezone.utc)
    assert [r.hour for r in runs] == [6, 12, 18]
