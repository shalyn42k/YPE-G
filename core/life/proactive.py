"""Пишет первой. Кубик бросает код (модели плохо умеют в случайность), что писать и стоит ли — решает персона (может NO_REPLY).

p = случайная половина + половина по активности владельца в этот час (×0…3) + «вспомнила о нём» через 1.5–6 ч после
разговора; настроение дня (тихий/так себе/обычный/болтливый); ≤ maxPerDay, интервал ≥ minGapMin; тихие часы по времени
ПЕРСОНЫ; не пишет, если спит/занята. Владелец не отвечает — пишет снова, но всё реже: после N сообщений персоны без
ответа (её ответ на его сообщение — не в счёт) ждёт ignored.afterH × growth^(N−1) ч (не больше maxH, ±20%), после max
без ответа — молчит до его ответа.
После сна — «только проснулась».
Владелец зашёл в сеть, а вы давно не общались (≥ onlineQuietMin) — отдельный бросок onlineChance, раз за его заход.
Долгая тишина: шанс на слот растёт от silenceStartH до 100% к silenceFullH часам (тихие часы и сон всё равно молчат).
Проверка раз в минуту; обычный бросок — раз в 15 мин, бросок «в сети» — сразу, как владелец зашёл.
Конфиг behavior.proactive: avgPerDay, maxPerDay, minGapMin, reasons[], onlineChance (0.35), onlineQuietMin (60),
silenceStartH (8), silenceFullH (20), ignored {afterH 6, growth 1.5, maxH 24, max 8}.
"""
from __future__ import annotations

import random
import re
import time

from app.skills import every
from core.chat.voice import manner as voice_manner
from core.debug import thoughts
from core.life import state as S

# писать первой не только текстом (behavior.proactive.media: доли — мем / своё фото / голосовое)
MEDIA = {"meme": 0.2, "me": 0.15, "voice": 0.1}


def pick_format(ctx) -> tuple[str, str]:
    """Чем начать: текст, мем из коллекции, своё фото или голосовое. → (название, указание модели или "")."""
    cfg = {**MEDIA, **(ctx.cfg.get("behavior.proactive.media") or {})}
    have_meme = bool(ctx.db.conn.execute("SELECT 1 FROM pics WHERE status='ok' AND is_meme=1 AND id NOT IN "
                                         "(SELECT pic_id FROM pic_sent WHERE chat_id=?) LIMIT 1", (ctx.chat_id,)).fetchone())
    have_me = any(i.get("kind") == "me" for i in (ctx.db.get("gallery", {}) or {}).get("items", []))
    r, acc = random.random(), 0.0
    for name, ok, how in (
        ("мем", have_meme, "Start with a MEME from your collection (media_send kind \"meme\", query — what is funny now or "
                           "fits the occasion) — no words or a couple of your own. Do not announce it."),
        ("своё фото", have_me, "Start with a photo or video OF YOURSELF (media_send kind \"me\", query by the occasion/mood: "
                               "tea, at work, an outfit, bored) + a couple of words or none. Do not announce it."),
        ("голосовое", bool(ctx.cfg.get("voice.ttsUrl")), "Start with a VOICE MESSAGE (voice_send, mood to match) — as if "
                            "out loud. After the voice message add nothing (NO_REPLY)."),
    ):
        acc += float(cfg.get({"мем": "meme", "своё фото": "me", "голосовое": "voice"}[name], 0))
        if r < acc:
            if ok and name == "голосовое" and (m := voice_manner(ctx)):
                how += "\n" + m
            return (name, how) if ok else ("текст", "")
    return "текст", ""


DAY_MOODS = [(20, 0.0, "тихий день"), (25, 0.6, "так себе"), (40, 1.0, "обычный"), (15, 1.8, "болтливый")]
DEFAULT_REASONS = [
    "you are bored", "just ask how their day is going", "tell a small thing from your day (within the facts about yourself, "
    "check your day plan)", "just ask where they are", "a friendly joke at them, no flirting",
    "you saw something funny and want to tell",
    "send a photo of yourself from the gallery (media_send kind \"me\") and a couple of words",
    "send something they sent you before (media_send kind \"other\") — to recall it",
    "just a sticker (sticker_send) and a couple of words",
    "send them a funny meme from your collection (media_send kind \"meme\", query — about what; no extra words)",
]
MISS = ["", "you have not talked for a while — you miss them a little, as a friend, without saying it outright",
        "you miss them and do not really hide it",
        "you miss them, you feel their absence, and you say so more directly",
        "you miss them as your own person"]          # как именно — реакции.md персоны «## скучала»
