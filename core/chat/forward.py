"""Переслать владельцу чужое сообщение из другого чата — как живой человек: короткая подводка + пересылка,
или пересылка + реакция. Рассказать, что с кем-то говорила, поделиться смешным, посплетничать.

Только владельцу в личку (и никогда — его сообщения кому-то). Источник — свежие (3 дня) сообщения других людей из
личек и групп персоны; одно и то же дважды не пересылает.
"""
from __future__ import annotations

import time
from typing import Annotated

from app.skills import tool

FRESH_DAYS = 3


def _find(ctx, who: str, quote: str):
    """Самое свежее чужое сообщение: чат или автор похож на who, в тексте — слова из quote."""
    owner = ctx.cfg.owner_id
    w = (who or "").lower().lstrip("@").strip()
    words = [x for x in (quote or "").lower().split() if len(x) > 2]
    need = max(1, -(-len(words) // 2))
    rows = ctx.db.conn.execute(
        "SELECT * FROM messages WHERE direction='in' AND tg_id IS NOT NULL AND chat_id!=? AND COALESCE(sender_id, 0)!=? "
        "AND ts>? ORDER BY ts DESC LIMIT 800", (owner, owner, time.time() - FRESH_DAYS * 86400)).fetchall()
    for r in rows:
        names = f"{ctx.cfg.who(r['chat_id'])} {ctx.cfg.who(r['sender_id'] or r['chat_id'])}".lower()
        if w and w not in names:
            continue
        text = (r["text"] or "").lower()
        if words and sum(x in text for x in words) >= need:
            return r
    return None


@tool(access="owner")
async def forward_from(ctx,
                       who: Annotated[str, "whose message: a person's name or a group name"],
                       quote: Annotated[str, "a few words from that message (to find it)"],
                       comment: Annotated[str, "your words with the forward — short, your own; may be empty"] = "",
                       comment_first: Annotated[bool, "true — your words first, then the forward; false — the forward, then a reaction"] = True) -> str:
    """Forward someone else's message from another chat to the owner: tell what you were sent; share something funny;
    gossip. Like people do: a short lead-in BEFORE the forward points at it — or a reaction AFTER, in your own words.
    Do not retell or quote the forwarded message — the owner sees it.
    Forward rarely and only what is really worth showing; other people's private things (secrets, what you were asked
    not to tell) — no. Only to the owner; usually NO_REPLY after this."""
    if ctx.is_foreign_chat or not ctx.is_owner:
        return "NOT forwarded: forwarding is only allowed to the owner's private chat."
    r = _find(ctx, who, quote)
    if not r:
        return "No such message found (only other people's from the last 3 days). If you like — just tell it in your own words."
    sent = set(ctx.db.get("forward:sent", []) or [])
    key = f"{r['chat_id']}:{r['tg_id']}"
    if key in sent:
        return "You already forwarded this message — not a second time."
    name = ctx.cfg.who(r["sender_id"] or r["chat_id"])
    where = "" if r["chat_id"] > 0 else f" in «{ctx.cfg.who(r['chat_id'])}»"
    comment = " ".join((comment or "").split())

    async def say(t: str) -> None:
        mid = await ctx.channel.send_text(ctx.chat_id, t)
        ctx.db.add_message(ctx.chat_id, "out", t, tg_id=mid, relay=ctx.relay)

    if comment and comment_first:
        await say(comment)
    mid = await ctx.channel.forward(ctx.chat_id, r["tg_id"], from_chat=r["chat_id"])
    ctx.db.add_message(ctx.chat_id, "out", f"[переслано: сообщение {name}{where}: «{(r['text'] or '')[:200]}»]", tg_id=mid,
                          relay=ctx.relay)
    if comment and not comment_first:
        await say(comment)
    sent.add(key)
    ctx.db.set("forward:sent", sorted(sent)[-300:])
    return (f"Forwarded the message from {name}{where}: «{(r['text'] or '')[:120]}»" + (f" and wrote «{comment}»" if comment else "")
            + ". Do not retell it; nothing to add — NO_REPLY.")
