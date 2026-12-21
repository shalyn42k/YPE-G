"""Занятость (работа, пары): болтовня копится, раз в 8–28 мин персона отвечает на всё сразу.
Сразу проходят: медиа, важное/просьбы, 15 мин после «срочно», ≥3 сообщений собеседника за 5 мин. Группы — не касается."""
from __future__ import annotations

import random
import time
from typing import Annotated

from app.engine import Gate
from app.skills import every, hook, tool
from core.debug import thoughts
from core.life import state as S


@tool(access="owner")
async def busy_set(ctx, minutes: Annotated[float, "how long you will be busy, min (0 — free again)"],
                   why: Annotated[str, "what keeps you busy, briefly"] = "stuff") -> str:
    """Set yourself busy (work, studies, errands): you answer in snatches — small talk piles up and every 10–30 minutes
    you answer it all at once; important things get through at once. Do not announce it as a system, just live."""
    m = max(0.0, min(720.0, float(minutes or 0)))
    ctx.db.set("busy", {"until": time.time() + m * 60, "why": str(why)[:80], "pending": False, "nextReplyAt": 0} if m else {})
    return "ok" if m else "ok, no longer busy"


@hook("incoming", order=20)
def track_urgent(ctx, msg):
    if not ctx.is_owner or ctx.is_group:
        return None
    if S.important_rx(ctx).search(msg.text or ""):
        ctx.db.set("busy:lastUrgent", time.time())
    times = [t for t in (ctx.db.get("busy:inbound", []) or []) if time.time() - t < 300] + [time.time()]
    ctx.db.set("busy:inbound", times[-10:])
    return None


@hook("gate", order=40)
def busy_gate(ctx, batch):
    if not ctx.is_owner or ctx.is_group or not S.busy(ctx.db) or S.asleep(ctx.db):
        return None
    b = S.busy_state(ctx.db)
    has_media = any(m.media and m.media[0].kind != "sticker" for m in batch)
    important = bool(S.important_rx(ctx).search(ctx.text))
    urgent_window = time.time() - (ctx.db.get("busy:lastUrgent") or 0) < 15 * 60
    spammed = len([t for t in (ctx.db.get("busy:inbound", []) or []) if time.time() - t < 300]) >= 3
    why = ("фото/видео" if has_media else "важное/просьба/дело" if important
           else "после «срочно» 15 мин всё проходит" if urgent_window else "засыпал сообщениями" if spammed else None)
    if why:
        ctx.report["gate_note"] = f"🔓 Прошло сквозь занятость ({b.get('why')}): {why}"
        if b.get("pending"):
            ctx.db.set("busy", {**b, "pending": False, "nextReplyAt": 0})
        return None
    if not b.get("pending"):
        b.update(pending=True, nextReplyAt=time.time() + random.uniform(8, 28) * 60)
        ctx.db.set("busy", b)
    tz = S.his_tz(ctx)
    return Gate(f"⏸ Придержано занятостью («{b.get('why')}»): ответит в «минутку» ~{S.hm(tz, b['nextReplyAt'])}, "
                f"освободится ~{S.hm(tz, b.get('until'))}")


@hook("notes", order=25)
def busy_note(ctx, topic):
    if ctx.is_group or not ctx.is_owner:
        return None
    if S.busy(ctx.db):
        b = S.busy_state(ctx.db)
        return (f"[You are busy now: {b.get('why')}, until ~{S.hm(S.her_tz(ctx), b.get('until'))} your time. You answer "
                "in snatches, briefly. Do not say you are resting or lying around — you are busy; done earlier — first "
                "busy_set 0. In between things.]")
    return "[At work or in class — busy_set.]"


@every("1m")
async def busy_pending(ctx):
    """Минутка: ответить на накопившееся (или персона освободилась)."""
    b = S.busy_state(ctx.db)
    if not b.get("pending"):
        return
    busy_now = S.busy(ctx.db)
    if busy_now and time.time() < (b.get("nextReplyAt") or 0):
        return
    if ctx.engine.busy(ctx.cfg.owner_id):
        return
    if not S.can_initiate(ctx, ctx.cfg.owner_id, "busy")[0]:
        return
    ctx.db.set("busy", {**b, "pending": False, "nextReplyAt": 0})
    thoughts.decision(ctx, "busy", "write", "ответ на накопившееся")
    said = await ctx.say("\n".join([
        f"You are busy ({b.get('why')}), but you have a minute." if busy_now else "You are free now.",
        "While you were busy, the owner wrote to you (see their latest messages above that you have not answered yet). "
        "Answer them now — briefly, like someone glancing at the phone between things: one or two messages for all of "
        "it, replies to specific ones. You may mention in passing that you are busy. If there is nothing left to answer — "
        "reply exactly NO_REPLY.",
    ]), label="⏸ ответ после занятости")
    if said:
        S.record_initiate(ctx, ctx.cfg.owner_id, "busy")


@hook("signals", order=25)
def busy_signal(ctx):
    """v2: занятость — факт."""
    if not S.busy(ctx.db):
        return None
    b = S.busy_state(ctx.db)
    return f"you are busy until {S.hm(S.her_tz(ctx), b.get('until'))}: {b.get('why') or 'stuff'}"