MISS_P = [0, 0.15, 0.3, 0.4, 0.5]
FLIRT_P = [0, 0.2, 0.3, 0.35, 0.4]   # стадия 1 — без флирта; дальше — чаще и смелее
IDEA_P = 0.5                          # флирт первой со стадии 3: каждый второй — идея персоны из близость.md (≤ раз в 20 ч)
IGNORED = {"afterH": 6, "growth": 1.5, "maxH": 24, "max": 8}


def ignored_wait(cfg: dict, n: int, her_last: float) -> float | None:
    """n пачек персоны без ответа владельца → сколько часов ждать после её последнего сообщения (None — хватит, ждёт
    ответа). Каждый раз дольше; разброс ±20% (свой для каждого сообщения, а не новый на каждой проверке)."""
    ign = {**IGNORED, **(cfg.get("ignored") or {})}
    if n >= ign["max"]:
        return None
    base = min(float(ign["maxH"]), float(ign["afterH"]) * float(ign["growth"]) ** max(0, n - 1))
    return base * random.Random(int(her_last)).uniform(0.8, 1.2)


def stage(ctx) -> int:
    return S.stage(ctx)


def silence_chance(hours: float, start: float, full: float) -> float:
    """Чем дольше вы молчите, тем вероятнее персона напишет: 0 до start часов, линейно до 100% к full."""
    if hours <= start:
        return 0.0
    return min(1.0, (hours - start) / max(0.1, full - start))


