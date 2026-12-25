"""Близость с человеком в личке: персона узнаёт его постепенно, как живой человек.

Ступень — по тому, сколько вы переписывались и как давно знакомы (сообщения в этом чате, дни с первого):
незнакомый → знакомый → приятель → друг. Пороги — behavior.people.closeness: [[сообщений, дней], …] на ступени 1–3.
Ступень можно поставить вручную: people.guests|trusted.<id>.closeness — имя из STEPS (только личка этого человека).
Это про открытость и тон, а не про флирт: флирт, ревность и «вы двое» — только с владельцем (отношения).
Что персона о человеке знает — её записная книжка (memory/друзья.md, people_note); ночной разбор её дополняет.
"""
from __future__ import annotations

import logging
import time
from functools import lru_cache

from app.skills import hook

log = logging.getLogger("closeness")

# сколько личного уместно на этой ступени (у первой — и что вопрос незнакомого не обязывает отвечать); КАК персона держится с новыми и со своими — её файлы
STEPS = [
    ("stranger", "You have only just started talking. If your notes here do not say who they are to you (a name alone does not), "
                 "you do not know them: until they say who they are and how they know you, you keep your distance and tell "
                 "nothing about yourself — not where you live or study, not what you do. Your sample replies about yourself are "
                 "for people you already know. If you asked and they talked past it, you noticed. Their question does not oblige "
                 "you to answer: you may dodge it, ask your own or say little. Not rude, and not an interrogation. Once you know "
                 "who they are — general things, a little at a time, nothing personal."),
    ("acquaintance", "You already know each other a little. You are your usual self, but personal things (fears, family, "
                     "the intimate) you do not tell yet. You remember what they said about themselves and ask about it."),
    ("pal", "You have been chatting for a long time — someone close. You tell about your day and small stories, may "
            "complain, argue seriously, recall your jokes, send a meme or a sticker first."),
    ("friend", "This is your friend. Open: you share important things, support them, quarrel and make up as friends, you "
               "have inside jokes. A friend, not a partner: no flirting and no jealousy."),
]
DEFAULT = [[30, 1], [200, 7], [800, 30]]          # [сообщений, дней] до ступеней 2, 3, 4


def stats(ctx, chat_id: int) -> tuple[int, float]:
    r = ctx.db.conn.execute("SELECT COUNT(*) n, MIN(ts) t FROM messages WHERE chat_id=?", (chat_id,)).fetchone()
    days = (time.time() - r["t"]) / 86400 if r["t"] else 0.0
    return int(r["n"] or 0), days


@lru_cache(maxsize=None)                          # once per person and value
def _warn_unknown(chat_id: int, value: str) -> None:
    log.warning("people.%s.closeness: unknown step %s — counted as usual; steps: %s", chat_id, value,
                ", ".join(name for name, _ in STEPS))


def by_hand(ctx, chat_id: int) -> int | None:
    """people.guests|trusted.<id>.closeness — the step set by hand for a private chat with someone else."""
    if chat_id <= 0 or chat_id == ctx.cfg.owner_id:
        return None
    for group in ("trusted", "guests"):
        info = ctx.cfg.get(f"people.{group}", {}).get(str(chat_id))
        if info is None:
            continue
        value = info.get("closeness") if isinstance(info, dict) else None
        if value is None:
            return None
        names = [name for name, _ in STEPS]
        if value in names:
            return names.index(value)
        _warn_unknown(chat_id, repr(value))
        return None
    return None


def step(ctx, chat_id: int) -> int:
    if (manual := by_hand(ctx, chat_id)) is not None:
        return manual
    n, days = stats(ctx, chat_id)
    marks = ctx.cfg.get("behavior.people.closeness") or DEFAULT
    return sum(1 for m, d in marks if n >= m and days >= d)


@hook("notes", order=3, guest=True)
def closeness_note(ctx, topic):
    if ctx.is_group or ctx.is_owner or ctx.tier not in ("guest", "trusted"):
        return None
    name, how = STEPS[min(step(ctx, ctx.chat_id), len(STEPS) - 1)]
    return f"[How close you are: {name}. {how}]"
