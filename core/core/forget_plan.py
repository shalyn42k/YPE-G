"""План «забыть»: что именно будет стёрто в базе. Один и тот же план — для подтверждения (`/forget`: «сейчас: …») и для
стирания (`/forget yes`): число по каждому виду считается тем же условием, которым потом удаляется строка. Условия живут
только здесь, `forget.py` их не повторяет.

forget_plan(db, (since, until), chats=None, tz=…) → Plan:
- messages, history, pic_sent — окно [since, until), при chats — только эти чаты;
- events — все виды, кроме входа мысли и «мозга», в окне (при chats — только по полю chat);
- think_input, brain — с `ts` от начала окна и позже, во всех чатах: снимок входа мысли и копия поста «мозга» после окна
  несут строки из окна. `thought` в этот список не входит (Р69): он стирается как прежде — только в окне и в выбранном
  чате; после окна мысли хода чистит срок `debug.thoughtDays`;
- sessions — сессии, начатые в окне (стирание начинает новую); summaries — сводки сжатия, пересказывающие окно.
Файлы памяти и ключи state сюда не входят: их расчёт — в forget.py (нужны каталоги персоны)."""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

FROM_START = ("think_input", "brain")        # события, которые стираются с начала окна и позже, во всех чатах
PERIOD = re.compile(r"(\d{4}-\d{2}-\d{2})(?:\s*(?:\.\.|/|—|–)\s*(\d{4}-\d{2}-\d{2}))?")
PERIOD_TS = re.compile(r"(\d{9,11}(?:\.\d+)?)\s*(?:\.\.|/|—|–)\s*(\d{9,11}(?:\.\d+)?)")   # «начало..конец» в unix-секундах


def _day_span(tz: str, day: str) -> tuple[float, float]:
    d = dt.date.fromisoformat(day)
    z = ZoneInfo(tz)
    a = dt.datetime(d.year, d.month, d.day, tzinfo=z)
    return a.timestamp(), (a + dt.timedelta(days=1)).timestamp()


def _period_span(tz: str, period) -> tuple[float, float] | None:
    if not isinstance(period, str):
        return None
    t = PERIOD_TS.fullmatch(period.strip())
    if t:
        return float(t[1]), float(t[2])
    m = PERIOD.fullmatch(period.strip())
    if not m:
        return None
    try:
        return _day_span(tz, m[1])[0], _day_span(tz, m[2] or m[1])[1]
    except ValueError:
        return None


def _derived_span(db, r) -> tuple[float, float] | None:
    """Период сводки без записи: от предыдущей сводки того же чата (при сжатии сессия начинается заново) или от первого
    сообщения чата — до времени самой сводки. Нет чата или нечего взять за начало — None (неоднозначно)."""
    if r["chat_id"] is None:
        return None
    prev = db.conn.execute("SELECT MAX(ts) FROM summaries WHERE chat_id=? AND kind!='day' AND ts<?", (r["chat_id"], r["ts"])).fetchone()[0]
    if prev is None:
        prev = db.conn.execute("SELECT MIN(ts) FROM messages WHERE chat_id=? AND ts<=?", (r["chat_id"], r["ts"])).fetchone()[0]
    return (prev, r["ts"]) if prev is not None else None


def _span_text(tz: str, span) -> str:
    from core.life import state as S
    if not span:
        return "an unknown period"
    return f"{S.day(tz, span[0])} {S.hm(tz, span[0])} – {S.day(tz, span[1])} {S.hm(tz, span[1])}"


def _summaries(db, tz: str, since: float, until: float, chats) -> tuple[list[tuple[int, object]], list[str], list[int]]:
    """Сводки сжатия, сделанные после начала окна, могут пересказывать окно. Период покрытия: записанный в `period`, иначе
    выведенный (_derived_span) — тогда сводка пересказывает окно, если в её чате за этот период были сообщения окна.
    Вернуть (что стереть — (id, период), review, id без периода: не удаляем молча)."""
    from core.life import state as S
    sel, args = "", [since]
    if chats:
        sel = f" AND (chat_id IN ({','.join('?' * len(chats))}) OR chat_id IS NULL)"
        args += list(chats)
    review, left, drop = [], [], []     # решаем по всем (период зависит от соседних сводок), стирает потом erase()
    for r in db.conn.execute(f"SELECT id, chat_id, kind, period, ts FROM summaries WHERE kind!='day' AND ts>=?{sel} ORDER BY ts", args).fetchall():
        span = _period_span(tz, r["period"])
        if span:
            hit = span[0] < until and span[1] > since
        elif (span := _derived_span(db, r)) is not None:
            lo, hi = max(span[0], since), min(span[1], until)
            hit = lo < hi and any(db.conn.execute(f"SELECT 1 FROM {t} WHERE chat_id=? AND ts>=? AND ts<? LIMIT 1", (r["chat_id"], lo, hi)).fetchone()
                                  for t in ("messages", "history"))
        else:
            left.append(r["id"])
            review.append(f"summary #{r['id']} ({r['kind']}, chat {r['chat_id']}, made {S.day(tz, r['ts'])} {S.hm(tz, r['ts'])}): "
                          "its period is unknown — it may retell the window and was not erased")
            continue
        if hit:
            drop.append((r["id"], span))
    return drop, review, left


