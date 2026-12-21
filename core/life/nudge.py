"""Пинки за неотвеченный вопрос и продолжение затихшего разговора (раз в минуту, без модели, пока не нужно).

Последнее сообщение персоны с «?», и собеседник молчит:
  через 2 мин персона решает — вопрос важный (пинает) или проходной (NO_REPLY → «проходной»);
  важный: 4,12,30,60 мин → раз в час; с 5-го — обида всерьёз (memory/mood.md);
  проходной: 15,45 → раз в час; по делу (подтверждение / работа в последних сообщениях): 3,10,25,60 → ворчит.
  Свои минуты — behavior.nudge.steps ({"important": […], …}).
  Стоп: ответил, тихие часы, вопросу >4 ч, персона сама ответила NO_REPLY.
Без вопроса — «затишье»: собеседник писал <30 мин назад, тишина 2–4 мин (70%), 6–10 (45%), 15–25 (25%) → продолжить тему.
"""
from __future__ import annotations

import random
import re
import time

from app.skills import every
from core.chat.scene import section
from core.debug import thoughts
from core.life import state as S

STEPS = {"undecided": [2], "important": [4, 12, 30, 60], "casual": [15, 45],          # минуты от вопроса персоны;
         "task": [3, 10, 25, 60]}                                                        # свои — behavior.nudge.steps
WORK = (r"сайт|сервер|homelab|докер|docker|контейнер|деплой|конфиг|ошибк|лог[иа]?\b|баг|упал|не работает|работ[аеуы]|учёб|учеб|"
        r"дедлайн|экзамен|деньг|оплат|банк|калори|ккал|граммов|запиш|заметк|obsidian|напомн|расписан|план\b|вишлист|покупк")
TASK_Q = re.compile(r"Запишу|Верно\?|ккал|Подтверди|подтверждаешь|\bда\s*/\s*нет\b", re.I)
GOODBYE = re.compile(r"спокойной|иди спать|иди спи|пош(?:ла|ёл|ел) спать|сплю|до завтра|напишешь завтра", re.I)
WINDOWS = [(2, 4, 0.7), (6, 10, 0.45), (15, 25, 0.25)]
SECTION = "не отвечает на мой вопрос"          # как персона пинает — в её реакции.md, не здесь


