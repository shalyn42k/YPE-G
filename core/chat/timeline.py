"""Факты времени чата — одно место (docs/architecture.md §7). Всё про «кто, когда, сколько прошло» — только из таблицы
`messages`; метки пауз в истории — по колонке `history.ts`, и в метке нет ни слова о том, кто писал.

- `facts(ctx)` — словарь фактов; `line(f)` — они же одной строкой; из них `perception` («подумать») и пометка
  `time_facts` («сказать», только v2).
- `TIME_MARK` — единственный шаблон метки паузы; фильтр `no_time_mark` вырезает из ответа всё, что на него похоже.
- Порог паузы — `chat.timeline.gapMin`."""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

from app import timeutil
from app.skills import hook

TIME_MARK = "⟪pause {dur} · {hm}⟫"
# регулярное выражение — из того же шаблона: куски между {…} как есть, на месте {…} — любой текст без ⟫ и переноса
MARK_RX = re.compile("[^⟫\n]*?".join(re.escape(p) for p in re.split(r"\{\w+\}", TIME_MARK)))
LOOKBACK = 400                      # сколько последних сообщений чата читать


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _at(tz: str, ts: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts, ZoneInfo(tz))


def hm(tz: str, ts: float) -> str:
    return _at(tz, ts).strftime("%H:%M")


def _clock_text(tz: str, ts: float) -> str:
    return f"{hm(tz, ts)} {WEEKDAYS[_at(tz, ts).weekday()]}"


def gap_min(ctx) -> float:
    return float(ctx.cfg.get("chat.timeline.gapMin"))


def fmt_dur(minutes: float) -> str:
    m = int(minutes)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h" + (f" {m} min" if m else "")
    d, h = divmod(h, 24)
    return f"{d} d" + (f" {h} h" if h else "")


def _live(ctx, r) -> bool:
    """Живое сообщение людей в этом чате. Не считаются: его команды (/…), сводки системы и квитанции (нет человека за
    отправителем), события движка («[…]» без вложения). Её сообщения — все (в том числе по её инициативе)."""
    if r["direction"] == "out":
        return True
    text = (r["text"] or "").lstrip()
    if not r["sender_id"] or text.startswith("/"):
        return False
    if ctx.is_group and ctx.user_id is not None and r["sender_id"] != ctx.user_id:
        return False                # в группе — только этот человек и она
    return not (text.startswith("[") and not r["media"])


def _rows(ctx) -> list:
    rows = ctx.db.conn.execute("SELECT direction, sender_id, text, media, tg_id, ts FROM messages WHERE chat_id=? "
                               "ORDER BY ts DESC, id DESC LIMIT ?", (ctx.chat_id, LOOKBACK)).fetchall()[::-1]
    return [r for r in rows if _live(ctx, r)]


def _who(r) -> str:
    return "you" if r["direction"] == "out" else "them"


def facts(ctx) -> dict:
    tzh, tzm = ctx.cfg.get("owner.tz"), ctx.cfg.get("persona.tz")
    now = timeutil.clock()
    rows = _rows(ctx)
    new = {m.msg_id for m in ctx.batch if m.msg_id}
    ref = min((m.ts for m in ctx.batch), default=now)           # с чем сравниваем: первое новое сообщение или сейчас
    old = [r for r in rows if not (r["direction"] == "in" and r["tg_id"] in new)]
    since = int(max(0.0, ref - old[-1]["ts"]) // 60) if old else None
    today = next((_who(r) for r in rows if _at(tzh, r["ts"]).date() == _at(tzh, ref).date()), None)
    gap, after = gap_min(ctx) * 60, None
    for a, b in zip(rows, rows[1:]):
        if b["ts"] - a["ts"] >= gap:
            after = {"who": _who(b), "pause_min": round((b["ts"] - a["ts"]) / 60)}
    return {"now_theirs": _clock_text(tzh, now), "now_mine": _clock_text(tzm, now),
            "since_last_min": since, "first_today": today, "first_after_gap": after}


def _subject(who: str) -> str:
    return "they" if who == "them" else "you"


def line(f: dict) -> str:
    parts = [f"since last message: {fmt_dur(f['since_last_min'])}" if f["since_last_min"] is not None
             else "no earlier messages here"]
    if f["first_today"]:
        parts.append(f"today {_subject(f['first_today'])} wrote first")
    if f["first_after_gap"]:
        parts.append(f"after the gap {_subject(f['first_after_gap']['who'])} wrote first")
    return "; ".join(parts)


def pause_marks(ctx) -> list[tuple[float, str]]:
    """Метки пауз: (ts записи в истории, текст) — перед первой записью, что идёт после паузы. По `history.ts`."""
    tzh, gap = ctx.cfg.get("owner.tz"), gap_min(ctx) * 60
    out, prev = [], None
    for m in ctx.db.history(ctx.chat_id, with_ts=True):
        ts = m["ts"]
        if prev is not None and ts - prev >= gap and not (out and out[-1][0] == ts):
            out.append((ts, TIME_MARK.format(dur=fmt_dur((ts - prev) // 60), hm=hm(tzh, ts))))
        prev = ts
    return out


@hook("notes", order=6)
def time_facts(ctx, topic):
    """«Сказать» (только ход v2): те же факты, что видит «подумать». Побочно кладёт в отчёт метки пауз — по ним
    app/turn2.py расставляет их в истории обоих шагов. В v1 пометки нет: там время говорит `status`."""
    if not ctx.report.get("v2"):
        return None
    ctx.report["pause_marks"] = pause_marks(ctx)
    f = facts(ctx)
    return f"[Time: for them {f['now_theirs']}, for you {f['now_mine']}; {line(f)}.]"


@hook("outgoing", order=9)
def no_time_mark(ctx, text: str) -> str:
    """Метка паузы из истории попала в ответ (модель переняла вид): вырезается. Не фильтр безопасности — не утечка."""
    if not text:
        return text
    out = MARK_RX.sub("", text)
    if out == text:
        return text
    ctx.db.event("suppressed", what="time_mark", chat=ctx.chat_id, text=text[:160])
    return re.sub(r"[ \t]{2,}", " ", out).strip()
