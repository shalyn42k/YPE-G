"""Гифки и новые стикеры из всего Telegram, а не только из того, что персоне присылали.

gif_send — поиск через встроенный @gif (Tenor); превью первых 4 персона «рассматривает» и выбирает подходящую по смыслу.
Вкус персоны — style.gifs: taste (какие гифки ей смешны — учитывается при выборе) и flavors (слова вроде «meme», «cat»:
одно случайное добавляется ко второму поиску, чтобы находились мемы, а не сток-реакции).
sticker_find — ищет публичные стикерпаки по слову и добавляет в свой каталог (не больше stickerPacksPerDay в день).
"""
from __future__ import annotations

import base64
import re
import random
import time
from typing import Annotated

from app.llm.base import ChatRequest, LLMError
from app.skills import tool
from core.chat import stickers

PICK = ("You are choosing a gif to reply in a chat. Needed: «{about}». Below are {n} previews (in order 1…{n}). "
        "{taste}Answer strictly: number of the best | what is on it in one sentence. If none fits the meaning — 0 | why.")
TASTE = "The persona's taste: {}. Of those that fit the meaning, take the funniest to that taste; what is not to that taste — do not take. "


def _taste(ctx) -> tuple[str, list[str]]:
    g = (ctx.cfg.get("style", {}) or {}).get("gifs") or {}
    return str(g.get("taste") or "").strip(), [w for w in (g.get("flavors") or []) if isinstance(w, str) and w.strip()]


async def _pick(ctx, about: str, thumbs: list[bytes | None], taste: str = "") -> tuple[int, str]:
    imgs = [(i, t) for i, t in enumerate(thumbs) if t]
    if not imgs:
        return 0, ""
    content = [{"type": "text", "text": f"Previews 1…{len(imgs)}."}]
    content += [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(t).decode()}} for _, t in imgs]
    try:
        r = await ctx.engine.llm.chat(ChatRequest(system=PICK.format(about=about, n=len(imgs), taste=TASTE.format(taste) if taste else ""), max_tokens=3000,
                                                  messages=[{"role": "user", "content": content}]), role="media")
    except LLMError:
        return imgs[0][0] + 1, ""
    m = re.match(r"\s*(\d+)\s*\|?\s*(.*)", r.text or "", re.S)
    if not m:
        return imgs[0][0] + 1, ""
    k = int(m.group(1))
    if k <= 0 or k > len(imgs):
        return -1, m.group(2).strip()[:200]
    return imgs[k - 1][0] + 1, " ".join(m.group(2).split())[:200]


@tool(access="group")   # в группе — как в личке: реакция, стикер, гифка в этот же чат
async def gif_send(ctx, query: Annotated[str, "what to search — 1–3 words, English finds better: facepalm, cat dancing"],
                   about: Annotated[str, "what you want to say with this gif / which emotion"] = "") -> str:
    """Find any gif in Telegram by meaning and send it (instead of words or together with them)."""
    taste, flavors = _taste(ctx)
    queries = [query]
    if flavors and not any(f.lower() in query.lower() for f in flavors):
        queries.append(f"{query} {random.choice(flavors)}")
    thumbs, where = [], []
    for q in queries:
        got = await ctx.channel.gif_search(q, 4)
        thumbs += got
        where += [(q, i) for i in range(len(got))]
    if not thumbs:
        return "Nothing found — NOTHING was sent. Answer in words or try another query."
    k, desc = await _pick(ctx, about or query, thumbs, taste)
    if k < 0:
        return f"Found the wrong thing ({desc}) — NOTHING was sent. Try another query or just use words."
    q, idx = where[max(k - 1, 0)]
    reply = ctx.last.msg_id if ctx.last and ctx.is_group else None
    await ctx.act("choose_sticker", random.uniform(2, 5))        # листает гифки
    mid = await ctx.channel.gif_send(ctx.chat_id, q, idx, reply_to=reply)
    if not mid:
        return "Sending failed — NOTHING was sent."
    ctx.report["gif_sent"] = True
    ctx.db.add_message(ctx.chat_id, "out", f"[гифка: {desc or query}]", tg_id=mid, relay=ctx.relay)
    return f"Sent: gif — {desc or query}. If there is nothing to add — NO_REPLY."


@tool(access="guest")
async def sticker_find(ctx, query: Annotated[str, "which stickers you need — a word or topic: cats, anime, memes"]) -> str:
    """Find new sticker packs on a topic across Telegram and add them to yourself (then send them with sticker_send)."""
    st = ctx.db.get("sticker_find", {}) or {}
    today = time.strftime("%Y-%m-%d")
    if st.get("day") != today:
        st = {"day": today, "n": 0}
    lim = int((ctx.cfg.get("behavior.stickers") or {}).get("packsPerDay", 3))
    if st["n"] >= lim:
        return "Enough new packs for today — use what you have (sticker_send)."
    names = await ctx.channel.sticker_search(query, 3)
    have = stickers.catalog(ctx)["packs"]
    names = [n for n in names if n not in have]
    if not names:
        return "No new packs found on this topic."
    res = await stickers.add_pack(ctx, names[0])
    st["n"] += 1
    ctx.db.set("sticker_find", st)
    return res + ". In a couple of minutes, once described, you can send them (sticker_send)."
