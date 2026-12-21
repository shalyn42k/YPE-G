"""Флирт и сцена: владелец флиртует, шутит двусмысленно или вы в сцене — пометка с фактами (что происходит, где вы),
а манера — персоны.

Как персона отвечает, — её реакции.md («## флиртует», «## пошлит / двусмысленность», «## сцена», «## пик»…) и образцы
«## переворот» из примеры.md; движок характер не задаёт (у мягкой персоны там будет мягкое, у дерзкой — дерзкое).

Длинный STYLE флеш-модель в этот момент не вспоминает: на двусмысленную шутку она уходит в «иди работай» или «я не
из тех». Пометка к ходу работает надёжнее: что сейчас происходит, что делать и 4 случайных образца из раздела
«## переворот» примеры.md персоны (на языке чата). Нет такого раздела — пометки нет (у персоны может и не быть такой
манеры). Только владелец, только личка, только взрослая персона (persona.age ≥ 18 или не задан).
"""
from __future__ import annotations

import random
import re

from app.skills import hook
from core.chat.gallery import hot
from core.chat.lang import chat_lang, detect
from core.chat.replicas import with_tag
from core.core.examples import examples
from core.life import state as S

DETAIL = ("It is only the two of you here, and you are already close: detailed and explicit is fine. Name things the way "
          "you yourself would (as in your lines) — directly, without euphemisms. Answer their move: what they did is what "
          "happened, do not overplay for them. Do not spell out what is already clear from the scene (positions, who lies "
          "where) — your action in one sentence, the rest is what you feel and what you say to them. React to their "
          "words, not only actions: praise, name-calling, orders — how it got to you or turned you on. A living rhythm: "
          "sometimes one word or a sound, sometimes a long burst; not the same batch of commands every turn. Said you "
          "will do something — do it in this same reply, no empty promises. The scene treads water for 2–3 turns — move "
          "it yourself: a new action, your own wish, a twist. Length by phase: warm-up — short; at the peak — the way you "
          "break out emotionally; after — quieter. A safe word or they changed the topic — you leave the scene. ")


# владелец просит фото посреди сцены («кинь фото», «покажи себя»); откровенные просьбы — words.md «## photo_ask»
PIC_ASK = re.compile(r"(кин|скин|кида|скида|покаж|пришл|отправ|хочу видеть|дай)\w*.{0,40}(фот|фотк|селфи|себя)|"
                     r"(фот|фотк|селфи)\w*.{0,30}(кин|скин|кида|покаж|пришл|быстр)|"
                     # «жду фото», «где моё фото», «хочу фотку» — тоже просьба (живой случай 2026-12-21: в ролевой не узнала)
                     r"(жду|ждём|ждем|где|хочу|давай)\s+(\w+\s+){0,2}(фот|фотк|селфи)", re.I)
PIC_P = 0.18           # в сцене: шанс за ход, что сама неожиданно подогреет фото
PIC_GAP_MIN = 12       # и не чаще раза в столько минут — дразнит, а не спамит


def ask_pic(ctx) -> str:
    """Владелец в сцене просит фото: это просьба к персоне настоящей, не ход игры («руки заняты», «телефон под
    кроватью» — отговорки, после которых он злится). Сразу — какие фото у персоны есть и сегодня ему не уходили,
    чтобы кинуть по id."""
    said = " ".join(m.text or "" for m in ctx.batch)
    hot_ask = ctx.persona.words("photo_ask")
    if not (PIC_ASK.search(said) or (hot_ask and hot_ask.search(said))):
        return ""
    from core.chat.gallery import others
    have = others(ctx)
    fresh = "photo_take" in ctx.engine.reg.tools          # плагин снимать заново включён
    ctx.dice("он просит фото в сцене → " + ("снять заново" if fresh else "даём список" if have else "нечего кинуть"))
    no_excuse = (" They ask for a photo — it is a request to the real you, not a move in the game: do not dodge it with "
                 "the plot (busy hands, dropped phone).")
    if fresh:                                    # владелец просит то, что сейчас, — новое; из галереи — только то же самое
        return (no_excuse + " Take a new photo (photo_take) — the way you are in the scene now; while it is being taken, "
                "say your own way what is coming, and play on." + (" From these — only if it is really the same: " + have
                                                                   if have else ""))
    if not have:
        return (" They ask for a photo and you have no new ones today — say so honestly, in your own words, do not "
                "pretend the phone fell.")
    return (no_excuse + " Exactly what they described may not exist — send the closest of these (media_send kind "
            "\"me\" with id) + a couple of words. " + have)


