"""Близость с человеком в личке: персона узнаёт его постепенно, как живой человек.

Ступень — по тому, сколько вы переписывались и как давно знакомы (сообщения в этом чате, дни с первого):
незнакомый → знакомый → приятель → друг. Пороги — behavior.people.closeness: [[сообщений, дней], …] на ступени 1–3.
Это про открытость и тон, а не про флирт: флирт, ревность и «вы двое» — только с владельцем (отношения).
Что персона о человеке знает — её записная книжка (memory/друзья.md, people_note); ночной разбор её дополняет.
"""
from __future__ import annotations

import time

from app.skills import hook

# только сколько личного уместно на этой ступени; КАК персона держится с новыми и со своими — её файлы
STEPS = [
    ("stranger", "You have only just started talking. You keep some distance: ask more than you tell, about yourself — "
                 "general things, nothing personal. You are getting to know them."),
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


def step(ctx, chat_id: int) -> int:
    n, days = stats(ctx, chat_id)
    marks = ctx.cfg.get("behavior.people.closeness") or DEFAULT
    return sum(1 for m, d in marks if n >= m and days >= d)


@hook("notes", order=3, guest=True)
def closeness_note(ctx, topic):
    if ctx.is_group or ctx.is_owner or ctx.tier not in ("guest", "trusted"):
        return None
    name, how = STEPS[min(step(ctx, ctx.chat_id), len(STEPS) - 1)]
    return f"[How close you are: {name}. {how}]"
