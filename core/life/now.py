"""Что с персоной сейчас — одинаково во всех чатах.

Состояние персоны живёт в разговоре с владельцем (легла, на работе, ест, едет домой), а в группах и с другими модель
этого не видит и сочиняет своё («я на работе» в 22:00, когда только что легла спать). Пометка для чужих чатов и групп:
только «спит» / «занята» — без причины и без слов персоны владельцу.
"""
from __future__ import annotations

from app.skills import hook
from core.life import state as S


@hook("notes", order=6, guest=True)
def now_everywhere(ctx, topic):
    if not ctx.is_foreign_chat:
        return None
    out = []
    if S.asleep(ctx.db):
        out.append("you are asleep (went to bed)")
    elif S.busy(ctx.db):
        out.append("you are busy")
    if not out:
        return None
    return ("[What is really going on with you now (the same for every chat — do not contradict it): " + ", ".join(out)
            + ". Do not invent anything else about your \"now\" (not \"at work\" if you are at home lying down).]")