@every("1m")
async def proactive(ctx):
    cfg = ctx.cfg.get("behavior.proactive") or {}
    avg, max_day, gap = cfg.get("avgPerDay", 5.5), cfg.get("maxPerDay", 8), cfg.get("minGapMin", 45)
    qa, qb = ctx.cfg.get("behavior.quietHours") or [3, 7]
    slots = (24 - (qb - qa)) * 4
    owner = ctx.cfg.owner_id
    today = S.day(S.his_tz(ctx))
    st = ctx.db.get("proactive", {}) or {}
    if st.get("day") != today:
        w, k, name = random.choices(DAY_MOODS, weights=[m[0] for m in DAY_MOODS])[0]
        st = {"day": today, "mood": name, "k": k, "why": "", "shifts": [], "sent": 0, "last": st.get("last", 0), "afterTalkFor": st.get("afterTalkFor"),
              "onlineFor": st.get("onlineFor")}
    save = lambda: ctx.db.set("proactive", st)

    # раз в минуту — только «владелец зашёл в сеть»; всё остальное — раз в 15-минутный слот
    slot = int(time.time() // 900)
    new_slot = st.get("slot") != slot
    on_since = ctx.channel.online_since(owner)
    view = S.owner_view(ctx, 60)
    talk = [r["ts"] for r in view[-5:]]
    quiet_min = (time.time() - max(talk)) / 60 if talk else 1e9
    unans = S.her_unanswered(view)
    her_last = max((r["ts"] for r in view if r["direction"] == "out"), default=0)
    his_last = max((r["ts"] for r in view if r["direction"] == "in"), default=0)
    # «написала первой» после сообщения владельца — тоже без ответа, хоть и идёт первой пачкой. Но только если это
    # сообщение персоны правда есть в переписке: стёрли (/restart, чистка базы) или не ушло — метка не держит часами
    if st.get("last", 0) > his_last and her_last >= st["last"] - 60:
        unans = max(unans, 1)
    online_now = bool(on_since) and 60 <= time.time() - on_since <= 15 * 60 \
        and st.get("onlineFor") != int(on_since) and quiet_min >= cfg.get("onlineQuietMin", 60)
    if not (new_slot or online_now):
        return
    st["slot"] = slot
    if online_now:
        st["onlineFor"] = int(on_since)   # один бросок за заход владельца

    # сон: спит — молчит; проснулась — «только проснулась» (50% на слот, в течение 6 ч)
    sl = S.sleep_state(ctx.db)
    if S.asleep(ctx.db):
        thoughts.decision(ctx, "proactive", "skip", "спит")
        return save()
    wake_up = False
    if sl.get("asleep") and time.time() >= (sl.get("wakeAt") or 0) and not sl.get("greeted"):
        fresh = time.time() - sl["wakeAt"] < 6 * 3600
        wake_up = new_slot and fresh and random.random() < 0.5
        if wake_up or not fresh:
            ctx.db.set("sleep", {**sl, "asleep": False, "greeted": True})

    a = ctx.db.get("activity", {}) or {}
    hours = a.get("hours") or []
    mean = sum(hours) / 24 if hours else 0
    hh = S.hour_in(S.his_tz(ctx))
    hour_w = min(3.0, hours[hh] / mean) if mean > 0 else 1.0
    since_him = (time.time() - a["last"]) / 3600 if a.get("last") else 99
    after_talk = 1.5 <= since_him <= 6 and st.get("afterTalkFor") != a.get("last")
    p_rand = avg / 2 / slots * st["k"]
    p_act = avg / 2 / slots * st["k"] * hour_w
    p_after = 0.12 * max(0.3, st["k"]) if after_talk else 0
    sil_h = quiet_min / 60
    if unans:    # владелец не отвечает: тишина считается от ЕГО последнего сообщения — «ну ты где» персоны не обнуляет ожидание
        sil_h = (time.time() - his_last) / 3600 if his_last else 99
    p_sil = silence_chance(sil_h, cfg.get("silenceStartH", 8), cfg.get("silenceFullH", 20)) if new_slot else 0.0
    p_on = cfg.get("onlineChance", 0.35) * max(0.3, st["k"]) if online_now else 0.0
    if not new_slot:     # внеочередная проверка — только «владелец зашёл в сеть»
        p_rand = p_act = p_after = 0.0
    p = max(min(0.6, p_rand + p_act + p_after + p_on), p_sil)
    why = f"случайно {p_rand * 100:.1f}% + его час {hh}:00 (×{hour_w:.1f}) {p_act * 100:.1f}%" + \
          (f" + он пропал {since_him:.1f} ч назад {p_after * 100:.0f}%" if p_after else "") + \
          (f" + он зашёл в сеть {p_on * 100:.0f}%" if p_on else "") + \
          (f"; тишина {sil_h:.1f} ч → не меньше {p_sil * 100:.0f}%" if p_sil else "")

    # всё, что запрещает писать, — ДО броска: иначе в «мозге» «✅ да», а персона молчит
    from core.life import grudge
    sore = grudge.owner_dm_reason(ctx) if unans or her_last > his_last else None   # владелец игнорит персону, а в группе пишет
    if sore and new_slot:
        p = max(p, float(grudge.cfg(ctx)["dmChance"]))
        why += "; он игнорит, а в группе пишет"
    if S.busy(ctx.db):
        thoughts.decision(ctx, "proactive", "skip", "занято")
        return save()
    from core.chat import flood
    cap = int(ctx.cfg.get("behavior.maxUnanswered", flood.DEFAULT) or 0)
    if cap and flood.unanswered(ctx) >= cap:          # тот же лимит, что срежет отправку, — до модели, а не после
        thoughts.decision(ctx, "proactive", "skip", f"уже {cap} сообщений подряд без ответа — ждёт ответа")
        return save()
    if unans and not (wake_up and unans == 1):        # обида только поднимает шанс, лестницу «без ответа» не снимает
        wait = ignored_wait(cfg, unans, her_last)
        if wait is None:
            thoughts.decision(ctx, "proactive", "skip", f"уже {unans} сообщений без ответа — хватит, ждёт ответа")
            return save()
        if time.time() - her_last < wait * 3600:
            thoughts.decision(ctx, "proactive", "skip", f"уже {unans} без ответа — следующее не раньше, "
                                                        f"чем через {wait:.0f} ч после последнего")
            return save()
    if ctx.engine.busy(owner):
        return save()
    if not S.can_initiate(ctx, owner, "wake_up" if wake_up else "proactive")[0]:
        return save()
    if not wake_up:
        quiet = S.quiet_now(ctx)
        gap_ok = time.time() - st.get("last", 0) > gap * 60
        if quiet or st["sent"] >= max_day or not gap_ok:
            thoughts.decision(ctx, "proactive", "skip", "тихие часы" if quiet else "дневной лимит" if st["sent"] >= max_day else "недавно уже было")
            return save()
        roll = random.random()
        ok = roll < p
        ctx.db.event("roll", label="начать разговор", chance=p, roll=roll, ok=ok)
        thoughts.roll_line(ctx, "✍️ начать разговор", p, roll, f"{why}; настроение «{st['mood']}», сегодня уже {st['sent']}")
        if not ok:
            thoughts.decision(ctx, "proactive", "skip", f"кубик не выпал (шанс {p * 100:.0f}%, настроение дня «{st['mood']}»)")
            return save()
    else:
        roll = 1.0

    st["sent"] += 1                                   # дневной счёт — попытки (в том числе NO_REPLY), как было
    st["last"] = time.time()
    if after_talk:
        st["afterTalkFor"] = a.get("last")
    save()
    sg = stage(ctx)
    reasons = (ctx.cfg.get("behavior.proactive.reasons") or DEFAULT_REASONS)
    if sg == 1:
        reasons = [r for r in reasons if not re.search(r"флирт|flirt", r, re.I)]
    idea = ""
    if sore:
        reason = sore
        sore_ig = grudge.ignoring(ctx, owner)             # эпизод — до отправки: после неё последнее в личке её же сообщение
    elif unans:
        reason = ("the owner has not answered your last message yet. Do not start with their silence and do not count "
                  "hours: write about your own things — what is going on with you, something funny or from what you talked "
                  "about; or just a short \"where are you\" if you really want to. Do not repeat your earlier messages above")
    elif p_sil and roll < p_sil and p_sil >= p_rand + p_act + p_after + p_on:
        reason = (f"you have not talked for {sil_h:.0f} h — you miss them / wonder where they went; you may recall what "
                  "you talked about last time")
    elif p_on and not wake_up:
        reason = ("the owner just came online in Telegram and you have not talked for a while — write while they are here "
                  "(you may note they finally showed up, but not every time about being online)")
    elif after_talk and not wake_up and roll < p_after:
        reason = (f"you talked recently and then the owner vanished ({since_him:.1f} h ago) — you thought of them: continue "
                  "something from that talk, or just ask where they are, or tell what happened with you meanwhile")
    elif wake_up:
        reason = ("you have just woken up (last night you went to bed mid-conversation) — write like someone who just got "
                  "up, you may recall yesterday")
    elif MISS[sg - 1] and random.random() < MISS_P[sg - 1]:
        from core.chat.scene import section
        how = section(ctx, "скучала")
        reason = MISS[sg - 1] + (f". How you say it (yours): {how}" if how else "")
    elif random.random() < FLIRT_P[sg - 1]:
        from core.chat.scene import recall_idea   # иногда — идея персоны из РП, к которой она возвращается сама
        idea = recall_idea(ctx) if sg >= 3 and random.random() < IDEA_P else ""
        reason = idea or ("a bit of flirting in passing" if sg <= 2 else "flirt and tease them — a suggestive hint is fine, you start it")
    else:
        reason = random.choice(reasons)
    fmt, how = pick_format(ctx)
    if idea and fmt == "мем":                     # мем к идее не клеится (проба 2026-12-19) — фото и голос можно
        fmt, how = "текст", ""
    thoughts.decision(ctx, "proactive", "write", ("после сна — сообщение" if wake_up else f"первое сообщение (повод: {reason[:60]})")
                      + (f" · {fmt}" if fmt != "текст" else ""))
    tz = S.his_tz(ctx)
    said = await ctx.say("\n".join([
        f"It is {S.hm(tz)}, {S.weekday(tz)}. You felt like writing to the owner first. Rough occasion: {reason}.",
        how or "Write like a living person, in your own style: 1–3 short bubbles (a blank line between them). No template \"hi, how are you\".",
        "Do not repeat how you started the previous times.",
        "If writing now is odd — you just chatted, they asked not to be pinged, or you already wrote first and they did not "
        "answer (then at most a short \"hello?\" or stay silent) — reply exactly NO_REPLY.",
    ]), label="✍️ пишет первой")
    if said:                                          # st после долгой отправки не пишем: mood.py пишет тот же ключ
        S.record_initiate(ctx, owner, "wake_up" if wake_up else "proactive")
    if sore and said:                                 # повод сгорает только если сообщение ушло (NO_REPLY / срезано — остаётся)
        grudge.owner_dm_done(ctx, sore_ig)
