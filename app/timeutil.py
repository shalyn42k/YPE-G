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


def at(tz: str, ts: float | None = None) -> dt.datetime:
    """Момент ts в поясе tz; пустое ts (None или 0) — «сейчас» по часам персоны, как всегда было в core/life/state.py.
    Единственное место, где время превращается в местное."""
    return dt.datetime.fromtimestamp(ts or clock(), ZoneInfo(tz))


def hm(tz: str, ts: float | None = None) -> str:
    return at(tz, ts).strftime("%H:%M")


def weekday(tz: str, ts: float | None = None) -> str:
    return WEEKDAYS[at(tz, ts).weekday()]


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
