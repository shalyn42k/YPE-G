"""Time facts of a chat — one place (docs/architecture.md §7). Everything about "who, when, how long ago" comes only
from the `messages` table; the pause marks in the history are placed by the `history.ts` column, and a mark says
nothing about who wrote.

- `facts(ctx)` — a dict of facts; `lines(f)` — the same as numbered lines F0-F3; `line(f)` — those lines joined;
  used by `perception` (think) and by the `time_facts` note (say, v2 only; F1/F2/F3 are added to it by `app/turn2.py`
  according to the thought's `facts` field).
- `TIME_MARK` — the one template of a pause mark; the `no_time_mark` filter cuts from the reply whatever looks like it.
- The pause threshold is `chat.timeline.gapMin`; the night break of F3 — `chat.timeline.nightGapH` and `nightEndH`."""
from __future__ import annotations

import re

from app import timeutil
from app.channels.base import MEDIA_KINDS
from app.skills import hook
from app.text import TIME_FACT_HEADS

TIME_MARK = "⟪pause {dur} · {hm}⟫"
# the regex comes from the same template: the pieces between {…} as they are, any text without ⟫ or a newline in place of {…}
MARK_RX = re.compile("[^⟫\n]*?".join(re.escape(p) for p in re.split(r"\{\w+\}", TIME_MARK)))
LOOKBACK = 400                      # how many of the chat's last messages to read
RESUME_WINDOW = 16 * 3600           # F2 — resumption within the last 16 hours (not a calendar day: it does not vanish after midnight)


def _clock_text(tz: str, ts: float) -> str:
    return f"{timeutil.hm(tz, ts)} {timeutil.weekday(tz, ts)}"


def gap_min(ctx) -> float:
    return float(ctx.cfg.get("chat.timeline.gapMin"))


def minutes(seconds: float) -> int:
    """Seconds → whole minutes. The only rounding of time: the marks, F0 and F2 are counted with it."""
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


MEDIA_PLACEHOLDER = re.compile(r"\[(" + "|".join(MEDIA_KINDS) + r")\]")        # attachment kinds: one list, in app/channels/base.py


def _live(ctx, r, whole: bool = False) -> bool:
    """A live message of people in this chat. Not counted: her retelling of what others wrote (relay=1: the retelling of a
    joined chat; a digest is not marked), his commands (/…), engine events ("[…]" with no attachment; "[photo]" and the like, by attachment kind, is
    his message — that is how the history of a joined chat writes a photo). All of her messages count (also those on her
    own initiative). In a group "who started" counts only this person and her; whole=True (pauses for marks) takes the
    whole chat, so the history does not change when the author changes."""
    if r["relay"]:
        return False                # her retelling of what others wrote: nobody's start, not the "last message", a pause across it stays whole
    if r["direction"] == "out":
        return True
    text = (r["text"] or "").strip()
    if text.startswith("/"):
        return False
    if not whole and ctx.is_group and ctx.user_id is not None and r["sender_id"] != ctx.user_id:
        return False
    return not (text.startswith("[") and not r["media"] and not MEDIA_PLACEHOLDER.fullmatch(text))


def _rows(ctx, whole: bool = False, since: float | None = None) -> list:
    """The chat's last LOOKBACK messages and, with `since`, every message from that moment on: a fact that speaks about a
    span of time (today's first, the last resumption) must see the whole span, not only what is left in the window."""
    cols = "id, direction, sender_id, text, media, tg_id, ts, relay"
    last = f"SELECT {cols} FROM messages WHERE chat_id=? ORDER BY ts DESC, id DESC LIMIT ?"
    if since is None:
        rows = ctx.db.conn.execute(last, (ctx.chat_id, LOOKBACK)).fetchall()[::-1]
    else:                           # two range reads on the (chat_id, ts) index, joined by id; no scan of the whole chat
        rows = ctx.db.conn.execute(f"SELECT {cols} FROM messages WHERE chat_id=? AND ts>=? UNION SELECT * FROM ({last}) "
                                   "ORDER BY ts, id", (ctx.chat_id, since, ctx.chat_id, LOOKBACK)).fetchall()
    return [r for r in rows if _live(ctx, r, whole)]


def _who(r) -> str:
    return "you" if r["direction"] == "out" else "them"


