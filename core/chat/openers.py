"""Одинаковые зачины. Первое сообщение после долгой тишины («слушай…», «о живой», «кстати») модель повторяет изо дня в день.

- В пометки хода, который начинает разговор: как персона начинала в последние разы — «начни по-другому».
- Если всё равно начала тем же словом-зачином, что и в ≥2 из последних 5 разов, — это слово срезается (смысл не меняется).
Зачин — сообщение персоны после ≥3 ч тишины в этом чате (её ход первой или ответ на первое сообщение собеседника).
"""
from __future__ import annotations

import re
import time

from app.skills import hook

GAP = 3 * 3600
FILLERS = {"слушай", "слушай-ка", "кстати", "короче", "ну", "о", "а", "так", "блин", "вообще", "эй", "ой",
           "so", "like", "ok", "okay", "wait", "yo", "omg", "bro", "btw", "anyway", "hey", "ngl", "lowkey"}


def _first_word(text: str) -> str:
    m = re.match(r"\s*(?:\[\[[^\]]*\]\]\s*)?([а-яёa-z-]+)", (text or "").lower())
    return m.group(1) if m else ""


def recent_openers(ctx, n: int = 6) -> list[str]:
    rows = ctx.db.conn.execute("SELECT direction, text, ts FROM messages WHERE chat_id=? ORDER BY ts DESC, id DESC LIMIT 400",
                               (ctx.chat_id,)).fetchall()[::-1]
    out, prev = [], None
    for r in rows:
        if r["direction"] == "out" and (r["text"] or "").strip() and not r["text"].startswith("[") \
                and (prev is None or r["ts"] - prev >= GAP):
            out.append(" ".join(r["text"].split())[:60])
        prev = r["ts"]
    return out[-n:]


def _opening(ctx) -> bool:
    """Этот ход начинает разговор: до него (не считая новых сообщений собеседника) в чате ≥3 ч тишины."""
    ids = {m.msg_id for m in ctx.batch}
    t0 = min((m.ts for m in ctx.batch), default=None)
    rows = [r for r in ctx.db.recent_messages(ctx.chat_id, 20) if r["tg_id"] not in ids]
    last = rows[-1]["ts"] if rows else None
    ref = t0 or time.time()
    return last is None or ref - last >= GAP


@hook("notes", order=13, guest=True)
def openers_note(ctx, topic):
    if ctx.is_group or not _opening(ctx):
        return None
    ops = recent_openers(ctx)
    ctx.report["opening"] = ops
    if len(ops) < 2:
        return None
    return ("[This is how you started the conversation the last few times: " + " · ".join(f"«{o}»" for o in ops[-5:])
            + ". Start differently — not with the same words and not with the same move.]")


@hook("outgoing", order=55)
def openers_outgoing(ctx, text: str) -> str:
    ops = ctx.report.get("opening")
    w = _first_word(text)
    if not ops or w not in FILLERS:
        return text
    if sum(_first_word(o) == w for o in ops[-5:]) < 2:
        return text
    m = re.match(r"(\s*(?:\[\[[^\]]*\]\]\s*)?)" + re.escape(w) + r"[\s,.!…-]*", text, re.I)
    rest = text[m.end():] if m else text
    if not rest.strip():
        return text
    ctx.db.event("suppressed", what="opener", word=w)
    return m.group(1) + rest if m else rest
