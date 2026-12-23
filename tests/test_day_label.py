"""timeutil.day_label: день записи словами и числом, по полуночи пояса."""
import datetime as dt
from zoneinfo import ZoneInfo

from app import timeutil

TZ = "Europe/Warsaw"


def ts(y, m, d, h=12, mi=0, tz=TZ):
    return dt.datetime(y, m, d, h, mi, tzinfo=ZoneInfo(tz)).timestamp()


NOW = ts(2026, 12, 23, 10, 0)


def test_same_day_is_today():
    assert timeutil.day_label(TZ, ts(2026, 12, 23, 0, 1), NOW) == "today"
    assert timeutil.day_label(TZ, ts(2026, 12, 23, 9, 59), NOW) == "today"


def test_previous_day_is_yesterday_with_date():
    assert timeutil.day_label(TZ, ts(2026, 12, 22, 23, 59), NOW) == "yesterday (22 Dec)"
    assert timeutil.day_label(TZ, ts(2026, 12, 22, 0, 0), NOW) == "yesterday (22 Dec)"


def test_midnight_not_24_hours():
    now = ts(2026, 12, 23, 0, 10)
    assert timeutil.day_label(TZ, ts(2026, 12, 22, 23, 50), now) == "yesterday (22 Dec)"   # 20 минут назад, но вчера
    assert timeutil.day_label(TZ, ts(2026, 12, 23, 0, 1), now) == "today"


def test_older_has_weekday_and_date():
    d = dt.date(2026, 12, 21)
    assert timeutil.day_label(TZ, ts(2026, 12, 21, 12), NOW) == f"{timeutil.WEEKDAYS[d.weekday()][:3]} 21 Dec"
    assert timeutil.day_label(TZ, ts(2026, 12, 21, 12), NOW).endswith("21 Dec")


def test_future_ts_is_today():
    assert timeutil.day_label(TZ, NOW + 3 * 86400, NOW) == "today"


def test_month_and_year_change():
    now = ts(2027, 1, 1, 10)
    assert timeutil.day_label(TZ, ts(2026, 12, 31, 23, 0), now) == "yesterday (31 Dec)"
    old = timeutil.day_label(TZ, ts(2026, 12, 30, 12), now)
    assert old.endswith("30 Dec") and old[:3] in {w[:3] for w in timeutil.WEEKDAYS}


def test_tz_decides_the_day():
    t = ts(2026, 12, 22, 23, 30, tz="UTC")           # 00:30 23 Dec в Варшаве
    assert timeutil.day_label(TZ, t, NOW) == "today"
    assert timeutil.day_label("UTC", t, ts(2026, 12, 23, 10, tz="UTC")) == "yesterday (22 Dec)"


def test_now_defaults_to_real_time(monkeypatch):
    monkeypatch.setattr(timeutil.time, "time", lambda: NOW)
    assert timeutil.day_label(TZ, ts(2026, 12, 22, 12)) == "yesterday (22 Dec)"


def test_day_month_short_english_month():
    assert timeutil.day_month(TZ, ts(2026, 12, 23, 10)) == "23 Dec"
    assert timeutil.day_month(TZ, ts(2027, 1, 1, 0, 5)) == "1 Jan"
    assert timeutil.day_month("UTC", ts(2026, 12, 31, 23, 30, tz="UTC")) == "31 Dec"
    assert timeutil.day_month(TZ, ts(2026, 12, 31, 23, 30, tz="UTC")) == "1 Jan"     # пояс решает число и месяц
    assert timeutil.MONTHS[0] == "Jan" and len(timeutil.MONTHS) == 12
