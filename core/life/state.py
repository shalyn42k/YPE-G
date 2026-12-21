"""Общее состояние персонажа (SQLite, таблица state) и мелкие помощники для навыков.

Все «личные» строки и числа — из конфига (behavior.*), здесь только значения по умолчанию.
"""
from __future__ import annotations

import datetime as dt
import logging
import random
import re
import time
from zoneinfo import ZoneInfo

from core.life.memlock import lock as memory_lock  # noqa: F401  # реэкспорт для плагинов (они видят только app.sdk): замок «память пишется»

DEFAULT_IMPORTANT = (
    r"срочн|проснись|просыпайся|вставай|разбуж|важн|сервер|упал|лежит|не работает|сломал|ошибк|баг|работ[аеуы]|на работе|"
    r"учёб|учеб|пар[аыу]\b|дедлайн|экзамен|сесси|деньг|оплат|банк|перевод|калори|ккал|съел|поел|вес\b|здоров|болит|плохо|врач|"
    r"больниц|напомни|запиши|запомни|поставь|сделай|скинь|пришли|ответь|отвечай|игнор|заметк|пароль|найди|найти|посмотри|"
    r"проверь|глянь|открой|добавь|удали|исправь|почини|данные|файл|ссылк|сколько стоит|расписани|обсидиан|obsidian"
)

# What never goes into a diary, the long-term memory or a day summary (shared by the journal and the night memory prompts).
NO_RECORD = """Never write down (the line is simply not written — only a neutral "it happened" is allowed, see the first item):
- sexual or intimate details: at most one neutral line that it happened and that it is private, never who started it or what exactly;
- work and technical details: code, repositories, pull requests, servers, providers, keys, bugs of bots;
- other people's contact data (phone numbers, addresses), screenshots of their chats, their schedules;
- claims about the owner made by a third party;
- memes and stickers with no event behind them."""


def bot_ids(ctx) -> set[int]:
    """people.bots — ids of bot accounts the channel cannot tell from people (userbots): their lines are context, never an offender."""
    out = set()
    for x in ctx.cfg.get("people.bots") or []:
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def is_channel(db, chat_id: int) -> bool:
    """The engine marks a broadcast channel chat_kind:<id> = channel when a post arrives from it."""
    return db.get(f"chat_kind:{chat_id}") == "channel"


def known_groups(ctx) -> list[int]:
    """Groups she can write to or collect from: configured (people.groups) and seen in the log. A broadcast channel
    (the engine marks it chat_kind:<id> = channel when a post arrives) is not a group of hers."""
    ids = [int(g) for g in ctx.cfg.get("people.groups", {})] + [r[0] for r in ctx.db.conn.execute(
        "SELECT DISTINCT chat_id FROM messages WHERE chat_id<0").fetchall()]
    return [g for g in dict.fromkeys(ids) if not is_channel(ctx.db, g)]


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


_log = logging.getLogger("state")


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


# --- одно решение «писать ли первой» ------------------------------------------------------------------
# Что не проверяется для повода: quiet — тихие часы; busy — занятость S.busy; engine — идёт ход / пауза в чате;
# pause — пауза чата; ladder — лестница «без ответа»; gap, day — общий лог; mood — множитель настроения дня на лимит;
# hurt — чат человека, на которого есть обида (проверяют плагины хуком initiate_block). wake_up и обещание с часом пишут и в
# тихие часы; busy — ответ на накопившееся его сообщение (не инициатива, но тоже учитывается в логе); trainer сам
# ставит паузу, ведёт свои часы и паузы и в общий лог не пишется (не съедает лимит других).
ALL = {"quiet", "busy", "engine", "ladder", "gap", "day", "mood", "hurt"}
INITIATE_SKIP = {
    "wake_up": {"quiet", "gap", "day", "ladder", "mood"},          # будильник и обещание с часом не теряются
    "promise_timed": {"quiet", "gap", "day", "ladder", "mood"},
    "busy": {"quiet", "busy", "ladder", "gap", "day", "mood"},
    "trainer": {"quiet", "pause", "engine", "ladder", "gap", "day", "mood", "hurt"},   # свои часы и паузы; в общий лог не пишет
    "complain": {"hurt"},                                          # жалоба и разборка с обидчиком — единственное, что идёт к нему
    "attitude": {"hurt"},
}
INITIATE_GAP_MIN = 20
INITIATE_PER_DAY = 8


def can_initiate(ctx, chat: int, reason: str = "") -> tuple[bool, str]:
    """Единое «можно ли писать первой» для всех, кто пишет сам (проактив, пинки, обещания, жалобы, группы…).
    Свои частные условия инициатор проверяет сам; здесь — общее: сон, пауза, занятость, тихие часы, лестница «без ответа»
    в чате владельца (обида её не снимает), пауза между любыми инициативами в этом чате и дневной лимит на чат.
    Отказ — событие decision initiate=skip с причиной. Запись в лог — record_initiate после отправки."""
    skip = INITIATE_SKIP.get(reason, set())
    why = _initiate_block(ctx, chat, skip, reason)
    if why:
        _note_skip(ctx, chat, reason, why)
    return (not why, why)