@every("1m")
async def nudge(ctx):
    owner = ctx.cfg.owner_id
    if S.asleep(ctx.db) or S.busy(ctx.db) or ctx.engine.busy(owner):
        return
    rows = S.owner_view(ctx, 12)
    if not rows:
        return
    last = rows[-1]
    his = [r for r in rows if r["direction"] == "in"]
    last_his = his[-1] if his else None
    st = ctx.db.get("nudge", {}) or {}
    save = lambda: ctx.db.set("nudge", st)

    from core.life import back_later
    if await back_later.check(ctx):
        return                                     # владелец сказал «напишу через 30 мин» — ждёт; вышел срок — напомнила
    if last["direction"] == "out" and last_his and await left_mid_scene(ctx, last, last_his):
        return                                     # пропал посреди горячей сцены — своя ветка, не «болтовня затихла»
    if st.get("anchor") and last_his and last_his["ts"] > st["anchor"]:
        ctx.db.set("nudge", {})
        return
    if not st.get("anchor"):
        if last["direction"] != "out":
            return
        if "?" not in last["text"]:
            return await lull(ctx, rows, last, last_his)
        recent = "\n".join(r["text"] for r in rows[-6:])
        work = re.compile(WORK + (f"|{ctx.cfg.get('behavior.importantExtra')}" if ctx.cfg.get("behavior.importantExtra") else ""), re.I)
        st = {"anchor": last["ts"], "count": 0, "q": last["text"][-200:],
              "tier": "task" if TASK_Q.search(last["text"]) or work.search(recent) else None}
    if st.get("done"):
        return
    age = (time.time() - st["anchor"]) / 60
    if age > 240:
        st["done"] = True
        thoughts.decision(ctx, "nudge", "skip", "вопрос устарел")
        return save()
    if S.quiet_now(ctx):
        st["done"] = True
        thoughts.decision(ctx, "nudge", "skip", "тихие часы")
        return save()
    tier = st.get("tier") or "undecided"
    steps = {**STEPS, **(ctx.cfg.get("behavior.nudge.steps") or {})}[tier]
    n0 = st["count"]
    due = steps[n0] if n0 < len(steps) else steps[-1] + 60 * (n0 - len(steps) + 1)
    if age < due:
        return save()
    if not S.can_initiate(ctx, owner, "nudge")[0]:
        return save()
    n = n0 + 1
    head = [f"You asked the owner a question and they have been silent for {max(1, round(age))} min.",
            f"Your question: «{' '.join(st['q'].split())}»"]
    if tier == "undecided":
        prompt = head + [
            "Decide: is this question **important** to you? Important — you really expect an answer: about them, the two of "
            "you, yourself and your photos, something personal, you are emotional, or a practical question they need.",
            "If important — nudge them right now your own way, briefly (1 bubble, sometimes 2), only in your own words.",
            "If it was in passing (small talk, rhetorical, a joke) or they clearly said they are busy or gone — reply "
            "exactly NO_REPLY.",
            *([how] if (how := section(ctx, SECTION)) else []),
        ]
    else:
        if tier == "task":
            mood = ("a short practical reminder" if n <= 2 else "more insistent" if n <= 4 else
                    "no offence — it is their business; you may say you will put it aside until they answer")
        elif tier == "important":
            mood = ("impatient" if n <= 2 else "insistent" if n <= 4 else
                    "you are seriously hurt. Write it to memory/mood.md (file_write) — it holds until they properly apologise")
        else:
            mood = "light" if n == 1 else "more insistent, but with humour" if n <= 3 else "mock offence, as a joke"
        prompt = head + [
            f"This is your nudge #{n}.", f"Nudge them your own way, only in your own words. Tone: {mood}. 1 short bubble, sometimes 2.",
            *([how] if (how := section(ctx, SECTION)) else []),
            "Different every time — do not repeat past nudges and do not restate the whole question.",
            *(["You were doing something practical (a site, a server, work, notes, food…), you helped and are waiting for "
               "their answer/decision. Remind them in one sentence where you left off."] if tier == "task" else []),
            "If they clearly said they are busy or gone, or you are tired of pinging them — reply exactly NO_REPLY.",
        ]
    st["count"] = n
    save()
    sent = await ctx.say("\n".join(prompt), label="👊 пинок")
    silent = not sent
    if sent:
        S.record_initiate(ctx, owner, "nudge")
    thoughts.decision(ctx, "nudge", "skip" if silent else "write", f"без пинка ({tier})" if silent else f"пинок ({tier}, №{n})")
    st = ctx.db.get("nudge", {}) or st
    if tier == "undecided":
        st["tier"] = "casual" if silent else "important"
        if silent:
            st["count"] = 0
    elif silent:
        st["done"] = True
    save()


HUSH = re.compile(r"^\W*(тише|тихо|молчи|помолчи|замолчи|отстань|не пиши|потом|позже|занят|сплю|не сейчас|цыц|тсс+|ш+)\W*$", re.I)
HUSH_HER = re.compile(r"\bмолчу\b|\bне мешаю\b|\bне буду мешать\b", re.I)


