"""Факты времени чата — одно место (docs/architecture.md §7). Всё про «кто, когда, сколько прошло» — только из таблицы
`messages`; метки пауз в истории — по колонке `history.ts`, и в метке нет ни слова о том, кто писал.

- `facts(ctx)` — словарь фактов; `lines(f)` — они же пронумерованными строками F0/F1/F2; `line(f)` — склейка этих
  строк; из них `perception` («подумать») и пометка `time_facts` («сказать», только v2; F1/F2 к ней добавляет
  `app/turn2.py` по полю мысли `facts`).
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
RESUME_WINDOW = 16 * 3600           # F2 — возобновление за последние 16 часов (а не за календарные сутки: через полночь не пропадает)


def _clock_text(tz: str, ts: float) -> str:
    return f"{timeutil.hm(tz, ts)} {timeutil.weekday(tz, ts)}"


def gap_min(ctx) -> float:
    return float(ctx.cfg.get("chat.timeline.gapMin"))


def minutes(seconds: float) -> int:
    """Секунды → целые минуты. Единственное округление времени: им считаются метки, F0 и F2."""
    return int(max(0.0, seconds) // 60)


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
    """Факты о времени. «Было до этого сообщения» (F1, F2) считается по `old` — строкам до текущей пачки: пачка уже
    записана в `messages`, и без этого «первый после паузы» оказался бы ею самой. О самой пачке говорит только
    `resumed_now_min` (она пришла после паузы) и F0."""
    tzh, tzm = ctx.cfg.get("owner.tz"), ctx.cfg.get("persona.tz")
    now = timeutil.clock()
    rows = _rows(ctx)
    new = {m.msg_id for m in ctx.batch if m.msg_id}
    ref = min((m.ts for m in ctx.batch), default=now)           # с чем сравниваем: первое новое сообщение или сейчас
    old = [r for r in rows if not (r["direction"] == "in" and r["tg_id"] in new)]
    since = minutes(ref - old[-1]["ts"]) if old else None
    first = next((r for r in old if timeutil.at(tzh, r["ts"]).date() == timeutil.at(tzh, ref).date()), None)
    gap, after, resumed = gap_min(ctx) * 60, None, None
    for a, b in zip(old, old[1:]):
        if b["ts"] - a["ts"] >= gap and ref - b["ts"] <= RESUME_WINDOW:
            after, resumed = {"who": _who(b), "pause_min": minutes(b["ts"] - a["ts"])}, b["ts"]
    now_pause = minutes(ref - old[-1]["ts"]) if ctx.batch and old and ref - old[-1]["ts"] >= gap else None
    return {"now_theirs": _clock_text(tzh, now), "now_mine": _clock_text(tzm, now), "tz": tzh,
            "since_last_min": since, "first_today": _who(first) if first else None,
            "first_today_ts": first["ts"] if first else None, "first_after_gap": after, "resumed_ts": resumed,
            "resumed_now_min": now_pause, "group": ctx.is_group}


def lines(f: dict) -> list[tuple[str, str]]:
    """Факты одной строкой каждый — (номер, текст); номер входит и в текст. F0 — от последнего сообщения любого из двоих;
    F1 — первое сообщение сегодня до этого; F2 — последнее возобновление после паузы (или «этим сообщением»). В группе
    только F0: «кто первый» там считается по человеку, а метки пауз — по всему чату."""
    out = [("F0", "F0: since the last message in this chat: " + fmt_dur(f["since_last_min"]) if f["since_last_min"] is not None
            else "F0: no earlier messages in this chat")]
    if f.get("group"):
        return out
    if f["first_today"]:
        who = "yours" if f["first_today"] == "you" else "theirs"
        out.append(("F1", f"F1: today's first message (before this one) — {who}, {timeutil.hm(f['tz'], f['first_today_ts'])}"))
    if f["resumed_now_min"] is not None:
        out.append(("F2", f"F2: after a pause of {fmt_dur(f['resumed_now_min'])} the chat was resumed by them with this message"))
    elif f["first_after_gap"]:
        a = f["first_after_gap"]
        out.append(("F2", f"F2: after the last pause of {fmt_dur(a['pause_min'])} the chat was resumed by {a['who']} "
                          f"at {timeutil.hm(f['tz'], f['resumed_ts'])}"))
    return out


def line(f: dict) -> str:
    return "; ".join(text for _, text in lines(f))


def pause_marks(ctx) -> list[tuple[float, str]]:
    """Метки пауз — (время сообщения после паузы, текст), по тем же живым сообщениям `messages`, что и `facts()`: в личке
    метка не спорит с фактами (длительность и час те же, что у F2); в группе метки по всему чату, факты — по человеку.
    Только паузы внутри текущей сессии (после /new старое не метится). Где
    стоит метка в истории — решает app/turn2.py: перед первой записью, чьё `history.ts` не раньше этого времени."""
    tzh, gap = ctx.cfg.get("owner.tz"), gap_min(ctx) * 60
    start = ctx.db.session_started(ctx.chat_id)
    rows = _rows(ctx, whole=True)
    return [(b["ts"], TIME_MARK.format(dur=fmt_dur(minutes(b["ts"] - a["ts"])), hm=timeutil.hm(tzh, b["ts"])))
            for a, b in zip(rows, rows[1:]) if b["ts"] - a["ts"] >= gap and b["ts"] >= start]


@hook("notes", order=6)
def time_facts(ctx, topic):
    """«Сказать» (только ход v2): часы и F0 — всегда. Побочно кладёт в отчёт метки пауз (по ним app/turn2.py расставляет
    их в истории обоих шагов) и все строки F0–F2 (`time_lines`): F1/F2 добавляет к пометке app/turn2.py, если мысль их
    выбрала. В v1 пометки нет: там время говорит `status`."""
    if not ctx.report.get("v2"):
        return None
    ctx.report["pause_marks"] = pause_marks(ctx)
    f = facts(ctx)
    ctx.report["time_lines"] = lines(f)
    return f"[Time: for them {f['now_theirs']}, for you {f['now_mine']}; {ctx.report['time_lines'][0][1]}.]"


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