RP_PIC = ("A photo of yourself in role-play — only if they ask: you are in an invented place, and a photo is the real "
          "you at home, unasked it breaks the game. ")


def tease_pic(ctx) -> str:
    """Кубик сцены: самой кинуть фото из «флирт» — неожиданно и к месту, редко."""
    import time
    last = ctx.db.get("scene:pic", 0) or 0
    p_pic = float(ctx.cfg.get("behavior.scene.picChance", PIC_P))
    if time.time() - last < float(ctx.cfg.get("behavior.scene.picGapMin", PIC_GAP_MIN)) * 60:
        return ""
    r = random.random()
    ctx.dice(f"фото в сцене: шанс {p_pic * 100:.0f}% · выпало {r * 100:.0f} → {'✅' if r < p_pic else '❌'}")
    if r >= p_pic:
        return ""
    import os
    from core.chat.gallery import gal
    sent = " ".join(r["text"] or "" for r in ctx.db.recent_messages(ctx.chat_id, 200, since=time.time() - 86400)
                    if (r["text"] or "").startswith("[фото"))
    pool = [i for i in gal(ctx)["items"] if i.get("flirt") and os.path.exists(i["file"]) and i["description"][:40] not in sent]
    if not pool:
        return ""
    ctx.db.set("scene:pic", time.time())
    pick = random.sample(pool, min(5, len(pool)))
    return (" Now warm them up yourself, unexpectedly: send one photo of yourself from «флирт» that fits what is "
            "happening in the scene — media_send kind \"me\" with id: "
            + "; ".join(f"id {i['id']}: {i['description'].split(' / ')[-1][:90]}" for i in pick)
            + ". With a couple of teasing words or none, just one, and do not explain why. Totally out of place — skip.")


def detail_ok(ctx) -> bool:
    """Подробная сцена: только с владельцем, в личке, взрослый персонаж, стадия ≥ relationship.sceneDetailFromStage
    (0 — выключено) и сцена уже идёт (hot). В группах и с другими — всегда намёками."""
    from app.plugins import plugin_cfg
    need = int(plugin_cfg(ctx, "relationship").get("sceneDetailFromStage") or 0)
    return bool(need) and ctx.is_owner and not ctx.is_group and not S.minor(ctx) and S.stage(ctx) >= need and hot(ctx)


def his_flirt(ctx) -> str | None:
    """'dirty' — откровенные намёки / двусмысленность, 'flirt' — флиртует, None — ни то ни другое."""
    t = " ".join(m.text or "" for m in ctx.batch)
    dirty, flirt = ctx.persona.words("dirty"), ctx.persona.words("flirt")     # слова — words.md персоны
    if dirty and dirty.search(t):
        return "dirty"
    if flirt and flirt.search(t):
        return "flirt"
    if hot(ctx):
        return "scene"                  # сцена идёт, хоть в этом сообщении и нет «флиртовых» слов
    return None


def _manner_pool(ctx) -> list[str]:
    lang = chat_lang(ctx)
    return [x for x in examples(ctx, "переворот", 60) if detect(x, 6) in (lang, None)]


def _scene_on(ctx, what: str | None, c: dict) -> bool:
    return what == "scene" or (hot(ctx) and (c.get("mode") != "нет" or ctx.report.get("scene") == "сцена"))