async def lull(ctx, rows, last, last_his):
    quiet = (time.time() - last["ts"]) / 60
    if S.quiet_now(ctx) or not last_his or time.time() - last_his["ts"] > 30 * 60:
        return
    from core.life.sleep import goodbye_rx
    if GOODBYE.search(last["text"]) or re.search(goodbye_rx(ctx), last["text"] or "", re.I | re.M):
        return thoughts.decision(ctx, "lull", "skip", "попрощались")
    if HUSH.search(last_his["text"] or "") or HUSH_HER.search(last["text"] or ""):
        return thoughts.decision(ctx, "lull", "skip", "просили потише / обещано молчать")
    her = S.her_since_his(rows)
    if her >= 2:
        return thoughts.decision(ctx, "lull", "skip", f"уже {her} сообщения подряд без ответа")
    L = ctx.db.get("lull", {}) or {}
    if L.get("anchor") != last["ts"]:
        L = {"anchor": last["ts"], "tries": 0}
    wi = next((i for i, (a, b, _) in enumerate(WINDOWS) if a <= quiet < b), -1)
    if wi < 0 or L["tries"] > wi:
        return
    if not S.can_initiate(ctx, ctx.cfg.owner_id, "lull")[0]:
        return
    L["tries"] = wi + 1
    ctx.db.set("lull", L)
    p = WINDOWS[wi][2]
    roll = random.random()
    thoughts.roll_line(ctx, "💬 продолжить затихший разговор", p, roll, f"тишина {round(quiet)} мин, окно {wi + 1}")
    if roll >= p:
        return thoughts.decision(ctx, "lull", "skip", f"кубик не выпал (окно {wi + 1}: шанс {round(p * 100)}%)")
    thoughts.decision(ctx, "lull", "write", "продолжение")
    said = await ctx.say("\n".join([
        f"You were chatting, your last message was {round(quiet)} min ago, the owner has not answered yet. The talk went quiet.",
        "If you feel like it — continue **the current topic** or steer it a little aside, the way a living person adds "
        "something afterwards (brand-new topics — not now). Pick one thing that fits the moment (not always the same):",
        "  · add a thought to what you talked about; recall their message higher up and answer it (reply [[reply_to:<id>]]);",
        "  · if they did not answer some question of yours above — return to it (quote_myself: a reply to your own message "
        "or a forward, \"so?\");",
        "  · tell what is going on with you now or during the day (within the facts about yourself and your day plan, do not "
        "contradict what you already said);",
        "  · send a photo of yourself from the gallery (media_send kind \"me\") — \"this is me now\", \"what do you think?\" — "
        "or something they sent (kind \"other\");",
        "  · a sticker (sticker_send) with a couple of words;",
        "  · \"remember when…\" about your past conversations (memory_search);",
        "  · a new topic, an opinion on something, their project, \"by the way\".",
        "1–2 short bubbles. Do not question them or nudge them for being silent — this is not a question, it is continuing the chat.",
        "If by context the conversation ended naturally (said goodbye, they left, you argued and you are hurt, they are "
        "busy) — reply exactly NO_REPLY.",
    ]), label="💬 продолжает разговор")
    if said:
        S.record_initiate(ctx, ctx.cfg.owner_id, "lull")


SCENE_WAIT_MIN = 4          # владелец молчит посреди сцены — через столько минут персона зовёт его (один раз)
SCENE_HURT_MIN = 40         # и если после зова он так и пропал — обидно (настроение вниз, раз)


async def left_mid_scene(ctx, last, last_his) -> bool:
    """Владелец ушёл посреди сцены. Через ~4 мин — один раз зовёт/дразнит/обижается по-своему (без NO_REPLY);
    молчит и дальше — обида: «бросил меня посреди». Вернулся — сцена идёт как шла. True — ветка своя, дальше не идти."""
    from core.chat.gallery import hot
    L = ctx.db.get("scene:left", {}) or {}
    if L.get("his") != last_his["ts"]:
        L = {"his": last_his["ts"]}
    now = time.time()
    if L.get("called"):
        if not L.get("hurt") and now - L["called"] >= SCENE_HURT_MIN * 60:
            L["hurt"] = now
            ctx.db.set("scene:left", L)
            from core.life import mood
            if mood.shift(ctx, "так себе", "the owner left me in the middle of a scene and vanished"):
                thoughts.decision(ctx, "lull", "skip", "ответа так и нет — обида")
        return not L.get("hurt")
    if not hot(ctx) or S.quiet_now(ctx):
        return False
    quiet = (now - last["ts"]) / 60
    if quiet < SCENE_WAIT_MIN:
        return True
    if not S.can_initiate(ctx, ctx.cfg.owner_id, "scene")[0]:
        return True                                  # сейчас нельзя — позовёт позже, ветка остаётся своей
    L["called"] = now
    ctx.db.set("scene:left", L)
    thoughts.decision(ctx, "lull", "write", "тишина посреди сцены — зов")
    said = await ctx.say(
        f"You were in the middle of a hot scene and the owner vanished halfway — silent for {round(quiet)} min after "
        "your last message. This is not \"the conversation ended\": a living person writes here. Once, your own way, "
        "1–2 short messages: call them, tease, be hurt — as you are — or send a photo from «флирт» to bring them back. "
        "No questioning and no whining. If they said outright they are leaving (family, a delivery, later) — let them "
        "go briefly, your own way.", label="💬 бросил посреди сцены")
    if said:
        S.record_initiate(ctx, ctx.cfg.owner_id, "scene")
    return True
