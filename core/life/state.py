"""Общее состояние персонажа (SQLite, таблица state) и мелкие помощники для навыков.

Все «личные» строки и числа — из конфига (behavior.*), здесь только значения по умолчанию.
"""
from __future__ import annotations

import datetime as dt
import random
import re
import time
from zoneinfo import ZoneInfo

DEFAULT_IMPORTANT = (
    r"срочн|проснись|просыпайся|вставай|разбуж|важн|сервер|упал|лежит|не работает|сломал|ошибк|баг|работ[аеуы]|на работе|"
    r"учёб|учеб|пар[аыу]\b|дедлайн|экзамен|сесси|деньг|оплат|банк|перевод|калори|ккал|съел|поел|вес\b|здоров|болит|плохо|врач|"
    r"больниц|напомни|запиши|запомни|поставь|сделай|скинь|пришли|ответь|отвечай|игнор|заметк|пароль|найди|найти|посмотри|"
    r"проверь|глянь|открой|добавь|удали|исправь|почини|данные|файл|ссылк|сколько стоит|расписани|обсидиан|obsidian"
)


def her_tz(ctx) -> str:
    return ctx.cfg.get("persona.tz")


def his_tz(ctx) -> str:
    return ctx.cfg.get("owner.tz")


def _at(tz: str, ts: float | None) -> dt.datetime:
    from app.timeutil import clock
    return dt.datetime.fromtimestamp(ts or clock(), ZoneInfo(tz))


def hour_in(tz: str, ts: float | None = None) -> int:
    return _at(tz, ts).hour


def hm(tz: str, ts: float | None = None) -> str:
    return _at(tz, ts).strftime("%H:%M")


def day(tz: str, ts: float | None = None) -> str:
    return _at(tz, ts).date().isoformat()


def weekday(tz: str) -> str:
    return ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][_at(tz, None).weekday()]


def important_rx(ctx) -> re.Pattern:
    extra = ctx.cfg.get("behavior.importantExtra") or ""
    return re.compile(DEFAULT_IMPORTANT + (f"|{extra}" if extra else ""), re.I)


def owner_name(ctx) -> str:
    return ctx.cfg.get("owner.name") or "the owner"


# --- сон ------------------------------------------------------------------------
def sleep_state(db) -> dict:
    return db.get("sleep", {}) or {}


def asleep(db) -> bool:
    s = sleep_state(db)
    return bool(s.get("asleep") and time.time() < (s.get("wakeAt") or 0))


def next_in_tz(hhmm: str, tz: str) -> float:
    from app.timeutil import next_at
    return next_at(hhmm, tz)


def random_wake(ctx) -> str:
    a, b = ctx.cfg.get("behavior.sleep.wakeWindow") or ["08:30", "10:30"]
    to_min = lambda s: int(s.split(":")[0]) * 60 + int(s.split(":")[1])
    m = random.randint(to_min(a), to_min(b))
    return f"{m // 60}:{m % 60:02d}"


def go_sleep(ctx, wake_at: str | None = None, auto: bool = False) -> float:
    w = wake_at if wake_at and re.match(r"^\d{1,2}:\d{2}$", wake_at) else random_wake(ctx)
    wake = next_in_tz(w, her_tz(ctx))
    ctx.db.set("sleep", {"asleep": True, "since": time.time(), "wakeAt": wake, "greeted": False, "auto": auto,
                         "chatCount": 0, "groggyUsed": False})
    ctx.db.event("sleep", auto=auto, wake=wake)
    return wake


def set_wake(ctx, wake: float) -> bool:
    """Переставить подъём персоны, пока она спит (будильник владельца: встать к его времени). Не спит — False."""
    s = sleep_state(ctx.db)
    if not s.get("asleep"):
        return False
    ctx.db.set("sleep", {**s, "wakeAt": float(wake)})
    ctx.db.event("sleep_wake", wake=float(wake))
    return True


def in_hours(h: int, a: int, b: int) -> bool:
    """Час h в окне [a, b): через полночь (22–5) или в пределах суток (0–3)."""
    return (a <= h < b) if a <= b else (h >= a or h < b)


def night_now(ctx) -> bool:
    a, b = ctx.cfg.get("behavior.sleep.allowedHours") or [22, 5]   # по времени ПЕРСОНЫ
    h = hour_in(her_tz(ctx))
    return in_hours(h, a, b)


