from datetime import datetime
from zoneinfo import ZoneInfo

from gcrp.display_preferences import format_display_time


def test_readable_dates_follow_the_local_day_and_year():
    now = datetime(2026, 12, 11, 0, 3, tzinfo=ZoneInfo("Europe/Moscow"))
    assert format_display_time("2026-12-10T21:02:00Z", "readable", now=now) == "сегодня в 00:02"
    assert format_display_time("2026-12-10T20:59:00Z", "readable", now=now) == "вчера в 23:59"
    assert format_display_time("2026-12-09T11:05:00Z", "readable", now=now) == "9 декабря в 14:05"
    assert format_display_time("2025-12-09T11:05:00Z", "readable", now=now) == "9 декабря 2025 в 14:05"
    assert format_display_time("2026-12-10T21:02:00Z", "numeric", now=now) == "11.12.2026 · 00:02"
    assert format_display_time("2026-12-10T21:02:00Z", "short", now=now) == "00:02"
    assert format_display_time("2026-12-09T11:05:00Z", "short", now=now) == "09.12 · 14:05"
    assert format_display_time("2025-12-09T11:05:00Z", "short", now=now) == "09.12.2025 · 14:05"
