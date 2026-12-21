"""Факты времени чата — одно место (docs/architecture.md §7). Всё про «кто, когда, сколько прошло» — только из таблицы
`messages`; метки пауз в истории — по колонке `history.ts`, и в метке нет ни слова о том, кто писал.

- `facts(ctx)` — словарь фактов; `line(f)` — они же одной строкой; из них `perception` («подумать») и пометка
  `time_facts` («сказать», только v2).
- `TIME_MARK` — единственный шаблон метки паузы; фильтр `no_time_mark` вырезает из ответа всё, что на него похоже.
- Порог паузы — `chat.timeline.gapMin`."""
from __future__ import annotations

import re

from app import timeutil
from app.channels.base import MEDIA_KINDS
from app.skills import hook

TIME_MARK = "⟪pause {dur} · {hm}⟫"
# регулярное выражение — из того же шаблона: куски между {…} как есть, на месте {…} — любой текст без ⟫ и переноса
MARK_RX = re.compile("[^⟫\n]*?".join(re.escape(p) for p in re.split(r"\{\w+\}", TIME_MARK)))
LOOKBACK = 400                      # сколько последних сообщений чата читать


def _clock_text(tz: str, ts: float) -> str:
    return f"{timeutil.hm(tz, ts)} {timeutil.weekday(tz, ts)}"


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


MEDIA_PLACEHOLDER = re.compile(r"\[(" + "|".join(MEDIA_KINDS) + r")\]")        # виды вложений — один список в app/channels/base.py


def _live(ctx, r, whole: bool = False) -> bool:
    """Живое сообщение людей в этом чате. Не считаются: её пересказ чужого (relay=1: сводка, вход в чат), его команды
    (/…), события движка («[…]» без вложения; «[photo]» и прочее по виду вложения — его сообщение, так история
    при вступлении пишет фото). Её сообщения — все (в том числе по её инициативе). В группе «кто начал» — только этот
    человек и она; whole=True (паузы для меток) — весь чат, чтобы история не менялась со сменой автора."""
    if r["relay"]:
        return False                # её пересказ чужого: ничьё начало, не «последнее сообщение», пауза через него цела
    if r["direction"] == "out":
        return True
    text = (r["text"] or "").strip()
    if text.startswith("/"):
        return False
    if not whole and ctx.is_group and ctx.user_id is not None and r["sender_id"] != ctx.user_id:
        return False
    return not (text.startswith("[") and not r["media"] and not MEDIA_PLACEHOLDER.fullmatch(text))


def _rows(ctx, whole: bool = False) -> list:
    rows = ctx.db.conn.execute("SELECT direction, sender_id, text, media, tg_id, ts, relay FROM messages WHERE chat_id=? "
                               "ORDER BY ts DESC, id DESC LIMIT ?", (ctx.chat_id, LOOKBACK)).fetchall()[::-1]
    return [r for r in rows if _live(ctx, r, whole)]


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
    today = next((_who(r) for r in rows if timeutil.at(tzh, r["ts"]).date() == timeutil.at(tzh, ref).date()), None)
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
    """Метки пауз — (время сообщения после паузы, текст), по тем же живым сообщениям `messages`, что и `facts()`: метка
    никогда не спорит со строкой фактов. Только паузы внутри текущей сессии (после /new старое не метится). Где
    стоит метка в истории — решает app/turn2.py: перед первой записью, чьё `history.ts` не раньше этого времени."""
    tzh, gap = ctx.cfg.get("owner.tz"), gap_min(ctx) * 60
    start = ctx.db.session_started(ctx.chat_id)
    rows = _rows(ctx, whole=True)
    return [(b["ts"], TIME_MARK.format(dur=fmt_dur((b["ts"] - a["ts"]) // 60), hm=timeutil.hm(tzh, b["ts"])))
            for a, b in zip(rows, rows[1:]) if b["ts"] - a["ts"] >= gap and b["ts"] >= start]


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
