"""Персоне кинули мем/картинку/видео: реакция как у живого человека, а не пересказ того, что собеседник и так видел.

Примеры реакций — раздел «## мем» в примеры.md персоны. Если собеседник просит объяснить — объясняет коротко своими
словами. Конфиг behavior.media: {"reactOnly": 0.3} — шанс ответить только реакцией/стикером.
"""
from __future__ import annotations

import random

from app.skills import hook
from core.core.editor import EXPLAIN, VISUAL
from core.core.examples import examples, quoted


@hook("notes", order=46, guest=True)
def on_media(ctx, topic):
    if ctx.service or not ctx.batch:
        return None
    vis = [md for m in ctx.batch for md in m.media if md.kind in VISUAL and not md.meta.get("mine")]
    if not vis:
        return None
    if EXPLAIN.search(ctx.text or ""):
        return "[They ask you to explain what is there — explain briefly, in your own words, as to someone close, 1–2 sentences.]"
    out = ["[You were sent a picture/meme/video — the sender HAS seen it: do not retell what is there and do not explain "
           f"the joke. React like a living person, briefly and to the emotion, the way you usually do: {quoted(ctx, 'мем')} — "
           "or just a couple of words of your own. No stock questions about where they find such things.]"]
    p = (ctx.cfg.get("behavior.media") or {}).get("reactOnly", 0.3)
    r = random.random()
    ctx.dice(f"на мем/картинку — только реакцией/стикером: шанс {p * 100:.0f}% · выпало {r * 100:.0f} → {'✅' if r < p else '❌'}")
    if r < p:
        last = ctx.batch[-1].msg_id or 0
        out.append(f"[This time answer WITHOUT text: a reaction to this message (react_message, message_id {last}" + (", " + " / ".join(examples(ctx, "реакции", 6)) if examples(ctx, "реакции", 6) else "") + ") "
                   "or a sticker (sticker_send) — and NO_REPLY.]")
    return "\n".join(out)
