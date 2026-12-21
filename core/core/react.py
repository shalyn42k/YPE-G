"""Реакции на сообщения.

Реакция — весь ответ только на короткое одиночное («ок», «ахах», мем). Собеседник написал пачку, вопрос или что-то о
вас — инструмент просит ответить ещё и словами (иначе выглядит как игнор).

Как живые: реакция — редко и к месту, не на каждое сообщение. Между реакциями в чате — behavior.reactions.gapMin
(10 мин); одну и ту же — не чаще раза в behavior.reactions.repeatH (2 ч); не из набора персоны (раздел «## реакции»
примеры.md) — не чаще раза в сутки. Не прошло — реакция не ставится, инструмент говорит почему.
"""
from __future__ import annotations

import time
from typing import Annotated

from app.skills import tool


@tool(access="group")   # в группе — как в личке: реакция, стикер, гифка в этот же чат
async def react_message(ctx, emoji: Annotated[str, "one emoji"],
                        message_id: Annotated[int, "message number (#N); if unknown — 0, then the latest"] = 0) -> str:
    """Put a reaction on the other person's message. A reaction can be the whole answer only to a short "ok/haha" —
    then answer NO_REPLY; to several messages or a question — a reaction plus an answer in words."""
    mid = message_id or (ctx.last.msg_id if ctx.last else None)
    if not mid:
        rows = [r for r in ctx.db.recent_messages(ctx.chat_id, 10) if r["direction"] == "in" and r["tg_id"]]
        mid = rows[-1]["tg_id"] if rows else None
    if not mid:
        return "Nothing to react to."
    if why := too_often(ctx, emoji):
        ctx.db.event("reaction_skip", chat=ctx.chat_id, emoji=emoji, why=why)
        return f"Reaction NOT set: {why}. Answer in words (or NO_REPLY if there is nothing to answer)."
    # замены — только настройкой telegram.reactionAliases; модель шлёт эмодзи и с вариантным селектором (VS16), и без
    aliases = {k.replace("\ufe0f", ""): v for k, v in (ctx.cfg.get("telegram.reactionAliases", {}) or {}).items()}
    ok = await ctx.channel.react(ctx.chat_id, int(mid), aliases.get(emoji.replace("\ufe0f", "")) or emoji)
    ctx.db.event("reaction", chat=ctx.chat_id, emoji=emoji, ok=ok)
    if ok:
        log = [x for x in (ctx.db.get(f"react:{ctx.chat_id}") or []) if time.time() - x[0] < 86400]
        ctx.db.set(f"react:{ctx.chat_id}", log + [[time.time(), emoji]])
    if ok and not enough(ctx):
        return "Reaction set. But one reaction is not enough here — they wrote more; answer in words too (briefly is fine)."
    return "Reaction set." if ok else "This reaction cannot be set here — pick another or skip it."


def enough(ctx) -> bool:
    """Можно ли ответить одной реакцией: одно короткое сообщение без вопроса (или только медиа)."""
    if not ctx.batch:
        return True
    texts = [m.text.strip() for m in ctx.batch if (m.text or "").strip()]
    if not texts:
        return True
    return len(texts) == 1 and len(texts[0].split()) <= 4 and "?" not in texts[0]


def too_often(ctx, emoji: str) -> str:
    """Почему сейчас не ставить (или "" — можно)."""
    from core.core.examples import examples
    cfg = ctx.cfg.get("behavior.reactions") or {}
    now = time.time()
    log = [x for x in (ctx.db.get(f"react:{ctx.chat_id}") or []) if now - x[0] < 86400]
    gap = float(cfg.get("gapMin", 10))
    if log and now - log[-1][0] < gap * 60:
        return f"you already reacted {round((now - log[-1][0]) / 60)} min ago — living people do not react to every message"
    if any(e == emoji and now - t < float(cfg.get("repeatH", 2)) * 3600 for t, e in log):
        return f"you used {emoji} recently — the same reaction in a row looks like a bot"
    own = [x.strip() for x in examples(ctx, "реакции", 20) if x.strip()]
    if own and emoji not in own and any(e == emoji for _, e in log):
        return f"{emoji} is not your usual reaction (yours: {' '.join(own)}), and it was already used today"
    return ""
