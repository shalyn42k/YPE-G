from __future__ import annotations

import datetime as dt
import time
from zoneinfo import ZoneInfo


# Сдвиг «часов на стене» персоны, сек. В жизни 0; replay ставит время момента из экспорта, чтобы персона видела
# тот же час и день недели, что тогда (а не «сейчас ночь — я сплю»). Базу, таймеры и сессии не трогает.
SHIFT = 0.0


def clock() -> float:
    return time.time() + SHIFT


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def at(tz: str, ts: float | None = None) -> dt.datetime:
    """Момент ts в поясе tz; пустое ts (None или 0) — «сейчас» по часам персоны, как всегда было в core/life/state.py.
    Единственное место, где время превращается в местное."""
    return dt.datetime.fromtimestamp(ts or clock(), ZoneInfo(tz))


def hm(tz: str, ts: float | None = None) -> str:
    return at(tz, ts).strftime("%H:%M")


def weekday(tz: str, ts: float | None = None) -> str:
    return WEEKDAYS[at(tz, ts).weekday()]


def day_month(tz: str, ts: float | None = None) -> str:
    """Число и месяц в поясе tz: «23 Dec»."""
    d = at(tz, ts)
    return f"{d.day} {MONTHS[d.month - 1]}"


def day_label(tz: str, ts: float, now: float | None = None) -> str:
    """День записи для модели по полуночи пояса tz: today / yesterday (22 Dec) / Mon 21 Dec. ts позже now — today; пустое ts —
    today. now по умолчанию — clock() (часы персоны со сдвигом переигровки), как у at()."""
    ref = at(tz, now if now is not None else clock()).date()
    d = at(tz, ts).date()
    if d >= ref:
        return "today"
    if (ref - d).days == 1:
        return f"yesterday ({day_month(tz, ts)})"
    return f"{WEEKDAYS[d.weekday()][:3]} {day_month(tz, ts)}"


def day_key(tz: str, ts: float | None = None, reset_hour: int = 0) -> str:
    """Дата «дня» в поясе tz; день начинается в reset_hour (например, в 4 утра)."""
    d = dt.datetime.fromtimestamp(ts if ts is not None else time.time(), ZoneInfo(tz)) - dt.timedelta(hours=reset_hour)
    return d.date().isoformat()


def next_at(hhmm: str, tz: str, after: float | None = None) -> float:
    """Ближайший момент HH:MM в поясе tz (unix time)."""
    h, m = map(int, hhmm.split(":"))
    base = dt.datetime.fromtimestamp(after if after is not None else time.time(), ZoneInfo(tz))
    t = base.replace(hour=h, minute=m, second=0, microsecond=0)
    if t.timestamp() <= base.timestamp():
        t = (base + dt.timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)
    return t.timestamp()
