"""Сон по часовому поясу ПЕРСОНЫ.

- sleep_start можно только ночью по её времени (behavior.sleep.allowedHours, по умолчанию 22–05), подъём 08:30–10:30.
- Пока спит: болтовня глушится до модели и остаётся непрочитанной; важное проходит (отвечает сонно); на 3-ю болтовню — одна
  сонная заготовка за ночь (раздел «## сонная» в примеры.md, иначе behavior.sleep.groggy). Проснулась — читает, что пришло
  ночью в личку, и отвечает (wake_inbox).
- Попрощалась ночью («Покойник», «я сплю»…), а sleep_start не вызвала — считаем, что легла.
- Днём «спокойной ночи» из ответа вырезается.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from typing import Annotated

from app.channels.base import Incoming, Media
from app.engine import Gate
from app.skills import every, hook, tool
from core.core.examples import canned
from core.life import state as S

GOODBYE = (r"иду спать|пош(?:ла|ёл|ел) спать|уш(?:ла|ёл|ел) спать|я спать|спатки|всё,? сплю|я сплю|спокойной|вырубаюсь|отрубаюсь|"
           r"глаза (слипаются|не открываются|закрываются)|напишешь завтра|до завтра|ложусь спать")


def goodbye_rx(ctx) -> str:
    """Общие прощания + собственные прощания персоны (раздел «## прощание» в примеры.md) + behavior.sleep.goodbyeRegex."""
    from core.core.examples import examples
    # прощания персоны: из одного слова («ночи», «gn») — только в конце короткой фразы («ok gn»), иначе «такие ночи» укладывает её спать
    own = [(r"(?:^|\n)\s*(?:\S+\s+){0,2}" + re.escape(w) + r"[\s.!)]*(?:$|\n)") if len(w.split()) == 1
           else (r"(?<!\w)" + re.escape(w) + r"(?!\w)")
           for w in (x.strip("«» ").lower() for x in examples(ctx, "прощание")) if 2 <= len(w) < 40]
    return "|".join(x for x in (ctx.cfg.get("behavior.sleep.goodbyeRegex") or GOODBYE, *own) if x)
DAY_GOODNIGHT = re.compile(r"спокойной( ночи)?|доброй ночи|сладких снов|споки|снов тебе|иду спать|пош(?:ла|ёл|ел) спать", re.I)


@tool(access="owner")
async def sleep_start(ctx, wake_at: Annotated[str, "when you will wake up, YOUR time, HH:MM (may be empty)"] = "") -> str:
    """Go to sleep. Afterwards you ignore small talk and answer important things sleepily."""
    if not ctx.cfg.get("behavior.sleep.enabled", True):
        return "Sleep is turned off (tuning) — do not go to sleep, carry on as usual."
    if not S.night_now(ctx):
        return "It is not night for you — too early to sleep. Do not say you are going to bed; carry on as usual."
    wake = S.go_sleep(ctx, wake_at)
    return f"Asleep until ~{S.hm(S.her_tz(ctx), wake)} your time"


@tool(access="owner")
async def sleep_end(ctx) -> str:
    """Wake up early (for example, woken up for something urgent)."""
    s = S.sleep_state(ctx.db)
    ctx.db.set("sleep", {**s, "asleep": False, "wakeAt": time.time(), "greeted": True})
    return "Awake"


@hook("flags")
def night_flag(ctx):
    h = S.hour_in(S.her_tz(ctx))
    return {"night_or_asleep"} if S.asleep(ctx.db) or h >= 23 or h < 5 else set()


DOZING_MIN = 5          # только легла: на «спокойной ночи» / «обнимаю» владельца ещё отвечает (а не игнор)


def dozing(ctx) -> bool:
    """Только легла посреди разговора с владельцем: уснула меньше DOZING_MIN назад и сама писала ему перед этим."""
    since = float(S.sleep_state(ctx.db).get("since") or 0)
    if time.time() - since >= DOZING_MIN * 60:
        return False
    rows = ctx.db.recent_messages(ctx.chat_id, 5, since=since - DOZING_MIN * 60)
    return any(r["direction"] == "out" for r in rows)


@hook("gate", order=50)
def sleep_gate(ctx, batch):
    if ctx.is_group or not S.asleep(ctx.db):
        return None
    if S.important_rx(ctx).search(ctx.text):
        ctx.report["gate_note"] = "😴 спит, но важное — ответит сонно"
        return None
    if not ctx.is_group and dozing(ctx):
        ctx.report["gate_note"] = "😴 засыпает — на последнее сообщение ещё ответит, сонно"
        return None
    missed = ctx.db.get("sleep:missed", {}) or {}
    missed.setdefault(str(ctx.chat_id), min(m.ts for m in batch) - 60)   # запас: время в базе — по приходу
    ctx.db.set("sleep:missed", missed)
    s = S.sleep_state(ctx.db)
    s["chatCount"] = s.get("chatCount", 0) + 1
    reply = None
    if s["chatCount"] >= int(ctx.cfg.get("behavior.sleep.groggyAfter", 3)) and not s.get("groggyUsed"):
        s["groggyUsed"] = True
        pool = canned(ctx, "сонная", "behavior.sleep.groggy", [])     # слова — только персоны; нет — молчит
        from core.chat.lang import chat_lang, detect
        lang = chat_lang(ctx)
        pool = [x for x in pool if detect(x, 3) in (lang, None)] or pool      # на языке чата, не «go away» по-русски
        reply = random.choice(pool) if pool else None
    ctx.db.set("sleep", s)
    return Gate(f"😴 Спит (подъём ~{S.hm(S.his_tz(ctx), s.get('wakeAt'))} по времени собеседника): болтовня заглушена", reply)


@hook("notes", order=20, guest=True)
def sleep_note(ctx, topic):
    if S.asleep(ctx.db):
        s = S.sleep_state(ctx.db)
        if dozing(ctx):
            return ("[You have just gone to bed and are falling asleep. Answer briefly and sleepily, your own way, no new "
                    "topics, and sleep — NO_REPLY after that.]")
        if ctx.is_foreign_chat:
            return "[YOU ARE ASLEEP.]"
        return (f"[YOU ARE ASLEEP since {S.hm(S.his_tz(ctx), s.get('since'))} (their time), you will wake up around "
                f"{S.hm(S.his_tz(ctx), s.get('wakeAt'))}.]")
    return None


def in_scene(ctx) -> bool:
    """Идёт сцена с владельцем (карточка сцены свежая и не «нет»): слова ремарок («ложусь на спину») — не прощание."""
    from core.chat import scene
    c = scene.card(ctx)
    return bool(c) and c.get("mode") != "нет"


@hook("outgoing", order=80)
def sleep_outgoing(ctx, text: str) -> str:
    if ctx.is_group:
        return text
    bye = goodbye_rx(ctx)
    if ctx.cfg.get("behavior.sleep.enabled", True) and S.night_now(ctx) and not S.asleep(ctx.db) and re.search(bye, text, re.I | re.M) \
            and not in_scene(ctx):
        S.go_sleep(ctx, auto=True)          # попрощалась, но забыла sleep_start
    h = S.hour_in(S.her_tz(ctx))
    if 5 <= h < 21 and DAY_GOODNIGHT.search(text):
        kept = "\n".join(l for l in text.split("\n") if not DAY_GOODNIGHT.search(l)).strip()
        ctx.db.event("suppressed", what="daytime-goodnight", text=text[:120])
        return kept
    return text


MISSED_MAX_H = 16      # ночные сообщения старше — уже не отвечает
MISSED_MAX_CHATS = 6
WAKE_DELAY = (20, 120)   # сек между чатами — не всем в одну секунду


def _group_batch(ctx, chat_id: int, ids: list[int]) -> list[Incoming]:
    """Сообщения в группе, где персону звали, пока спала (только они, не вся ночная болтовня)."""
    q = ",".join("?" * len(ids))
    rows = ctx.db.conn.execute(f"SELECT * FROM messages WHERE chat_id=? AND direction='in' AND tg_id IN ({q}) ORDER BY ts",
                               (chat_id, *ids)).fetchall()
    return [Incoming(chat_id=chat_id, sender_id=r["sender_id"] or 0, text=r["text"] or "", msg_id=r["tg_id"], ts=r["ts"],
                     reply_to=r["reply_to"], is_group=True, mentioned=True, chat_name=ctx.cfg.who(chat_id))
            for r in rows if time.time() - r["ts"] < MISSED_MAX_H * 3600][-10:]


def _batch(ctx, chat_id: int, since: float) -> list[Incoming]:
    rows = ctx.db.conn.execute(
        "SELECT * FROM messages WHERE chat_id=? AND direction='in' AND ts>=? ORDER BY ts, id", (chat_id, since - 1)).fetchall()
    if not rows:
        return []
    last_out = ctx.db.conn.execute("SELECT MAX(ts) FROM messages WHERE chat_id=? AND direction='out'", (chat_id,)).fetchone()[0] or 0
    if last_out > rows[-1]["ts"]:
        return []   # уже ответила (например, разбудили важным)
    out = []
    for r in rows[-20:]:
        media = []
        for d in json.loads(r["media"]) if r["media"] else []:
            media.append(Media(**{k: d.get(k) for k in ("kind", "path", "mime", "caption")}, meta=d.get("meta") or {}))
        out.append(Incoming(chat_id=chat_id, sender_id=r["sender_id"] or chat_id, text=r["text"] or "", msg_id=r["tg_id"],
                            ts=r["ts"], media=media, reply_to=r["reply_to"]))
    return out


@every("1m", name="wake_inbox")
async def wake_inbox(ctx):
    """Проснулась — читает личку, что пришла ночью, и отвечает (ночью эти сообщения персона не открывала)."""
    missed = ctx.db.get("sleep:missed", {}) or {}
    groups = ctx.db.get("sleep:missed_groups", {}) or {}
    if not (missed or groups) or S.asleep(ctx.db):
        return
    ctx.db.set("sleep:missed", {})
    ctx.db.set("sleep:missed_groups", {})
    owner = ctx.cfg.owner_id
    chats = sorted(missed.items(), key=lambda kv: (int(kv[0]) != owner, kv[1]))[:MISSED_MAX_CHATS]
    for cid, since in chats:
        cid = int(cid)
        if time.time() - since > MISSED_MAX_H * 3600 or ctx.engine.busy(cid):
            continue
        batch = _batch(ctx, cid, since)
        if not batch:
            continue
        if cid == owner:   # ответ владельцу и есть «доброе утро» — отдельного «только проснулась» не надо
            ctx.db.set("sleep", {**S.sleep_state(ctx.db), "greeted": True})
        ctx.db.set(f"sleep:woke:{cid}", since)
        ctx.db.event("wake_inbox", chat=cid, n=len(batch))
        await asyncio.sleep(random.uniform(*WAKE_DELAY))
        try:
            await ctx.engine.reply(batch)
        finally:
            ctx.db.delete(f"sleep:woke:{cid}")
    for gid, ids in list(groups.items())[:MISSED_MAX_CHATS]:
        gid = int(gid)
        batch = _group_batch(ctx, gid, [int(i) for i in ids])
        if not batch or ctx.engine.busy(gid):
            continue
        ctx.db.set(f"sleep:woke:{gid}", batch[0].ts)
        ctx.db.event("wake_inbox", chat=gid, n=len(batch))
        await asyncio.sleep(random.uniform(*WAKE_DELAY))
        try:
            await ctx.engine.reply(batch)
        finally:
            ctx.db.delete(f"sleep:woke:{gid}")


@hook("notes", order=21, guest=True)
def woke_note(ctx, topic):
    since = ctx.db.get(f"sleep:woke:{ctx.chat_id}")
    if not since:
        return None
    when = "" if ctx.is_foreign_chat else f" (since {S.hm(S.her_tz(ctx), since)} your time)"
    return (f"[You have just woken up. These messages came while you were asleep{when}, "
            "and you are only reading them now. Answer like someone who just saw them in the morning — you may say "
            "you just woke up, no report about your sleep. They wrote while you were asleep: it was you not answering, not "
            "them being silent — do not blame them for silence. Answer what they asked. If something is no longer "
            "relevant — react to that.]")


@hook("signals", order=20, guest=True)
def sleep_signal(ctx):
    """v2: спит / только что проснулась — факты."""
    if S.asleep(ctx.db):
        if ctx.is_foreign_chat:
            return "you are asleep"
        s = S.sleep_state(ctx.db)
        return f"you are asleep since {S.hm(S.his_tz(ctx), s.get('since'))}, you will wake up around {S.hm(S.his_tz(ctx), s.get('wakeAt'))}"
    since = ctx.db.get(f"sleep:woke:{ctx.chat_id}")
    if since:
        when = "" if ctx.is_foreign_chat else f" (since {S.hm(S.her_tz(ctx), since)})"
        return f"you have just woken up; these messages came while you were asleep{when}"
    return None
