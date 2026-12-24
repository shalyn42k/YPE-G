"""Занятость (работа, пары): болтовня копится, раз в 8–28 мин персона отвечает на всё сразу.
Сразу проходят: медиа, важное/просьбы, 15 мин после «срочно», ≥3 сообщений собеседника за 5 мин. Группы — не касается:
в группе она отвечает, а групповой ход отпускает придержанную личку (busy_release).
Придержанное записано в `held` (номер и время сообщения); сами сообщения лежат в таблице messages — «минутка» собирает из них
пачку и отвечает обычным ходом, как сон (wake_inbox). Занятость кончилась, а `held` не пуст — новое сообщение тоже придерживается."""
from __future__ import annotations

import json
import random
import time
from typing import Annotated

from app.channels.base import Incoming, Media
from app.engine import Gate
from app.skills import every, hook, tool
from app.text import REPLY_TAG
from core.debug import thoughts
from core.life import state as S


@tool(access="owner")
async def busy_set(ctx, minutes: Annotated[float, "how long you will be busy, min (0 — free again)"],
                   why: Annotated[str, "what keeps you busy, briefly"] = "stuff") -> str:
    """Set yourself busy (work, studies, errands): you answer in snatches — small talk piles up and every 10–30 minutes
    you answer it all at once; important things get through at once. Do not announce it as a system, just live."""
    m = max(0.0, min(720.0, float(minutes or 0)))
    b = S.busy_state(ctx.db)
    keep = {k: b[k] for k in ("pending", "nextReplyAt", "held") if b.get("pending") and b.get("held") and k in b}   # неотвеченное придержанное не теряется
    if not m:                                      # свободна: придержанное — сразу в «минутку»
        ctx.db.set("busy", {"until": 0, "why": b.get("why") or "stuff", **keep, "nextReplyAt": time.time()} if keep else {})
        return "ok, no longer busy"
    ctx.db.set("busy", {"pending": False, "nextReplyAt": 0, **keep, "until": time.time() + m * 60, "why": str(why)[:80]})
    return "ok"


@hook("incoming", order=20)
def track_urgent(ctx, msg):
    if not ctx.is_owner or ctx.is_group:
        return None
    if S.important_rx(ctx).search(msg.text or ""):
        ctx.db.set("busy:lastUrgent", time.time())
    times = [t for t in (ctx.db.get("busy:inbound", []) or []) if time.time() - t < 300] + [time.time()]
    ctx.db.set("busy:inbound", times[-10:])
    return None


@hook("gate", order=40)
def busy_gate(ctx, batch):
    if not ctx.is_owner or ctx.is_group or S.asleep(ctx.db) or _answering(ctx):
        return None                                  # служебный ответ после занятости (busy:answering) гейт не держит
    b = S.busy_state(ctx.db)
    busy_now = S.busy(ctx.db)
    if not busy_now and not (b.get("pending") and b.get("held")):
        return None
    leftover = not busy_now                          # занятость кончилась, придержанное ещё не отвечено — оно и это вместе
    has_media = any(m.media and m.media[0].kind != "sticker" for m in batch)
    important = bool(S.important_rx(ctx).search(ctx.text))
    urgent_window = time.time() - (ctx.db.get("busy:lastUrgent") or 0) < 15 * 60
    spammed = len([t for t in (ctx.db.get("busy:inbound", []) or []) if time.time() - t < 300]) >= 3
    why = None if leftover else ("фото/видео" if has_media else "важное/просьба/дело" if important
           else "после «срочно» 15 мин всё проходит" if urgent_window else "засыпал сообщениями" if spammed else None)
    if why and not b.get("held"):
        ctx.report["gate_note"] = f"🔓 Прошло сквозь занятость ({b.get('why')}): {why}"
        if b.get("pending"):
            ctx.db.set("busy", {**b, "pending": False, "nextReplyAt": 0})
        return None
    if why or leftover:          # придержанного нет в истории: это сообщение ждёт его, минутка сразу отвечает на всё одним ходом
        if why:
            ctx.report["gate_note"] = f"🔓 Прошло сквозь занятость ({b.get('why')}): {why} — вместе с придержанным"
        b.update(pending=True, nextReplyAt=time.time())
    elif not b.get("pending"):
        b.update(pending=True, nextReplyAt=time.time() + random.uniform(8, 28) * 60)
    known = {(h.get("id"), h.get("ts") if h.get("id") is None else None) for h in b.get("held") or []}
    new = [{"id": m.msg_id, "ts": m.ts} for m in batch if (m.msg_id, m.ts if m.msg_id is None else None) not in known]
    b["held"] = [*(b.get("held") or []), *new][-30:]
    ctx.db.set("busy", b)
    tz = S.his_tz(ctx)
    return Gate(f"⏸ Придержано занятостью («{b.get('why')}»): ответит в «минутку» ~{S.hm(tz, b['nextReplyAt'])}, "
                f"освободится ~{S.hm(tz, b.get('until'))}")


@hook("notes", order=25)
def busy_note(ctx, topic):
    if ctx.is_group or not ctx.is_owner:
        return None
    if S.busy(ctx.db):
        b = S.busy_state(ctx.db)
        return (f"[You are busy now: {b.get('why')}, until ~{S.hm(S.her_tz(ctx), b.get('until'))} your time. You answer "
                "in snatches, briefly. Do not say you are resting or lying around — you are busy; done earlier — first "
                "busy_set 0. In between things.]")
    return "[At work or in class — busy_set.]"


