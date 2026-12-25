"""Связь между чатами — чтобы в одном чате персона не тупила про то, что идёт в другом.

- В группе: с кем из участников персона сейчас переписывается в личке (последние строки) — «завязывайте», «у вас там»,
  «сам с собой общается» тогда понятны. Личку владельца сюда не берём.
- В личке не с владельцем: что только что писали в общей группе (там могли сказать про вас двоих).
- В группе о персоне говорят в третьем лице («бот», местоимения) и прежними именами аккаунта (account.formerNames —
  это НЕ та персона; например, персона, которая жила на этом аккаунте раньше: у людей она так и записана в контактах).
  Какими словами о ней говорят в третьем лице — account.thirdPerson: местоимения зависят от персоны, код их не знает.
Конфиг: chat.crossChat (true) — выключить всё это; account.formerNames ([]); account.thirdPerson (DEFAULTS в app/config.py).
"""
from __future__ import annotations

import re
import time

from app.render import row_line, short
from app.skills import hook
from core.life import state as S

DM_HOURS = 6          # личка, которая «сейчас идёт»
GROUP_MIN = 30        # группа, которая «только что»


def _on(ctx) -> bool:
    return bool(ctx.cfg.get("chat.crossChat", True))


def _line(ctx, row, peer: str) -> str:
    t = S.hm(S.her_tz(ctx), row["ts"])
    return f"[{t}] " + row_line(ctx.db, ctx.cfg, row, me="you")[:160].replace("\n", " ")


def _batch_text(ctx) -> str:
    return " ".join(m.text or "" for m in ctx.batch)


@hook("notes", order=16, guest=True)
def group_dm_note(ctx, topic):
    """В группе: участники, с кем у персоны сейчас идёт личка."""
    if not ctx.is_group or not _on(ctx):
        return None
    now = time.time()
    members = [r[0] for r in ctx.db.conn.execute(
        "SELECT sender_id, MAX(ts) t FROM messages WHERE chat_id=? AND direction='in' AND sender_id>0 AND ts>? "
        "GROUP BY sender_id ORDER BY t DESC", (ctx.chat_id, now - 2 * 86400))]
    out = []
    for uid in members:
        if uid == ctx.cfg.owner_id:
            continue
        rows = ctx.db.recent_messages(uid, 4, since=now - DM_HOURS * 3600)
        if not rows:
            continue
        name = short(ctx.cfg.who(uid))
        out.append(f"• {name} — private chat, latest {S.hm(S.her_tz(ctx), rows[-1]['ts'])}:\n  "
                   + "\n  ".join(_line(ctx, r, name) for r in rows))
        if len(out) >= 3:
            break
    if not out:
        return None
    return ("[You are also talking privately with these group members right now. If the group talks about your private "
            "chat, \"you two\", screenshots from it or asks you to stop — that is what it is about; you remember what was "
            "there. Do not retell the private chat in the group without need.\n" + "\n".join(out) + "]")


@hook("notes", order=16, guest=True)
def dm_group_note(ctx, topic):
    """В личке (не с владельцем): что только что писали в общей группе."""
    if ctx.is_group or not ctx.is_foreign_chat or ctx.service or not _on(ctx) or ctx.chat_id <= 0:
        return None
    now = time.time()
    groups = [r[0] for r in ctx.db.conn.execute(
        "SELECT DISTINCT chat_id FROM messages WHERE chat_id<0 AND sender_id=? AND ts>?", (ctx.chat_id, now - 7 * 86400))]
    out = []
    for g in groups:
        rows = ctx.db.recent_messages(g, 5, since=now - GROUP_MIN * 60)
        if rows:
            out.append(f"«{ctx.cfg.who(g)}»:\n  " + "\n  ".join(_line(ctx, r, "") for r in rows))
    if not out:
        return None
    return ("[You are both in a group, and people just wrote there (you saw it). If it was about you two or about this "
            "chat (for example, you were asked to stop) — take it into account:\n" + "\n".join(out[:2]) + "]")


@hook("notes", order=16, guest=True)
def about_me_note(ctx, topic):
    """В группе о персоне говорят в третьем лице и старыми именами аккаунта."""
    if not ctx.is_group or not _on(ctx):
        return None
    former = [str(x) for x in ctx.cfg.get("account.formerNames") or [] if str(x).strip()]
    text = _batch_text(ctx)
    hit_former = [n for n in former if n.lower() in text.lower()]
    words = [str(w) for w in ctx.cfg.get("account.thirdPerson") or [] if str(w).strip()]
    third = re.search(r"(?<!\w)(" + "|".join(map(re.escape, words)) + r")(?!\w)", text, re.I) if words else None
    if not (third or hit_former):
        return None
    name = ctx.cfg.get("persona.name", "")
    acc = ctx.cfg.get("telegram.accountName") or ""
    names = ", ".join(x for x in (name, acc) if x)
    old = (f" {', '.join(former)} — this is NOT you: another persona who lived on this account before; many people "
           f"still have the account saved under that name. They may call you «{former[0]}» out of habit — you are not "
           f"that persona, you may briefly correct them. When they talk about {former[0]} as the one before you "
           f"(«{former[0]} is dead», «{former[0]} was better») — it is about that persona, not you; you have none of "
           "its memories or its life." if former else "")
    said = ", ".join(f"«{w}»" for w in words)
    return (f"[In the group people often talk about you ({names}) in the third person" + (f": {said}" if said else "")
            + f".{old} If by meaning it is about you — it is about you: answer as the one being talked about, not as an "
            "outside observer. Do not confuse it: that is you, not someone in a picture or a sticker.]")