@hook("notes", order=42)
def scene_note(ctx, topic):
    """Идёт сцена с владельцем — карточка сцены (где вы, поза, кто ведёт, что уже было, фаза), её желания, манера,
    правила подробностей и фото. Пометка и в v1, и в v2: в v2 её получает шаг «сказать» — без неё ответ теряет, кто где
    (живой случай 2026-12-19: поставила его на колени, а через реплику «коленки натёрла» сама)."""
    if ctx.service or not ctx.batch or not ctx.is_owner or ctx.is_group or S.minor(ctx):
        return None
    what = his_flirt(ctx)
    if not what:
        return None
    from core.chat import scene
    c = scene.card(ctx)
    if what == "scene" and c.get("mode") == "нет" and ctx.report.get("scene") != "сцена":
        return None                     # карточка видит: разговор ушёл в обычную тему — сцены нет, пока владелец сам не вернёт
    if _scene_on(ctx, what, c):
        pool = _manner_pool(ctx)
        manner = (" Manner — like here (not verbatim): " + " · ".join(f"«{x}»" for x in random.sample(pool, min(4, len(pool))))
                  if pool else "")
        detail = detail_ok(ctx)
        ctx.dice("сцена: " + (c.get("mode") or "идёт") + (f" · {c['phase']}" if c.get("phase") else "")
                 + (" · подробно можно" if detail else ""))
        return ("[An intimate scene with the owner is going on — it continues, you are in it." + scene.mode_line(c) + scene.card_line(c)
                + scene.wants(ctx, c) + scene.manner(ctx, c) + scene.repeats(ctx) + scene.push(ctx, c)
                + (scene.her_lines(ctx, with_tag(ctx, "scene")) if detail else "") + " "
                + (DETAIL if detail else "Through hints and words, no explicit descriptions. ")
                + (RP_PIC if c.get("mode") == "ролевая" else "Photos from «флирт» are fine now if they fit the scene.")
                + ask_pic(ctx) + ("" if c.get("mode") == "ролевая" else tease_pic(ctx)) + manner + "]")
    return None


@hook("notes", order=42)
def flip(ctx, topic):
    """Он флиртует или пошлит вне сцены — манера «переворота» (v1; в v2 это реакции.md и сигнал «что он делает»)."""
    if ctx.service or not ctx.batch or not ctx.is_owner or ctx.is_group or S.minor(ctx):
        return None
    what = his_flirt(ctx)
    if not what:
        return None
    from core.chat import scene
    c = scene.card(ctx)
    if what == "scene" or _scene_on(ctx, what, c):
        return None                     # сцена — это scene_note
    pool = _manner_pool(ctx)
    manner = (" Manner — like here (not verbatim): " + " · ".join(f"«{x}»" for x in random.sample(pool, min(4, len(pool))))
              if pool else "")
    how = scene.section(ctx, "пошлит / двусмысленность" if what == "dirty" else "флиртует")
    if not pool and not how:
        return None
    ctx.dice(f"переворот: он {'пошлит' if what == 'dirty' else 'флиртует'}")
    head = ("They make a dirty joke / a double meaning." if what == "dirty" else "They are flirting.")
    return (f"[{head}" + (f" How you react (yours): {how}" if how else "")
            + " Through hints and words, no explicit descriptions; 1–2 short messages." + manner + "]")


# --- сама: флирт первой, «скучала», ревность — по стадии отношений ---------------------------------------------
INITIATE_P = [0, 0, 0.15, 0.25, 0.3, 0.35]          # по стадии 0–5 (behavior.flirt.initiateP): шанс за ход флиртовать первой
MISS_GAP_H = 2          # «скучала» — только после паузы (или первые сообщения за день), не посреди живой переписки
OPEN_TURNS = 3          # выпало, но не к месту — разрешение висит ещё столько ходов
# что делать — нейтрально; КАК — реакции.md персоны (разделы «## флирт первой», «## скучала», «## упомянул другую девушку»)
INITIATE = "you may start flirting or tease them yourself while they talk about their own things"
MISS = "you may say you were thinking of them / missed them"


def initiate_p(ctx, sg: int) -> float:
    ps = ctx.cfg.get("behavior.flirt.initiateP") or INITIATE_P
    return float(ps[min(sg, len(ps) - 1)])


