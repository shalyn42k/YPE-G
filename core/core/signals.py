"""Сигналы ядра для хода v2: только факты — что случилось и что выпало. Как на это реагировать,
решает шаг «подумать» по реакции.md персоны. Здесь нет слов персоны и нет указаний «как ответить».
Тексты — на английском; имена того, что делает собеседник (his_kind), — ключи разделов реакции.md, они как есть.

Восприятие (время, язык, что делает собеседник, как он пишет), факты (что персона отправила, обещания, повторы, отказы,
недосказанное) и кубики тюнинга (behavior.voice, behavior.share): «можно коротко», «можно мат», «можно стикер/фото/мем».
Сигналы плагинов и модулей «жизни» — в их собственных файлах (@hook("signals")).
"""
from __future__ import annotations

import random
import re
import time

from app.skills import hook
from core.chat import facts, timeline
from core.chat.lang import chat_lang, observe

# «пошлит» и «флиртует» — слова из words.md персоны (ctx.persona.words: dirty, flirt), в коде их нет
SAD = re.compile(r"устал|груст|плохо|хуёво|хуево|хреново|страшно|больниц|тяжело|плачу|бесит|заебал|не могу|одинок|болит|заболел|tired|sad|lonely|exhausted", re.I)
QUESTION = re.compile(r"\?|\b(что|чё|чо|как|почему|зачем|кто|где|когда|какой|сколько|what|why|how|who|where|when)\b", re.I)
PHOTO = re.compile(r"покажи|покажись|скинь|кинь фот|фотк|селфи|как выглядишь|во что одет|send (a )?pic|show me|selfie", re.I)


def his_kind(ctx) -> list[str]:
    """Что собеседник делает в этой пачке — по словам (подсказка для «подумать», решает персона сама)."""
    t = ctx.text or ""
    out = []
    for name, rx in (("пошлит / двусмысленность", ctx.persona.words("dirty")), ("флиртует", ctx.persona.words("flirt")),
                     ("жалуется / грустит", SAD), ("просит фото", PHOTO), ("спрашивает", QUESTION)):
        if rx and rx.search(t):
            out.append(name)
    if len(ctx.batch) >= 4:
        out.append(f"пишет пачкой ({len(ctx.batch)} messages in a row)")
    if t and len(t.strip()) <= 12 and not out:
        out.append("ответил коротко")
    return out


KIND_FLAG = {"пошлит / двусмысленность": "dirty", "флиртует": "flirt", "жалуется / грустит": "sad", "просит фото": "photo_ask",
             "спрашивает": "question", "ответил коротко": "short"}
SCENE_FLAG = {"ролевая": "scene_rp", "секстинг": "scene_sexting", "флирт": "flirt"}
PHASE_FLAG = {"пик": "scene_peak", "после": "scene_after"}


@hook("flags", order=5)
def situation_flags(ctx):
    """Что сейчас происходит — флагами для правил по ситуации (правила/*.md, when: <флаг>): язык чата, что делает
    собеседник, идёт ли сцена и в какой фазе. Так персона держит в промпте только нужное сейчас, а не всё сразу."""
    if ctx.batch:
        observe(ctx)                              # язык — по новым сообщениям собеседника: флаги считаются раньше «восприятия»
    out = {f"lang_{chat_lang(ctx)}"}
    if ctx.batch:
        for k in his_kind(ctx):
            out.add(KIND_FLAG.get(k, "batch" if k.startswith("пишет пачкой") else ""))
    from core.chat.scene import card
    c = card(ctx) if not ctx.is_foreign_chat else {}             # the scene card is the owner's private chat
    if c.get("mode") in SCENE_FLAG:
        out.add(SCENE_FLAG[c["mode"]])
        if c["mode"] != "флирт":
            out |= {"scene", PHASE_FLAG.get(c.get("phase"), "")}
    return out - {""}


@hook("signals", order=1, guest=True)
def perception(ctx):
    observe(ctx)
    f = timeline.facts(ctx)
    out = [f"time: theirs {f['now_theirs']}, yours {f['now_mine']}", timeline.line(f), f"chat language: {chat_lang(ctx)}"]
    if ctx.batch:
        k = his_kind(ctx)
        out.append("the other person: " + (", ".join(k) if k else "just chatting"))
        if st := their_style(ctx):
            out.append(st)
    return out


EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def their_style(ctx, n: int = 12) -> str | None:
    """Как пишет этот человек — по его последним сообщениям здесь: длина, строчные, точки, эмодзи, скобки. Только факт:
    подстраиваться или писать по-своему — раздел реакции.md персоны (нет раздела — она сама решает)."""
    rows = [r for r in ctx.db.recent_messages(ctx.chat_id, limit=4 * n) if r["direction"] == "in"
            and (not ctx.is_group or r["sender_id"] == ctx.user_id) and (r["text"] or "").strip()
            and not r["text"].startswith("[")][-n:]
    if len(rows) < 4:
        return None
    texts = [r["text"].strip() for r in rows]
    avg = sum(map(len, texts)) / len(texts)
    out = [f"messages of ≈{round(avg)} characters" + (" (short)" if avg < 25 else " (long)" if avg > 120 else "")]
    letters = [t for t in texts if t[0].isalpha()]
    if letters and sum(t[0].islower() for t in letters) >= 0.8 * len(letters):
        out.append("starts in lowercase")
    if sum(t[-1] not in ".!?…" for t in texts) >= 0.8 * len(texts):
        out.append("no punctuation at the end")
    k = sum(bool(EMOJI.search(t)) for t in texts) / len(texts)
    out.append("emoji often" if k >= 0.5 else "emoji rarely" if k > 0.1 else "no emoji")
    if sum(")" in t and "(" not in t for t in texts) >= 0.3 * len(texts):
        out.append("smiles with brackets ))")
    return "how they write: " + ", ".join(out)


@hook("signals", order=5, guest=True)
def turn_facts(ctx):
    out = []
    media = facts.sent_media(ctx)
    out.append("you sent here in the last 24 h: " + ("; ".join(media[-6:]) if media else "nothing — no photos, no stickers"))
    if p := facts.promises(ctx):
        out.append("promises: " + " / ".join(p))
    if a := facts.anchors_said(ctx):
        out.append("already used many times: " + ", ".join(a))
    if (k := facts.refusals(ctx)) >= 3:
        out.append(f"you have said no {k} times in a row")
    from core.chat.notes import recent_mine
    if mine := recent_mine(ctx, hours=2, limit=6):
        out.append("you just wrote: " + " / ".join(f"«{t}»" for t in mine))
    u = ctx.db.get(f"unsaid:{ctx.chat_id}")
    if u and time.time() - u.get("ts", 0) < 20 * 60:
        out.append("you did not finish saying: «" + " / ".join(u.get("parts") or [u.get("text", "")])[:300] + "»")
    return out


@hook("signals", order=40, guest=True)
def dice(ctx):
    """Кубики тюнинга: что МОЖНО в этот раз (числа — из persona.json, слова — из md персоны)."""
    if not ctx.batch:
        return None
    v = ctx.cfg.get("behavior.voice") or {}
    can = []
    if random.random() < float(v.get("tinyReply", 0)):
        can.append("a very short reply (1–3 words)")
    if random.random() < float(v.get("mat", 0)):
        can.append("swearing out of emotion")
    on = ctx.engine.reg.is_on                              # выключенный набор — его «можно» не выпадает
    r = random.random()
    if r < 0.12:
        can.append("an emoji reaction instead of a reply")
    elif r < 0.30 and on("core.chat.stickers"):
        can.append("a sticker (instead of text or with a couple of words)")
    elif r < 0.35 and on("core.chat.stickers"):
        can.append("a gif")
    if not ctx.is_foreign_chat:
        from core.chat.notes import on_topic_me, on_topic_meme
        if on("core.chat.gallery") and (me := on_topic_me(ctx, ctx.text)):
            can.append(f"a photo of yourself: «{me}»")
        if on("core.chat.memes") and (meme := on_topic_meme(ctx, ctx.text)):
            can.append(f"a meme: {meme}")
    ctx.dice("можно: " + (", ".join(can) if can else "только текст"))
    return "allowed this time: " + (", ".join(can) if can else "text only")
