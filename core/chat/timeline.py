"""Time facts of a chat — one place (docs/architecture.md §7). Everything about "who, when, how long ago" comes only
from the `messages` table; the pause marks in the history are placed by the `history.ts` column, and a mark says
nothing about who wrote.

- `facts(ctx)` — a dict of facts; `line(f)` — the same in one line; used by `perception` (think) and by the
  `time_facts` note (say, v2 only).
- `TIME_MARK` — the one template of a pause mark; the `no_time_mark` filter cuts from the reply whatever looks like it.
- The pause threshold is `chat.timeline.gapMin`."""
from __future__ import annotations

import re

from app import timeutil
from app.channels.base import MEDIA_KINDS
from app.skills import hook

TIME_MARK = "⟪pause {dur} · {hm}⟫"
# the regex comes from the same template: the pieces between {…} as they are, any text without ⟫ or a newline in place of {…}
MARK_RX = re.compile("[^⟫\n]*?".join(re.escape(p) for p in re.split(r"\{\w+\}", TIME_MARK)))
LOOKBACK = 400                      # how many of the chat's last messages to read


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


MEDIA_PLACEHOLDER = re.compile(r"\[(" + "|".join(MEDIA_KINDS) + r")\]")        # attachment kinds: one list, in app/channels/base.py


def _live(ctx, r, whole: bool = False) -> bool:
    """A live message of people in this chat. Not counted: her retelling of what others wrote (relay=1: a digest, joining
    a chat), his commands (/…), engine events ("[…]" with no attachment; "[photo]" and the like, by attachment kind, is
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
    ref = min((m.ts for m in ctx.batch), default=now)           # what to compare with: the first new message, or now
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
    """Pause marks — (time of the message after the pause, text), from the same live `messages` as `facts()`: a mark
    never disagrees with the facts line. Only pauses inside the current session (after /new the old part is not
    marked). Where a mark stands in the history is decided by app/turn2.py: before the first record whose `history.ts`
    is not earlier than that time."""
    tzh, gap = ctx.cfg.get("owner.tz"), gap_min(ctx) * 60
    start = ctx.db.session_started(ctx.chat_id)
    rows = _rows(ctx, whole=True)
    return [(b["ts"], TIME_MARK.format(dur=fmt_dur((b["ts"] - a["ts"]) // 60), hm=timeutil.hm(tzh, b["ts"])))
            for a, b in zip(rows, rows[1:]) if b["ts"] - a["ts"] >= gap and b["ts"] >= start]


@hook("notes", order=6)
def time_facts(ctx, topic):
    """Say (v2 turn only): the same facts that think sees. As a side effect puts the pause marks in the report —
    app/turn2.py places them in the history of both steps. v1 has no such note: there `status` tells the time."""
    if not ctx.report.get("v2"):
        return None
    ctx.report["pause_marks"] = pause_marks(ctx)
    f = facts(ctx)
    return f"[Time: for them {f['now_theirs']}, for you {f['now_mine']}; {line(f)}.]"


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