@hook("turn_done", order=50)
def busy_release(ctx, report):
    """Ход в группе, пока личка придержана: «минутка» наступает сразу (busy_pending ответит в течение минуты)."""
    if not ctx.is_group:
        return
    b = S.busy_state(ctx.db)
    if b.get("pending") and (b.get("nextReplyAt") or 0) > time.time():
        ctx.db.set("busy", {**b, "nextReplyAt": time.time()})


@hook("outgoing", order=5)
def busy_cut_quote(ctx, text: str) -> str:
    """Ход «ответ после занятости» цитирует только придержанное: метка на номер вне пачки срезается, текст уходит без
    цитаты. [[reply_to_current]] — последнее сообщение пачки, оно придержанное, не трогается. Метка разбирается позже
    (split_bubbles после фильтров), поэтому фильтр видит её в тексте."""
    if not text or ctx.is_group or not ctx.is_owner or not _answering(ctx):
        return text
    ids = set(ctx.db.get("busy:answering_ids") or [])
    return REPLY_TAG.sub(lambda m: m.group(0) if not m.group(1) or int(m.group(1)) in ids else "", text).lstrip()


def _answering(ctx) -> bool:
    """Метка стоит только на время хода «ответ после занятости»; оставшаяся от убитого процесса (старше 10 мин) не считается."""
    t = ctx.db.get("busy:answering")
    return isinstance(t, (int, float)) and time.time() - t < 600     # список номеров — метка прежней сборки, не считается


def _held_batch(ctx, held) -> list[Incoming]:
    """Пачка Incoming из таблицы messages по `held`: по номеру Telegram, а запись без номера (id None) — по времени."""
    chat = ctx.cfg.owner_id
    rows = {}
    for h in held:
        if h.get("id") is not None:
            r = ctx.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND direction='in' AND tg_id=? ORDER BY id DESC LIMIT 1",
                                    (chat, h["id"])).fetchone()
        else:
            r = ctx.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND direction='in' AND tg_id IS NULL "
                                    "AND ABS(ts-?)<0.001 ORDER BY id LIMIT 1", (chat, h.get("ts") or 0)).fetchone()
        if r:
            rows[r["id"]] = r
    out = []
    for r in sorted(rows.values(), key=lambda r: (r["ts"], r["id"]))[-20:]:
        media = [Media(**{k: d.get(k) for k in ("kind", "path", "mime", "caption")}, meta=d.get("meta") or {})
                 for d in (json.loads(r["media"]) if r["media"] else [])]
        out.append(Incoming(chat_id=chat, sender_id=r["sender_id"] or chat, text=r["text"] or "", msg_id=r["tg_id"],
                            ts=r["ts"], media=media, reply_to=r["reply_to"]))
    return out


@every("1m")
async def busy_pending(ctx):
    """Минутка: ответить на накопившееся (или персона освободилась) — только на придержанное (`held`)."""
    b = S.busy_state(ctx.db)
    if not b.get("pending"):
        return
    held = b.get("held") or []
    if not held:                                   # состояние старого образца: лучше промолчать, чем ответить на давнее второй раз
        ctx.db.set("busy", {**b, "pending": False, "nextReplyAt": 0, "held": []})
        return
    if S.asleep(ctx.db):                           # уснула — придержанное ждёт пробуждения
        return
    busy_now = S.busy(ctx.db)
    if busy_now and time.time() < (b.get("nextReplyAt") or 0):
        return
    if ctx.engine.busy(ctx.cfg.owner_id):
        return
    if not S.can_initiate(ctx, ctx.cfg.owner_id, "busy")[0]:
        return                                     # общий вход; для «busy» тихие часы, лимит, лестница и пауза не режут (state.INITIATE_SKIP)
    batch = _held_batch(ctx, held)
    ctx.db.set("busy", {**b, "pending": False, "nextReplyAt": 0, "held": []})
    if not batch:                                  # строки не нашлись: отвечать не на что
        return
    thoughts.decision(ctx, "busy", "write", "ответ на накопившееся")
    ctx.db.set("busy:answering", time.time())
    ctx.db.set("busy:answering_ids", [m.msg_id for m in batch if m.msg_id is not None])
    try:
        said = await ctx.engine.reply(batch)       # обычный ход: модель видит тексты и картинки, цитаты по номерам настоящие
    finally:
        ctx.db.delete("busy:answering")
        ctx.db.delete("busy:answering_ids")
    if said:
        S.record_initiate(ctx, ctx.cfg.owner_id, "busy")


@hook("signals", order=25)
def busy_signal(ctx):
    """v2: занятость — факт."""
    if not S.busy(ctx.db):
        return None
    b = S.busy_state(ctx.db)
    line = f"you are busy until {S.hm(S.her_tz(ctx), b.get('until'))}: {b.get('why') or 'stuff'}"
    if _answering(ctx) and not ctx.is_group:       # ход «после занятости»: пачка — то, что он писал, пока она была занята
        line += "; you have a minute now — answer the messages that came while you were busy, briefly"
    return line