ASKED = re.compile(r"напомни|напоминай|разбуди|remind me|wake me", re.I)    # владелец просит сам
ASKED_TTL = 3 * 86400
SYSTEM_TTL = 3600


def core_initiate_ok(ctx, chat: int, kind: str) -> tuple[bool, str]:
    """Вход только для ЯДРА (не для плагинов по строке причины: can_initiate("asked") из плагина — обычная причина).
    asked — владелец сам попросил: ядро при его сообщении пишет state owner_asked:<чат> (хук owner_asked в presence);
    system — срочный факт, который ядро пометило state system_urgent:<чат>. Без свежей метки — отказ. С меткой не режут
    gap, лимит, занятость, лестница, тихие часы, настроение и обида; сон и пауза чата — режут."""
    key, ttl = {"asked": ("owner_asked", ASKED_TTL), "system": ("system_urgent", SYSTEM_TTL)}.get(kind, (None, 0))
    if not key:
        return False, f"unknown kind {kind!r}"
    ts = ctx.db.get(f"{key}:{chat}")
    if not isinstance(ts, (int, float)) or time.time() - ts > ttl:
        return False, "no fresh mark from the core"
    why = "asleep" if asleep(ctx.db) else "chat paused" if ctx.db.get(f"pause:{chat}") else ""
    if why:
        _note_skip(ctx, chat, kind, why)
    return (not why, why)


def _initiate_block(ctx, chat: int, skip: set, reason: str = "") -> str:
    db = ctx.db
    if asleep(db):
        return "asleep"
    if "pause" not in skip and db.get(f"pause:{chat}"):
        return "chat paused"
    if "busy" not in skip and busy(db):
        return "busy"
    if "engine" not in skip and ctx.engine.busy(chat):
        return "a turn is going on in the chat"
    if "quiet" not in skip and quiet_now(ctx):
        return "quiet hours"
    if "ladder" not in skip and chat == ctx.cfg.owner_id:
        from core.chat import flood
        cap = int(ctx.cfg.get("behavior.maxUnanswered", flood.DEFAULT) or 0)
        n = her_unanswered(owner_view(ctx, 60))
        if cap and n >= cap:
            return f"{n} messages in a row without an answer"
    log = [float(t) for t in ((db.get("initiate:log", {}) or {}).get(str(chat)) or [])]
    now = time.time()
    gap = float(ctx.cfg.get("behavior.initiateGapMin", INITIATE_GAP_MIN))
    if "gap" not in skip and log and now - max(log) < gap * 60:
        return f"wrote first {round((now - max(log)) / 60)} min ago (gap {gap:.0f} min)"
    per_day = int(ctx.cfg.get("behavior.initiatePerDay", INITIATE_PER_DAY))
    today = day(her_tz(ctx))
    k = 1.0
    if "mood" not in skip:                       # настроение дня (proactive.k): «тихий день» — 0, болтливый — больше
        m = db.get("proactive", {}) or {}
        if m.get("day") == day(his_tz(ctx)) and isinstance(m.get("k"), (int, float)):
            k = float(m["k"])
    limit = int(per_day * k + 1e-9)
    if "day" not in skip and per_day and (limit < 1 or sum(1 for t in log if day(her_tz(ctx), t) == today) >= limit):
        return "a quiet day by mood — only exceptions" if limit < 1 else f"daily limit of {limit} reached"
    if "hurt" not in skip:                       # плагины (отношения) могут закрыть чат обидчика
        for h in ctx.engine.reg.hooks_for("initiate_block"):
            try:
                why = h.func(ctx, chat, reason)
            except Exception as e:
                _log.warning("initiate_block of %s failed (%s) — skipped, the chat is not closed", h.module, e)
                continue
            if why:
                return str(why)
    return ""


def _note_skip(ctx, chat: int, reason: str, why: str) -> None:
    """In the brain: initiate=skip — once per cause per 10 minutes (a task that ticks every minute would flood it)."""
    seen = ctx.db.get("initiate:noted", {}) or {}
    key = f"{chat}:{reason}"
    if seen.get(key, {}).get("why") == why and time.time() - seen[key].get("ts", 0) < 600:
        return
    seen[key] = {"why": why, "ts": time.time()}
    ctx.db.set("initiate:noted", seen)
    from core.debug import thoughts
    thoughts.decision(ctx, "initiate", "skip", f"{reason or 'initiative'}: {why}")


def record_initiate(ctx, chat: int, reason: str = "") -> None:
    """Initiative really left (after the send): into the shared log that can_initiate reads."""
    now = time.time()
    all_ = ctx.db.get("initiate:log", {}) or {}
    mine = [float(t) for t in (all_.get(str(chat)) or []) if now - float(t) < 2 * 86400]
    all_[str(chat)] = (mine + [now])[-50:]
    ctx.db.set("initiate:log", all_)
    ctx.db.event("initiate", chat=chat, reason=reason)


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
