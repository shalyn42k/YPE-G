"""Память: поиск по всей переписке (FTS5) и «не успела договорить»."""
from __future__ import annotations

import datetime as dt
import time
from typing import Annotated

from app.skills import hook, tool


@tool(access="guest")
async def memory_search(ctx, query: Annotated[str, "what to recall: words from the conversation"],
                        limit: Annotated[int, "how many messages to return, up to 20"] = 8) -> str:
    """Recall what you talked about earlier (search across your whole chat, including old days)."""
    # гости ищут только в своём чате, владелец — везде
    chat = None if ctx.is_owner else ctx.chat_id
    rows = ctx.db.search(query, chat_id=chat, limit=max(1, min(int(limit), 20)))
    if not rows:
        return "Nothing like that found."
    out = []
    for r in rows:
        when = dt.datetime.fromtimestamp(r["ts"]).strftime("%d.%m %H:%M")
        who = "you" if r["direction"] == "out" else ctx.cfg.who(r["sender_id"] or 0)
        out.append(f"{when} {who}: {r['text'][:300]}")
    return "\n".join(out)


@hook("notes", order=10, guest=True)
def unsaid(ctx, topic):
    """Если пачку прервали — подсказать, что персона не договорила."""
    u = ctx.db.get(f"unsaid:{ctx.chat_id}")
    if not u:
        return None
    ctx.db.delete(f"unsaid:{ctx.chat_id}")
    if time.time() - u["ts"] > 20 * 60:
        return None
    rest = " / ".join(u.get("parts") or [u.get("text", "")])[:400]
    return (f"[You did not finish — they wrote first. Unsaid: «{rest}». If it still fits — weave it in briefly in reply "
            "to their new message, if not — forget it. Do not repeat what was already sent.]")
