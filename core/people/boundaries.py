"""Границы персоны: кто реально достал — перестаёт отвечать, дальше — блок в Telegram.

ignore_person — больше не отвечает этому человеку и сама не пишет; в записной книжке прямым текстом «заебал, не писать».
block_person — блок в Telegram (только после ignore, если продолжает надоедать). Владельца не игнорирует и не блокирует.
unblock_person — владелец может снять. Состояние: state «boundaries» {id: {"state": ignore|block, "since", "reason"}}.
"""
from __future__ import annotations

import time
from typing import Annotated

from app.engine import Gate
from app.skills import hook, tool
from core.debug import thoughts
from core.life import state as S
from core.people.notes import append_note


def get(ctx) -> dict:
    return ctx.db.get("boundaries", {}) or {}


def status(ctx, uid: int) -> str | None:
    return (get(ctx).get(str(uid)) or {}).get("state")


def _set(ctx, uid: int, state: str | None, reason: str = "") -> None:
    b = get(ctx)
    if state:
        b[str(uid)] = {"state": state, "since": time.time(), "reason": reason[:300]}
    else:
        b.pop(str(uid), None)
    ctx.db.set("boundaries", b)


def _target(ctx) -> int | None:
    """Кто достал: собеседник в личке; в группе — автор последнего сообщения."""
    if not ctx.is_group:
        return ctx.chat_id
    return ctx.last.sender_id if ctx.last else None


@hook("gate", order=1, safety=True)
def ignored(ctx, batch):
    if ctx.is_owner or ctx.service:
        return None
    senders = {m.sender_id for m in batch if m.sender_id}
    if not ctx.is_group:
        senders = {ctx.chat_id}
    if senders and all(status(ctx, s) for s in senders):
        names = ", ".join(ctx.cfg.who(s) for s in senders)
        return Gate(f"🚫 Не отвечает: {names} — достал(а)")
    return None


@tool(access="guest")
async def ignore_person(ctx, reason: Annotated[str, "what they did — briefly, in your own words"]) -> str:
    """Stop answering a person who is really annoying (lewdness, pressure, will not stop). From then on you just stay
    silent with them."""
    uid = _target(ctx)
    if not uid or uid == ctx.cfg.owner_id:
        return f"Not allowed for this person (this is {S.owner_name(ctx)})."
    _set(ctx, uid, "ignore", reason)
    append_note(ctx, uid, f"IGNORED: {reason}. Not answering and not writing first.")
    thoughts.post(ctx, f"🚫 Игнор — {ctx.cfg.who(uid)}: {reason}")
    return "Done, you no longer answer this person. You may drop one last line telling them to back off, or just NO_REPLY."


@tool(access="guest")
async def block_person(ctx, reason: Annotated[str, "why you block them"]) -> str:
    """Block someone in Telegram who keeps bothering you even though you already stopped answering them."""
    uid = _target(ctx)
    if not uid or uid == ctx.cfg.owner_id:
        return f"Not allowed for this person (this is {S.owner_name(ctx)})."
    if status(ctx, uid) != "ignore":
        return "First just stop answering (ignore_person) — block only if they keep at it after that."
    try:
        await ctx.channel.block(uid, True)
    except Exception as e:
        return f"Could not block: {e}"
    _set(ctx, uid, "block", reason)
    append_note(ctx, uid, f"BLOCKED: {reason}.")
    thoughts.post(ctx, f"⛔ Блок — {ctx.cfg.who(uid)}: {reason}")
    return "Blocked. NO_REPLY."


@tool(access="owner")
async def unblock_person(ctx, who: Annotated[str, "name or id"]) -> str:
    """Lift the ignore/block from a person (at the owner's request)."""
    q = who.strip().lower()
    hits = [int(u) for u in get(ctx) if q == u or q in ctx.cfg.who(int(u)).lower()]
    if len(hits) != 1:
        return "No unambiguous match. Ignored/blocked now: " + (
            ", ".join(f"{ctx.cfg.who(int(u))} (id {u}, {v['state']})" for u, v in get(ctx).items()) or "nobody")
    uid = hits[0]
    if status(ctx, uid) == "block":
        try:
            await ctx.channel.block(uid, False)
        except Exception as e:
            return f"Could not unblock: {e}"
    _set(ctx, uid, None)
    append_note(ctx, uid, f"Talking again — {S.owner_name(ctx)} asked.")
    return f"Lifted for {ctx.cfg.who(uid)}."
