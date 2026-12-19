"""Что с персоной сейчас — одинаково во всех чатах.

Состояние персоны живёт в разговоре с владельцем (легла, на работе, ест, едет домой), а в группах и с другими модель
этого не видит и сочиняет своё («я на работе» в 22:00, когда только что легла спать). Пометка для чужих чатов и групп:
сон/занятость + последние слова персоны владельцу за 3 часа о том, что она делает.
"""
from __future__ import annotations

import time

from app.skills import hook
from core.life import state as S


@hook("notes", order=6)
def now_everywhere(ctx, topic):
    if ctx.is_owner and not ctx.is_group:
        return None
    tz = S.his_tz(ctx)
    out = []
    if S.asleep(ctx.db):
        out.append("you are asleep (went to bed)")
    elif S.busy(ctx.db):
        out.append("you are busy: " + (S.busy_state(ctx.db).get("why") or "stuff"))
    # дневник дня догоняет за пару минут; до того — последние слова персоны владельцу (только про себя: где/что делает)
    rows = ctx.db.conn.execute("SELECT ts, text FROM messages WHERE chat_id=? AND direction='out' AND ts>? "
                               "AND text NOT LIKE '[%' ORDER BY ts DESC LIMIT 3",
                               (ctx.cfg.owner_id, time.time() - 20 * 60)).fetchall()[::-1]
    said = "; ".join(f"{S.hm(tz, r['ts'])} «{' '.join(r['text'].split())[:90]}»" for r in rows)
    if not out and not said:
        return None
    return ("[What is really going on with you now (the same for every chat — do not contradict it): "
            + (", ".join(out) + ". " if out else "")
            + (f"You just wrote to the owner (their time): {said} — this shows where you are and what you are doing (do "
               "not retell the owner's affairs from it to others). " if said else "")
            + "Do not invent anything else about your \"now\" (not \"at work\" if you are at home lying down).]")