class Plan:
    """Что сотрёт стирание. counts — по видам; erase(db) удаляет ровно это и возвращает число удалённых строк по видам."""

    def __init__(self, db, window, chats, tz):
        self.since, self.until = window
        self.chats = list(chats) if chats else []
        sel, ev_chat = "", ""
        self._args: list = [self.since, self.until]
        if self.chats:
            ph = ",".join("?" * len(self.chats))
            sel, ev_chat = f" AND chat_id IN ({ph})", f" AND json_extract(data,'$.chat') IN ({ph})"
            self._args += self.chats
        # (вид, таблица, условие, аргументы): счёт и удаление берут одно и то же условие
        a = self._args
        self._rules: list[tuple[str, str, str, list]] = [
            ("messages", "messages", f"ts>=? AND ts<?{sel}", a), ("history", "history", f"ts>=? AND ts<?{sel}", a),
            ("pic_sent", "pic_sent", f"ts>=? AND ts<?{sel}", a),
            ("events", "events", f"kind NOT IN ({','.join('?' * len(FROM_START))}) AND ts>=? AND ts<?{ev_chat}", [*FROM_START, *a])]
        for kind in FROM_START:
            self._rules.append((kind, "events", "kind=? AND ts>=?", [kind, self.since]))
        self.counts: dict[str, int] = {k: db.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {w}", ar).fetchone()[0]
                                       for k, t, w, ar in self._rules}
        self.summaries, self.review, self.summaries_left = _summaries(db, tz, self.since, self.until, self.chats)
        self.reset = [r[0] for r in db.conn.execute(f"SELECT chat_id FROM sessions WHERE started>=? AND started<?{sel}", a)]
        self.counts["summaries"], self.counts["sessions"] = len(self.summaries), len(self.reset)
        self.summaries_erased = [f"summary #{i} for the period {_span_text(tz, span)}" for i, span in self.summaries]

    def erase(self, db) -> dict[str, int]:
        """Удалить по плану (внутри транзакции вызывающего). Сводки — раньше сообщений не нужно: решение уже принято в плане."""
        got = {k: db.conn.execute(f"DELETE FROM {t} WHERE {w}", ar).rowcount for k, t, w, ar in self._rules}
        for i, _span in self.summaries:
            db.conn.execute("DELETE FROM summaries WHERE id=?", (i,))
        for chat in self.reset:                 # сессия, начатая в окне, — её хвост стёрт: новая сессия вместо пустой
            db.new_session(chat)
        got["summaries"], got["sessions"] = len(self.summaries), len(self.reset)
        return got


def forget_plan(db, window: tuple[float, float], chats=None, tz: str = "UTC") -> Plan:
    return Plan(db, window, chats, tz)


def show(counts: dict) -> str:
    """Числа плана одной строкой — для подтверждения: «messages 3, model history 3, …»."""
    names = (("messages", "messages"), ("history", "model history"), ("events", "events"), ("pic_sent", "pic_sent"),
             ("summaries", "summaries"), ("sessions", "sessions"), ("think_input", "think_input"), ("brain", "brain"))
    return ", ".join(f"{label} {counts.get(k, 0)}" for k, label in names)


def drift(promised: dict, got: dict) -> tuple[str, str]:
    """(добавилось, не дошло): по видам, где при «да» стёрто больше или меньше, чем в подтверждении."""
    more = [f"{k} +{n - promised[k]}" for k, n in sorted(got.items()) if k in promised and n > promised[k]]
    less = [f"{k} {n} promised, {got.get(k, 0)} erased" for k, n in sorted(promised.items()) if got.get(k, 0) < n]
    return ", ".join(more), ", ".join(less)
