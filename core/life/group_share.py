"""Сама пишет в группы: не только вклинивается, когда там уже говорят, но и сама кидает мем, мысль или подхватывает
недавнюю тему — как участник, а не бот, который отвечает только на упоминание.

behavior.groupShare: {"chancePerHour": 0 (выкл), "perDay": 2 (на группу), "minGapH": 3 (после последнего сообщения персоны там),
                      "activeH": 8 (в группе кто-то писал за последние N ч — иначе там мёртво, не пишет),
                      "groups": [] (id; пусто — все группы из people.groups)}
"""
from __future__ import annotations

import random
import time

from app.skills import every
from core.debug import thoughts
from core.life import state as S


def _cfg(ctx) -> dict:
    return {"chancePerHour": 0, "perDay": 2, "minGapH": 3, "activeH": 8, "groups": [],
            **(ctx.cfg.get("behavior.groupShare") or {})}


def candidates(ctx, c: dict, st: dict) -> list[int]:
    ids = [int(g) for g in (c.get("groups") or ctx.cfg.get("people.groups", {}) or {})]
    now = time.time()
    out = []
    for g in ids:
        if st.get("n", {}).get(str(g), 0) >= c["perDay"]:
            continue
        last_in = ctx.db.conn.execute("SELECT MAX(ts) FROM messages WHERE chat_id=? AND direction='in'", (g,)).fetchone()[0] or 0
        last_out = ctx.db.conn.execute("SELECT MAX(ts) FROM messages WHERE chat_id=? AND direction='out'", (g,)).fetchone()[0] or 0
        if now - last_in > c["activeH"] * 3600 or now - last_out < c["minGapH"] * 3600:
            continue
        if now - last_in < 120 or ctx.engine.busy(g):
            continue   # там прямо сейчас говорят — это решит обычный «вклиниться»
        out.append(g)
    return out


def prompt(ctx, g: int) -> str:
    rows = ctx.db.recent_messages(g, 15)
    talk = "\n".join(f"{'you' if r['direction'] == 'out' else ctx.cfg.who(r['sender_id'] or 0)}: {' '.join((r['text'] or '').split())[:140]}"
                     for r in rows if (r["text"] or "").strip())
    return "\n".join([
        f"You felt like writing to the group «{ctx.cfg.who(g)}» on your own — you are one of them here, not a bot on call.",
        "What you can do (pick one that feels natural now): drop a meme from your collection (media_send kind \"meme\", "
        "query — on what people talked about here, or just funny); recall and pick up a topic from here recently; tell "
        "something short from your day or ask the others about something.",
        "1–2 short messages, in your own style, no \"hi everyone\". Invent nothing about the members.",
        "Latest in the group:\n" + (talk or "(empty)"),
        "If writing now feels odd or there is nothing to say — reply exactly NO_REPLY.",
    ])


@every("15m", name="group_share")
async def group_share(ctx):
    c = _cfg(ctx)
    p = float(c.get("chancePerHour") or 0) / 4
    if p <= 0 or S.quiet_now(ctx) or S.asleep(ctx.db) or S.busy(ctx.db):
        return
    st = ctx.db.get("group_share", {}) or {}
    today = S.day(S.her_tz(ctx))
    if st.get("day") != today:
        st = {"day": today, "n": {}}
    pool = candidates(ctx, c, st)
    if not pool:
        ctx.db.set("group_share", st)
        return
    roll = random.random()
    thoughts.roll_line(ctx, "👥 пост в группу", p, roll, f"групп, где можно: {len(pool)}")
    if roll >= p:
        ctx.db.set("group_share", st)
        thoughts.decision(ctx, "group_share", "skip", f"кубик не выпал (шанс {p * 100:.0f}%)")
        return
    g = random.choice(pool)
    if not S.can_initiate(ctx, g, "group_share")[0]:
        ctx.db.set("group_share", st)
        return
    st["n"][str(g)] = st["n"].get(str(g), 0) + 1
    ctx.db.set("group_share", st)
    sent = await ctx.engine.service_turn(g, prompt(ctx, g), label=f"👥 пишет в группу сама: {ctx.cfg.who(g)}")
    if sent:
        S.record_initiate(ctx, g, "group_share")
    thoughts.decision(ctx, "group_share", "write" if sent else "skip",
                      f"{ctx.cfg.who(g)}: " + (" / ".join(sent)[:120] if sent else "без сообщения"))