def quiet_now(ctx) -> bool:
    a, b = ctx.cfg.get("behavior.quietHours") or [3, 7]            # по времени ПЕРСОНЫ, страховка для фоновых задач
    return in_hours(hour_in(her_tz(ctx)), a, b)


# --- занятость ----------------------------------------------------------------------
def busy_state(db) -> dict:
    return db.get("busy", {}) or {}


def busy(db) -> bool:
    b = busy_state(db)
    return bool(b.get("until") and time.time() < b["until"])


def free_now(db) -> bool:
    """Владелец освободил персону из пульта: занятость снята до конца текущего блока плана. True — была занята."""
    b = busy_state(db)
    if not busy(db):
        return False
    db.set("busy", {**b, "until": time.time(), "freeUntil": b["until"], "pending": False})
    return True


def freed(db) -> bool:
    """Освобождена вручную — план не ставит занятость обратно до конца того блока."""
    return time.time() < (busy_state(db).get("freeUntil") or 0)


# --- возраст ------------------------------------------------------------------------------
ADULT = 18


def minor(ctx) -> bool:
    """Персонажу меньше 18 (`age` в persona.json): отношения — только дружба, без яндере. Возраст не задан — не ограничиваем."""
    try:
        age = ctx.cfg.get("persona.age")
        return age is not None and float(age) < ADULT
    except (TypeError, ValueError):
        return False


# --- яндере / режим ----------------------------------------------------------------------
def yandere_on(ctx) -> bool:
    if minor(ctx):
        return False
    m = ctx.db.get("mode", {}) or {}
    return bool(m.get("yandere") and m.get("day") == day(his_tz(ctx)))


def set_yandere(ctx, on: bool, by: str) -> None:
    if on and minor(ctx):                        # младше 18 — режим не включается ни паролем, ни самой персоной
        ctx.db.event("yandere_refused", by=by, why="minor")
        return
    ctx.db.set("mode", {"yandere": on, "day": day(his_tz(ctx)), "since": time.time(), "by": by})
    ctx.db.event("yandere", on=on, by=by)


# --- переписка с владельцем ---------------------------------------------------------------------
def owner_view(ctx, limit: int = 12) -> list:
    """Последние реальные сообщения в чате с владельцем (обеих сторон)."""
    return ctx.db.recent_messages(ctx.cfg.owner_id, limit)


def her_since_his(rows) -> int:
    """Сколько сообщений персоны подряд после последнего сообщения владельца (пачка из пузырей одного хода = одно)."""
    n, prev_ts = 0, None
    for r in reversed(rows):
        if r["direction"] == "in":
            break
        if prev_ts is None or prev_ts - r["ts"] > 20:   # пузыри одного ответа идут с интервалом в секунды
            n += 1
        prev_ts = r["ts"]
    return n


def her_unanswered(rows) -> int:
    """Сколько пачек персоны остались без ответа владельца. Первая пачка после его сообщения — это ответ ему, не
    считается (ответила, потом дописала «всё, я спать» — без ответа одна, а не две)."""
    n = her_since_his(rows)
    return max(0, n - 1) if any(r["direction"] == "in" for r in rows) else n


def chance(ctx, label: str, p: float, extra: str = "") -> bool:
    """Бросок кубика с записью в журнал и в «мозг» (core/debug/thoughts)."""
    roll = random.random()
    ok = roll < p
    ctx.db.event("roll", label=label, chance=round(p, 4), roll=round(roll, 4), ok=ok, extra=extra)
    from core.debug import thoughts
    thoughts.roll_line(ctx, label, p, roll, extra)
    return ok


def stage(ctx) -> int:
    """Стадия отношений 1–5 — факт из memory/relationship.md (её ведёт плагин «Отношения»). Плагин выключен или
    персоне нет 18 — 1. Читать отсюда, а не импортом из чужого модуля: связи между наборами — только через данные."""
    from app.plugins import active
    if not active(ctx, "relationship") or minor(ctx):
        return 1
    d = ctx.persona.doc("memory/relationship.md")
    try:
        return min(max(int(d.meta.get("stage") or 1), 1), 5) if d else 1
    except ValueError:
        return 1