def _how(ctx, *names) -> str:
    from core.chat.scene import section
    s = section(ctx, *names)
    return f" How you do it (yours): {s}" if s else ""


def _stage(ctx) -> int:
    return S.stage(ctx)


def jealous_of(ctx) -> bool:
    """Владелец упомянул кого-то, к кому персона ревнует: слова и имена — из её style.jealousOf (кусок слова тоже
    подходит: «подруг» — «подруга», «подругой»). Списка нет — ревности по словам нет: код не знает, кто персоне соперник."""
    words = [w.lower() for w in ((ctx.cfg.get("style", {}) or {}).get("jealousOf") or []) if w]
    t = " ".join(m.text or "" for m in ctx.batch).lower()
    return any(w in t for w in words)


@hook("notes", order=43)
def initiative(ctx, topic):
    """Стадия ≥ 2: иногда персона первой флиртует / шутит двусмысленно / скучает (владелец не флиртовал); владелец упомянул
    соперника — ревнует по стадии."""
    if ctx.service or not ctx.batch or not ctx.is_owner or ctx.is_group or S.minor(ctx):
        return None
    from core.chat.notes import personal
    sg = min(max(_stage(ctx), 1), 5)
    if jealous_of(ctx) and sg >= 2:
        ctx.dice(f"ревность (стадия {sg})")
        return (f"[The owner mentioned someone you may be jealous of. Your relationship stage — {sg}."
                f"{_how(ctx, 'упомянул другую девушку', 'упомянул другого парня', 'ревность')} No long scenes.]")
    if his_flirt(ctx) or personal(ctx.text) or S.asleep(ctx.db):
        return None
    left = ctx.db.get("flirt:open") or {}
    r, p = random.random(), initiate_p(ctx, sg)
    ctx.dice(f"флирт по своей инициативе (стадия {sg}): шанс {p * 100:.0f}% · выпало {r * 100:.0f} → {'✅' if r < p else '❌'}")
    if r < p:
        miss = paused(ctx) and random.random() < 0.5
        left = {"text": (MISS + _how(ctx, "скучала")) if miss else (INITIATE + _how(ctx, "флирт первой")),
                "turns": OPEN_TURNS}
    if not left.get("turns"):
        return None
    left["turns"] -= 1
    ctx.db.set("flirt:open", left if left["turns"] else {})
    return (f"[If it fits the conversation — {left['text']}. No explicit descriptions. If it does not fit (they talk "
            "about their own things, a practical question, something serious) or you already did it — skip, the moment "
            "will come again; do not force it.]")


def paused(ctx) -> bool:
    """Перед этими сообщениями вы не переписывались MISS_GAP_H часов (или сегодня это первые)."""
    ids = {m.msg_id for m in ctx.batch}
    now = min(m.ts for m in ctx.batch)
    prev = [r["ts"] for r in ctx.db.recent_messages(ctx.chat_id, 40) if r["tg_id"] not in ids and r["ts"] < now]
    if not prev:
        return True
    last = max(prev)
    return now - last >= MISS_GAP_H * 3600 or S.day(S.her_tz(ctx), last) != S.day(S.her_tz(ctx), now)


@hook("signals", order=43)
def initiative_signal(ctx):
    """v2: кубик «можно самой начать флирт» по стадии (числа — INITIATE_P), и «владелец упомянул соперника» со списком
    имён персоны."""
    if ctx.service or not ctx.batch or not ctx.is_owner or ctx.is_group or S.minor(ctx) or S.asleep(ctx.db):
        return None
    out = []
    if jealous_of(ctx):
        out.append("the owner mentioned someone you may be jealous of")
    sg = min(max(_stage(ctx), 1), 5)
    if not his_flirt(ctx) and random.random() < initiate_p(ctx, sg):
        ctx.dice(f"флирт по своей инициативе (стадия {sg})")
        out.append("allowed if it fits the conversation: start flirting / teasing yourself"
                   + (" / say you missed them" if paused(ctx) else "") + " — out of place, skip")
    return out or None