def facts(ctx) -> dict:
    """Time facts. "Before this message" (F1, F2) is counted over `old`, the rows before the current batch: the batch is
    already in `messages`, and without this the "first after the pause" would be the batch itself. Only
    `resumed_now_min` (the batch came after a pause) and F0 speak about the batch itself."""
    tzh, tzm = ctx.cfg.get("owner.tz"), ctx.cfg.get("persona.tz")
    now = timeutil.clock()
    new = {m.msg_id for m in ctx.batch if m.msg_id}
    ref = min((m.ts for m in ctx.batch), default=now)           # what to compare with: the first new message, or now
    midnight = timeutil.at(tzh, ref).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()   # his day
    span = None if ctx.is_group else min(midnight, ref - RESUME_WINDOW)   # F1, F2 speak about a span; a group shows F0 only
    rows = _rows(ctx, since=span)
    old = [r for r in rows if not (r["direction"] == "in" and r["tg_id"] in new)]
    since = minutes(ref - old[-1]["ts"]) if old else None
    first = next((r for r in old if timeutil.at(tzh, r["ts"]).date() == timeutil.at(tzh, ref).date()), None)
    gap, after, resumed = gap_min(ctx) * 60, None, None
    for a, b in zip(old, old[1:]):
        if b["ts"] - a["ts"] >= gap and ref - b["ts"] <= RESUME_WINDOW:
            after, resumed = {"who": _who(b), "pause_min": minutes(b["ts"] - a["ts"])}, b["ts"]
    night = None                    # F3: the first break ≥ chat.timeline.nightGapH today, if there were messages today before it; a group has no F3
    if not ctx.is_group:
        night_gap, night_end = float(ctx.cfg.get("chat.timeline.nightGapH")), int(ctx.cfg.get("chat.timeline.nightEndH"))
        for i, (a, b) in enumerate(zip(old, old[1:]), 1):
            if a["ts"] >= midnight and timeutil.at(tzh, a["ts"]).hour < night_end and b["ts"] - a["ts"] >= night_gap * 3600:
                run = next((j for j in range(i, len(old)) if _who(old[j]) != _who(b)), len(old)) - i
                night = {"who": _who(b), "ts": b["ts"], "count": run}
                break
    now_pause = minutes(ref - old[-1]["ts"]) if ctx.batch and old and ref - old[-1]["ts"] >= gap else None
    return {"now_theirs": _clock_text(tzh, now), "now_mine": _clock_text(tzm, now), "tz": tzh,
            "since_last_min": since, "first_today": _who(first) if first else None,
            "first_today_ts": first["ts"] if first else None, "first_after_gap": after, "resumed_ts": resumed, "night_break": night,
            "resumed_now_min": now_pause, "group": ctx.is_group}


def lines(f: dict) -> list[tuple[str, str]]:
    """One line per fact — (number, text); the number is part of the text. F0 — since the last message of either of them;
    F1 — today's first message before this one; F2 — the last resumption after a pause (or "with this message"); F3 — who wrote first after the night break (the first break of `chat.timeline.nightGapH` hours that began before `chat.timeline.nightEndH` today, if there were messages today before it). A group
    gets F0 only: "who was first" there is per person, while the pause marks run over the whole chat."""
    H = TIME_FACT_HEADS
    out = [("F0", f"F0: {H['F0'][0]}: " + fmt_dur(f["since_last_min"]) if f["since_last_min"] is not None
            else f"F0: {H['F0'][1]}")]
    if f.get("group"):
        return out
    if f["first_today"]:
        who = "yours" if f["first_today"] == "you" else "theirs"
        tail = " — the tail of the night talk; the morning is F3" if f.get("night_break") else ""   # F1 then names the night, not the morning
        out.append(("F1", f"F1: {H['F1'][0]} (before this one) — {who}, {timeutil.hm(f['tz'], f['first_today_ts'])}{tail}"))
    if f["resumed_now_min"] is not None:
        out.append(("F2", f"F2: {H['F2'][0]} {fmt_dur(f['resumed_now_min'])} the chat was resumed by them with this message"))
    elif f["first_after_gap"]:
        a = f["first_after_gap"]
        out.append(("F2", f"F2: {H['F2'][1]} {fmt_dur(a['pause_min'])} the chat was resumed by {a['who']} "
                          f"at {timeutil.hm(f['tz'], f['resumed_ts'])}"))
    if n := f.get("night_break"):
        other = "they" if n["who"] == "you" else "you"
        out.append(("F3", f"F3: {H['F3'][0]} — {n['who']} wrote first, at {timeutil.hm(f['tz'], n['ts'])}, "
                          f"{n['count']} message{'s' * (n['count'] != 1)} before {other} answered"))
    return out


def line(f: dict) -> str:
    return "; ".join(text for _, text in lines(f))


def pause_marks(ctx) -> list[tuple[float, str]]:
    """Pause marks — (time of the message after the pause, text), from the same live `messages` as `facts()`: in a
    private chat a mark never disagrees with the facts (same duration and hour as F2); in a group the marks cover the
    whole chat, the facts are per person. Only pauses inside the current session (after /new the old part is not
    marked). Where a mark stands in the history is decided by app/turn2.py: before the first record whose `history.ts`
    is not earlier than that time."""
    tzh, gap = ctx.cfg.get("owner.tz"), gap_min(ctx) * 60
    start = ctx.db.session_started(ctx.chat_id)
    rows = _rows(ctx, whole=True)
    return [(b["ts"], TIME_MARK.format(dur=fmt_dur(minutes(b["ts"] - a["ts"])), hm=timeutil.hm(tzh, b["ts"])))
            for a, b in zip(rows, rows[1:]) if b["ts"] - a["ts"] >= gap and b["ts"] >= start]


@hook("notes", order=6)
def time_facts(ctx, topic):
    """Say (v2 turn only): the clock and F0 — always. As a side effect puts the pause marks in the report
    (app/turn2.py places them in the history of both steps) and all lines F0-F3 (`time_lines`): F1-F3 are added to the
    note by app/turn2.py if the thought chose them. v1 has no such note: there `status` tells the time."""
    if not ctx.report.get("v2"):
        return None
    ctx.report["pause_marks"] = pause_marks(ctx)
    f = facts(ctx)
    ctx.report["time_lines"] = lines(f)
    return f"[Time: for them {f['now_theirs']}, for you {f['now_mine']}; {ctx.report['time_lines'][0][1]}.]"


@hook("outgoing", order=9)
def no_time_mark(ctx, text: str) -> str:
    """A pause mark from the history got into the reply (the model copied its look): it is cut out. Not a safety filter
    — it is not a leak."""
    if not text:
        return text
    out = MARK_RX.sub("", text)
    if out == text:
        return text
    ctx.db.event("suppressed", what="time_mark", chat=ctx.chat_id, text=text[:160])
    return re.sub(r"[ \t]{2,}", " ", out).strip()
