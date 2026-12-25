"""Факты хода: то, что модель сама не помнит и потому выдумывает.

- что персона РЕАЛЬНО отправила в этот чат за сутки (фото, видео, стикеры, гифки, голосовые) — против «я тебе уже показывала»;
- кто что обещал за полтора дня (строки обоих со словами «завтра», «обещаю», «скину», «tomorrow», «i'll send»…);
- темы-якоря персоны (style.anchors: кот, барабаны, прозвища…), которые уже были в её последних сообщениях 3+ раза;
- отказ по кругу: персона уже 3+ раза сказала «нет / хватит / завтра» — дальше уступить или сменить тему, а не повторять.
Всё — пометки к ходу; ничего не отправляет и не пишет.
"""
from __future__ import annotations

import re
import time

from app.skills import hook
from app.timeutil import clock, day_label
from core.life import state as S

MEDIA = re.compile(r"^\[(фото|видео|стикер|гифка|голосовое|кружок|мем)[:\]]", re.I)
PROMISE = re.compile(r"\b(завтра|обещаю|обещала|обещал|скину|пришлю|покажу|потом кину|первым делом|"
                     r"tomorrow|promise[ds]?|i'?ll send|i'?ll show|first thing)\b", re.I)
REFUSE = re.compile(r"^\s*(нет|неа|не-а|не не|хватит|не сегодня|завтра|отстань|позже|потом|no|nope|stop|not tonight|"
                    r"tomorrow|later)\b|"
                    r"\b(хватит выпрашивать|не выпрашивай|не проси|закатай губу|размечтался|щас прям|ага щас|не дождёшься|"
                    r"не дождешься|не сдвинусь|не сейчас|не сегодня|не в (этот раз|пять утра|темноте)|"
                    r"(в обед|днём|днем|вечером|утром) (будет|пришлю|скину|кину)|не дам|не кину|не скину|не пришлю|"
                    r"stop asking|not now|not today)\b", re.I)
WINDOW_SENT = 24 * 3600
WINDOW_PROMISE = 36 * 3600


def _clip(t: str, n: int = 90) -> str:
    return " ".join((t or "").split())[:n]


def sent_media(ctx) -> list[str]:
    rows = ctx.db.conn.execute("SELECT ts, text FROM messages WHERE chat_id=? AND direction='out' AND ts>? ORDER BY ts",
                               (ctx.chat_id, time.time() - WINDOW_SENT)).fetchall()
    tz = ctx.their_tz
    return [f"{S.hm(tz, r['ts'])} {_clip(r['text'], 80)}" for r in rows if MEDIA.match(r["text"] or "")]


def promises(ctx) -> list[str]:
    rows = ctx.db.conn.execute("SELECT ts, direction, text FROM messages WHERE chat_id=? AND ts>? AND text NOT LIKE '[%' "
                               "ORDER BY ts", (ctx.chat_id, time.time() - WINDOW_PROMISE)).fetchall()
    tz = ctx.their_tz
    now = clock()                       # часы персоны со сдвигом переигровки, как at() для пустой метки
    out = [f"{day_label(tz, r['ts'], now)} {S.hm(tz, r['ts'])} {'you' if r['direction'] == 'out' else 'them'}: «{_clip(r['text'])}»"
           for r in rows if PROMISE.search(r["text"] or "")]
    return out[-5:]


def anchors_said(ctx, n: int = 40, limit: int = 3) -> list[str]:
    words = [w.lower() for w in ((ctx.cfg.get("style", {}) or {}).get("anchors") or []) if w]
    if not words:
        return []
    here = (" AND chat_id=?", (ctx.chat_id,)) if ctx.is_foreign_chat else ("", ())   # other chats' topics stay there
    rows = ctx.db.conn.execute("SELECT text FROM messages WHERE direction='out' AND text NOT LIKE '[%'" + here[0]
                               + " ORDER BY ts DESC LIMIT ?", (*here[1], n)).fetchall()
    text = " ".join((r["text"] or "").lower() for r in rows)
    toks = re.findall(r"[\w']+", text)

    def count(w: str) -> int:   # «кот» — кот/кота/котик, но не «который»: слово = якорь + не больше 3 букв окончания
        if " " in w:
            return text.count(w)
        return sum(1 for t in toks if t.startswith(w) and len(t) <= len(w) + 3)
    hit = [(w, count(w)) for w in words]
    return [f"{w} ({c}×)" for w, c in hit if c >= limit]


def refusals(ctx, n: int = 14) -> int:
    rows = ctx.db.recent_messages(ctx.chat_id, n)
    return sum(1 for r in rows if r["direction"] == "out" and REFUSE.search(r["text"] or ""))


@hook("notes", order=9, guest=True)
def turn_facts(ctx, topic):
    if ctx.service and not ctx.batch:
        return None
    out = []
    media = sent_media(ctx)
    out.append("[What you actually sent to this chat in the last 24 h (their time): "
               + ("; ".join(media[-6:]) if media else "NOTHING — no photos, videos or stickers")
               + ". Do not say \"I already showed / sent it\" if it is not on this list.]")
    if p := promises(ctx):
        out.append("[Who promised what (last day and a half): " + " / ".join(p)
                   + ". Remember your own promise and keep it, or say honestly it did not work out; do not mix up who "
                   "promised what to whom.]")
    if a := anchors_said(ctx):
        out.append(f"[You have already talked a lot about: {', '.join(a)} — do NOT bring these topics or words up now "
                   "unless the other person asks.]")
    if (k := refusals(ctx)) >= 3:
        out.append(f"[You have already said no {k} times in this conversation. Enough posing: either give in (if the "
                   "reason is gone) or briefly say the real reason and change the subject. Do not refuse once more.]")
    return "\n".join(out)
