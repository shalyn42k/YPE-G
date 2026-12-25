"""Присутствие как у человека: читает сообщения собеседника через 3–25 с (если не спит и не занята),
считает активность владельца по часам (для «пишет первой»), подкалывает, если он долго печатает."""
from __future__ import annotations

import asyncio
import random
import time

from app.skills import every, hook
from core.core.examples import canned
from core.life import state as S



@hook("incoming", order=50)
def read_later(ctx, msg):
    """Личка — через 3–25 с; группа — через 10–90 с, даже если персона промолчит (иначе висит непрочитанным, будто не видела)."""
    if S.asleep(ctx.db) or S.busy(ctx.db):
        return None

    async def later():
        await asyncio.sleep(random.uniform(10, 90) if msg.is_group else random.uniform(3, 25))
        if not (S.asleep(ctx.db) or S.busy(ctx.db)):
            await ctx.channel.mark_read(msg.chat_id, msg.msg_id)
    asyncio.get_running_loop().create_task(later())
    return None


@hook("incoming", order=11)
def owner_asked(ctx, msg):
    """Владелец сам попросил (напомнить, разбудить) — метка для шлюза «писать первой»: такое напоминание идёт мимо пауз и лимитов
    (S.core_initiate_ok). Метку ставит ядро, плагин передаёт только факт «просили»."""
    if ctx.is_owner and not msg.is_group and S.ASKED.search(msg.text or ""):
        ctx.db.set(f"owner_asked:{ctx.chat_id}", time.time())
    return None


@hook("incoming", order=10)
def activity(ctx, msg):
    """Сколько владелец пишет в каждый час своего дня (старое забывается ×0.93 в день)."""
    if not ctx.is_owner or msg.is_group:
        return None
    a = ctx.db.get("activity", {}) or {}
    hours = a.get("hours") or [0.0] * 24
    today = S.day(S.his_tz(ctx))
    if a.get("day") != today:
        hours = [x * 0.93 for x in hours]
    hours[S.hour_in(S.his_tz(ctx))] += 1
    ctx.db.set("activity", {"hours": hours, "day": today, "last": time.time()})
    return None


@every("5s")
async def tease(ctx):
    """Печатает минуту и дольше без сообщения — 60% подколоть (один раз за серию)."""
    if S.asleep(ctx.db):
        return
    ids = [ctx.cfg.owner_id, *[r[0] for r in ctx.db.conn.execute(   # владелец + личные чаты, где говорили последние 10 мин
        "SELECT DISTINCT chat_id FROM messages WHERE chat_id>0 AND chat_id!=? AND ts>?", (ctx.cfg.owner_id, time.time() - 600))]]
    teased = set(ctx.db.get("tease:done", []) or [])
    for uid in ids:
        since = ctx.channel.typing_since(uid)
        key = f"{uid}:{int(since or 0)}"
        if not since or time.time() - since < 60 or key in teased:
            continue
        teased.add(key)
        ctx.db.set("tease:done", list(teased)[-50:])
        pool = canned(ctx, "поторопить", "behavior.tease", [],          # слова — только персоны; нет — не торопит
                      persona=ctx.persona_for(uid))
        if pool and random.random() < float(ctx.cfg.get("behavior.teaseChance", 0.6)):
            line = random.choice(pool)
            if not S.can_initiate(ctx, uid, "tease")[0]:
                continue
            ctx.db.event("tease", chat=uid, text=line)
            if await ctx.send(line, chat_id=uid):
                S.record_initiate(ctx, uid, "tease")
