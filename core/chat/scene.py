"""Сцена близости с владельцем: что сейчас происходит — фактами, без характера. Как персона в этом — решают её файлы.

- Карточка сцены (после каждого ответа персоны в идущей сцене, дешёвой моделью): режим — «ролевая» (вместе
  разыгрывают выдуманную сцену: место, действия) или «секстинг» (про них настоящих сейчас: что делают, фото); где
  они, кто ведёт, что уже было, фаза (разгон / пик / после). Флеш-модель в длинной переписке теряет, где они и кто
  ведёт, — карточка держит это в двух строках.
- Желания персоны: файл персоны memory/близость.md («## нравится», «## хочу попробовать», «## на потом», «## не люблю»).
  «на потом» — о чём договорились «в следующий раз»: персона дописывает ночью, вспоминает в сцене или когда владелец
  про то же. В начале сцены берётся одно-два — то, куда персона сама тянет. Ночью она дописывает туда, что ей
  понравилось в сценах за день.
- Как персона в сцене (манера, пики, «после») — разделы её реакции.md: «## сцена», «## ролевая», «## секстинг»,
  «## пик», «## после». Нет раздела — движок не придумывает характер, только факты.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time

from app.persona import persona_file
from app.skills import daily, hook
from core.debug import thoughts
from core.life import state as S

FILE = "memory/близость.md"
CARD_FOR_MIN = 30                 # карточка живёт, пока идёт сцена

CARD = """From the latest messages of two people (the persona is "you", the owner is "them") update the card of their
intimate scene. Return strictly JSON:
{"mode": "ролевая" | "секстинг" | "флирт" | "нет",
 "where": "where you are in the scene (for ролевая; otherwise empty)",
 "pose": "who is where and how right now — briefly (for ролевая)",
 "lead": "you" | "them" | "taking turns",
 "happened": "what already happened — 1 line, in order",
 "phase": "разгон" | "пик" | "после",
 "stuck": "what you have already repeated in this scene 2+ times — by meaning, not only word for word (the same
           instructions, threats, promises, waiting); briefly, separated by «; », empty if none",
 "next": "the next NEW step you can take yourself right now: a concrete action in the scene that has not happened yet
          (not words and not waiting); for ролевая and секстинг, otherwise empty. In «после» — not a new round (do not
          start over) unless they started again themselves: stay close, finish talking, settle down to sleep; if they said
          they are tired or that is enough — empty"}
ролевая — they act out an invented scene together: a shared place, actions with each other. секстинг — about the two of
them for real, right now: what you are wearing, what you are really doing, photos, "imagine". флирт — hints and teasing,
no scene yet. нет — the latest messages are no longer about this (the talk moved to an ordinary topic: affairs, plans, a
project, daily life) or there was no flirting at all. If they write openly about their arousal or about sex with you, or
you just sent an explicit photo, — it is neither «нет» nor «флирт» but секстинг (or ролевая if they are acting it out).
If you write that you are physically next to them right now, while in fact you are texting, — it is ролевая, even if you
send photos at the same time; "where" and "pose" come from that. Write the values in the language of the conversation,
only what was in the chat; the previous card is for continuity."""


def section(ctx, *names: str) -> str:
    """Раздел «## <имя>» реакции.md персоны (первый найденный по слоям: персона главнее шаблонов плагинов)."""
    want = [n.lower() for n in names]
    for layer in ctx.persona.layers():
        p = layer / "реакции.md"
        if not p.is_file():
            continue
        body = p.read_text(encoding="utf-8")
        for m in re.finditer(r"^##\s*(.+?)\s*\n(.*?)(?=^##\s|\Z)", body, re.M | re.S):
            if m.group(1).strip().lower() in want and m.group(2).strip():
                return " ".join(m.group(2).split())
    return ""


def card(ctx) -> dict:
    c = ctx.db.get("scene:card") or {}
    return c if time.time() - c.get("ts", 0) < CARD_FOR_MIN * 60 else {}


def card_line(c: dict) -> str:
    if not c:
        return ""
    bits = [f"mode — {c.get('mode')}" if c.get("mode") else "",
            f"where: {c['where']}" if c.get("where") else "", f"now: {c['pose']}" if c.get("pose") else "",
            f"leads: {c['lead']}" if c.get("lead") else "", f"already happened: {c['happened']}" if c.get("happened") else "",
            f"phase: {c['phase']}" if c.get("phase") else ""]
    out = " Where you are now (stick to it, do not jump ahead): " + "; ".join(b for b in bits if b) + "."
    if c.get("stuck"):
        out += f" You have already repeated this — not again, neither word for word nor by meaning: {c['stuck']}."
    if c.get("next"):
        out += f" The next step of the scene — unless they led elsewhere, take it in this turn, in your own words: {c['next']}."
    return out


def _lines(ctx, head: str) -> list[str]:
    txt = ctx.persona.text(FILE) or ""
    m = re.search(rf"^##\s*{head}\s*\n(.*?)(?=^##\s|\Z)", txt, re.M | re.S | re.I)
    return [x.strip("-• ").strip() for x in (m.group(1).splitlines() if m else []) if x.strip("-• ").strip()]


def wants(ctx, c: dict | None = None) -> str:
    """1–2 желания персоны на эту сцену — одни и те же, пока сцена идёт. Только в настоящей сцене (ролевая / секстинг):
    в лёгком флирте желание из сцены посреди разговора о делах — не к месту."""
    if (c or {}).get("mode") not in ("ролевая", "секстинг"):
        return ""
    w = ctx.db.get("scene:wants") or {}
    if time.time() - w.get("ts", 0) > CARD_FOR_MIN * 60:
        # новая сцена: не то же, что в прошлых (recent — последние выборы), и одно — из «хочу попробовать», если есть
        recent, last = w.get("recent") or [], w.get("pick") or []
        fresh = lambda xs: [x for x in xs if x not in recent] or [x for x in xs if x not in last] or xs
        new, liked = fresh(_lines(ctx, "хочу попробовать")), fresh(_lines(ctx, "нравится"))
        pick = random.sample(new, 1) if new else []
        rest = [x for x in liked + new if x not in pick]
        pick += random.sample(rest, min(2 - len(pick), len(rest))) if rest else []
        w = {"pick": pick, "recent": (recent + pick)[-6:]}
    w["ts"] = time.time()
    ctx.db.set("scene:wants", w)
    no = _lines(ctx, "не люблю")
    return ((" What you yourself want today: " + "; ".join(w["pick"]) + " — if it fits, steer the scene there yourself."
             if w["pick"] else "") + (" You do not like: " + "; ".join(no[:4]) + "." if no else ""))


def manner(ctx, c: dict) -> str:
    """Манера персоны в этой сцене — из её реакции.md (режим, фаза), без слов движка о характере."""
    out = []
    if s := section(ctx, "сцена"):
        out.append(s)
    if c.get("mode") and (s := section(ctx, c["mode"])):
        out.append(s)
    if c.get("phase") in ("пик", "после") and (s := section(ctx, c["phase"])):
        out.append(s)
    return (" How you are in this (yours): " + " ".join(out)) if out else ""


def repeats(ctx, minutes: int = 45, k: int = 3) -> str:
    """Формулы, которые персона уже твердит в этой сцене, — назвать, чтобы не повторяла: в длинной сцене модель
    залипает на паре фраз, и это читается как бот."""
    rows = ctx.db.recent_messages(ctx.chat_id, 120, since=time.time() - minutes * 60)
    seen: dict[str, int] = {}
    for r in rows:
        if r["direction"] != "out" or (r["text"] or "").startswith("["):
            continue
        w = re.findall(r"[а-яёa-z]+", (r["text"] or "").lower())
        for g in {" ".join(w[i:i + k]) for i in range(len(w) - k + 1)}:
            seen[g] = seen.get(g, 0) + 1
    rep = [g for g, n in sorted(seen.items(), key=lambda x: -x[1]) if n >= 2][:6]
    return (" You already said this in the scene, do not repeat it (not even close): " + "; ".join(f"«{g}»" for g in rep) + "."
            if rep else "")


PUSH_P = 0.25           # шанс за ход сцены (persona.json behavior.scene.pushP), не чаще раза в PUSH_GAP_SEC
PUSH_GAP_SEC = 3 * 60
PUSH = (" In this turn take the next step yourself: change position, place or pace, suggest something new — do not "
        "wait for them to move the scene.")


def push(ctx, c: dict) -> str:
    """Изредка — толчок сюжета: персона сама двигает сцену (как «plot push» в ролевых пресетах). Не на пике и не после."""
    if (c or {}).get("mode") not in ("ролевая", "секстинг") or c.get("phase") in ("пик", "после"):
        return ""
    p = ctx.cfg.get("behavior.scene.pushP")
    p = PUSH_P if p is None else float(p)
    if time.time() - (ctx.db.get("scene:push") or 0) < PUSH_GAP_SEC or random.random() >= p:
        return ""
    ctx.db.set("scene:push", time.time())
    ctx.dice("сцена: толчок — следующий шаг за персоной")
    return PUSH


def her_lines(ctx, topics: set[str], n: int = 8) -> str:
    """Настоящие реплики персоны из сцены (реплики.md, темы с тегом scene) — как она пишет именно тут: обрывки, длина."""
    from core.chat.replicas import load
    pool = [i["she"] for i in load(ctx) if i["topic"] in topics and len(i["she"].split(" / ")) <= 5]
    if not pool:
        return ""
    pick = random.sample(pool, min(n, len(pool)))
    return " How you really write in a scene (your lines — manner, length, sounds; do not repeat verbatim): " + \
        " · ".join(f"«{x}»" for x in pick) + "."


MODE = {"ролевая": "This is role-play: you act out a scene together — place, positions and actions are shared, keep them. "
                   "You are in the scene where it happens: your turn is what you do in it right now and what you feel.",
        "секстинг": "This is sexting: about the two of you for real, right now — what you are wearing and what you are "
                    "really doing, photos; there is no invented place."}


def active_plans(ctx, within: int = 2 * 3600) -> list[str]:
    """Планы «на потом», ситуация которых совпала за последние within секунд (plans_note → plans:fired)."""
    fired = ctx.db.get("plans:fired") or {}
    return [k for k, v in fired.items() if time.time() - v < within][:2]


def his_explicit(ctx, rows, n: int = 3) -> bool:
    """Последние n сообщений владельца — откровенно о сцене (слова — words.md персоны, «## dirty»)."""
    dirty = ctx.persona.words("dirty")
    his = [r["text"] or "" for r in rows if r["direction"] == "in"][-n:]
    return bool(dirty) and any(dirty.search(t) for t in his)


def mode_line(c: dict) -> str:
    return " " + MODE[c["mode"]] if c.get("mode") in MODE else ""


async def _update(ctx, prev: dict) -> None:
    from app.sdk import ask
    rows = [r for r in ctx.db.recent_messages(ctx.chat_id, 24) if (r["text"] or "").strip()]
    talk = "\n".join(("you: " if r["direction"] == "out" else "them: ") + " ".join(r["text"].split())[:300] for r in rows)
    plans = active_plans(ctx)
    lead = ("Right now they are acting out what they agreed on: " + "; ".join(plans) + "\n\n") if plans else ""
    raw = await ask(ctx, CARD, f"{lead}Previous card: {json.dumps(prev, ensure_ascii=False) if prev else '—'}\n\n{talk}",
                    max_tokens=800)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        c = json.loads(m.group(0)) if m else None
    except ValueError:
        c = None
    if not isinstance(c, dict):
        return
    c = {k: " ".join(str(c.get(k) or "").split())[:200] for k in ("mode", "where", "pose", "lead", "happened", "phase",
                                                                      "stuck", "next")}
    if c["mode"] in ("нет", "флирт", "") and his_explicit(ctx, rows):     # дешёвая модель «не видит сцены», а владелец пишет прямо
        c["mode"] = prev.get("mode") if prev.get("mode") in ("ролевая", "секстинг") else "секстинг"
    c["ts"] = time.time()
    ctx.db.set("scene:card", c)
    log = (ctx.db.get("scene:log") or [])[-40:]
    log.append({"ts": c["ts"], "mode": c["mode"], "happened": c["happened"], "phase": c["phase"]})
    ctx.db.set("scene:log", log)


@hook("turn_done", order=30)
async def keep_card(ctx, report):
    """После ответа персоны в идущей сцене — обновить карточку (в фоне: ответ уже ушёл, ждать не надо)."""
    from core.chat.gallery import hot
    if ctx.service or not ctx.batch or not ctx.is_owner or ctx.is_group or S.minor(ctx) or not report.get("sent"):
        return
    if not (hot(ctx) or active_plans(ctx)):   # их план «на потом» начался — сцена может идти и без «горячих» слов
        return
    asyncio.create_task(_update(ctx, card(ctx)))


LIKED = """You are {name}. Below is what happened in your intimate scenes with the owner over the last day (in order), your
words "for the future" and your file about closeness. As a living person: what did you truly enjoy this time, what do you
want next time? A "liked" item is a taste, so it needs evidence: "repeated" — it showed up in at least two scenes on
different days (the scenes below plus the file) — or "said" — the owner said it directly; one episode that went well is
not a taste, leave it out. And what did you agree on, or what did one of you suggest "next time / remember this / for the future",
what someone liked, or "let's do it again / I want it like that again" — as a plan or a wish: what and when it fits
(for example: "when they are on a call — …"); in a plan list in brackets the words they might use for that situation
(synonyms, colloquial and English ones: "call, meeting, work call"), — by them you will recognise the moment. 0–3 short
lines for each, first person, only new things (not yet in the file), no retelling of the scene. Write in the language
of your file (empty file — the language of the chat). Return JSON:
{{"liked": [{{"text": "…", "evidence": "repeated"}}], "try": ["…"], "later": ["…"]}} — "evidence" is "repeated" or
"said"; empty if nothing new."""
EVIDENCE = ("repeated", "said")      # без доказательства вкус в близость.md не пишем
FUTURE = re.compile(r"в следующий раз|запомни|на будущее|как-нибудь|потом попробуем|давай потом|в другой раз|"
                    r"next time|remember this|some ?day|"
                    # «мне зашло», «давай повторим», «хочу ещё так» — тоже на будущее (владелец 2026-12-19)
                    r"зашло\b|повтор(?:им|ить|яем)\b|(?:ещё|еще) раз так|хочу (?:так )?(?:ещё|еще)\b|"
                    r"надо будет (?:попробовать|повторить)|понравилось,? (?:как|когда|что)|do (?:it|that) again", re.I)


def future_lines(ctx, since: float) -> list[str]:
    """Строки обоих в личке за сутки, где про «на будущее» (с репликой до и после — чтобы было понятно, о чём)."""
    rows = ctx.db.conn.execute("SELECT direction, text FROM messages WHERE chat_id=? AND ts>? AND text!='' ORDER BY ts, id",
                               (ctx.cfg.owner_id, since)).fetchall()
    out = []
    for i, r in enumerate(rows):
        if FUTURE.search(r["text"] or ""):
            for x in rows[max(0, i - 2): i + 2]:
                line = f"{'you' if x['direction'] == 'out' else 'them'}: {' '.join((x['text'] or '').split())[:200]}"
                if line not in out:
                    out.append(line)
    return out[-30:]


@daily("04:40", name="closeness_nightly")
async def closeness_nightly(ctx):
    """Ночью — что персоне понравилось в сценах за сутки → memory/близость.md (её вкус копится, а не только владельца).
    Модель — вне замка памяти; под замком только чтение свежего файла и запись (стёрли период за это время — не пишем)."""
    from core.life import memlock
    e0 = memlock.epoch()
    log = [e for e in (ctx.db.get("scene:log") or []) if time.time() - e["ts"] < 26 * 3600]
    fut = future_lines(ctx, time.time() - 26 * 3600)
    if not (log or fut) or S.minor(ctx):
        return
    from app.sdk import ask
    cur = ctx.persona.text(FILE) or ""
    raw = await ask(ctx, LIKED.format(name=ctx.cfg.get("persona.name", "the persona")),
                    "Scenes:\n" + ("\n".join(f"- {e['mode']}, {e['phase']}: {e['happened']}" for e in log) or "—")
                    + "\n\nFor the future (from the chat):\n" + ("\n".join(fut) or "—")
                    + f"\n\nFile:\n{cur or '—'}", max_tokens=500)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        out = json.loads(m.group(0)) if m else {}
    except ValueError:
        out = {}
    day = S.day(S.his_tz(ctx))
    liked = [x for x in out.get("liked") or [] if isinstance(x, dict) and str(x.get("text") or "").strip()]
    if len(liked) != len(out.get("liked") or []) or any(x.get("evidence") not in EVIDENCE for x in liked):
        ctx.db.event("suppressed", what="liked_no_evidence", n=len(out.get("liked") or []))
    add = {"нравится": [str(x["text"]) for x in liked if x.get("evidence") in EVIDENCE][:3],
           "хочу попробовать": [str(x) for x in out.get("try") or [] if str(x).strip()][:2],
           "на потом": [str(x) for x in out.get("later") or [] if str(x).strip()][:3]}
    if not any(add.values()):
        return
    base = cur or TEMPLATE
    for head, items in add.items():
        add[head] = [x for x in items if not await _same(ctx, x, _section_lines(base, head))]   # тот же план другими словами — второй раз не пишем
    async with memlock.lock():
        if memlock.epoch() != e0:
            ctx.db.event("suppressed", what="closeness_forgotten")
            return
        txt = ctx.persona.text(FILE) or TEMPLATE                 # файл мог измениться, пока думала модель
        for head, items in add.items():
            if not items:
                continue
            lines = "".join(f"- {x.strip()} ({day})\n" for x in items)
            if re.search(rf"^##\s*{head}\s*$", txt, re.M | re.I):
                txt = re.sub(rf"(^##[ \t]*{head}[ \t]*\n)", lambda mm: mm.group(1) + lines, txt, count=1, flags=re.M | re.I)
            else:
                txt = txt.rstrip() + f"\n\n## {head}\n{lines}"
        persona_file(ctx, FILE).write_text(txt, encoding="utf-8")
        ctx.db.set("scene:log", [])
    thoughts.post(ctx, "🌙 Близость: записано — " + "; ".join(add["нравится"] + add["хочу попробовать"] + add["на потом"]))


IDEA_EVERY_H = 20        # первой вспоминает идею из своего файла — не чаще раза в столько часов
IDEA_AGAIN_D = 4         # одну и ту же — не чаще раза в столько дней


def recall_idea(ctx) -> str:
    """Повод написать первой: одна идея персоны из близость.md («на потом», «хочу попробовать»; свежие — первыми, ночь
    пишет их наверх). Без этого к идеям из РП персона возвращалась, только когда сцену начинал владелец (2026-12-19).
    Пусто — рано, нечего или нельзя."""
    if S.minor(ctx):
        return ""
    now = time.time()
    st = ctx.db.get("ideas:recalled") or {}
    if now - st.get("_last", 0) < IDEA_EVERY_H * 3600:
        return ""
    seen = {k: v for k, v in st.items() if k != "_last" and now - v < IDEA_AGAIN_D * 86400}
    fresh = lambda xs: [x for x in xs if x[:120] not in seen]
    pool = fresh(_lines(ctx, "на потом"))[:3] + fresh(_lines(ctx, "хочу попробовать"))[:4]
    if not pool:
        return ""
    pick = random.choice(pool)
    ctx.db.set("ideas:recalled", {**seen, pick[:120]: now, "_last": now})
    idea = " ".join(re.sub(r"\s*\([^)]*\)", "", pick).split())       # без дат и списков слов-подсказок в скобках
    return (f"you felt like doing what you and the owner have planned: «{idea[:300]}». Write to them about it yourself — "
            "suggest it, remind or tease (a suggestive hint is fine), briefly and in your own words; do not announce \"I "
            "remembered an idea\" and do not retell it like a note")


COMMON = {"будет", "когда", "потом", "сейча", "может", "очень", "тольк", "после", "перед", "через", "сегод", "завтр",
          "вчера", "можно", "давай", "следу", "подхо", "напиш", "всегд", "никог", "немно", "хочет", "хочешь", "about",
          "would", "there", "their", "which", "after", "where", "right"}   # служебные слова: по ним совпадать нельзя
PLAN_LEAD_SEC = 20 * 60        # совпала ситуация плана — столько минут подсказка прямая: «начни сама»


def _stems(t: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[а-яёa-z]{5,}", (t or "").lower())} - COMMON


def _section_lines(txt: str, head: str) -> list[str]:
    m = re.search(rf"^##[ \t]*{head}[ \t]*\n(.*?)(?=^##\s|\Z)", txt or "", re.M | re.S | re.I)
    return [x.strip()[2:] for x in (m.group(1) if m else "").splitlines() if x.strip().startswith("- ")]


SAME = ("List from the persona's file:\n{old}\n\nNew line: «{new}»\n\nIs it the same as one of the lines in the list — the "
        "same plan, wish or agreement in other words (refining the conditions counts as the same)? Answer yes or no.")


async def _same(ctx, new: str, old: list[str]) -> bool:
    """Новая строка уже есть в разделе другими словами? Ночная запись трижды записала один и тот же план «на потом»
    (2026-12-18…19), хотя в запросе «только новое». Почти те же слова — без модели; иначе — дешёвая модель."""
    if not old:
        return False
    ns = _stems(new)
    if len(ns) >= 2 and any(len(ns & _stems(o)) >= max(2, (len(ns) + 1) // 2) for o in old):
        return True
    from app.sdk import ask
    try:
        r = await ask(ctx, "Answer with one word: yes or no.",
                      SAME.format(old="\n".join(f"- {o[:200]}" for o in old[:20]), new=new[:200]), max_tokens=5)
    except Exception:                       # не ответила — пишем (лучше повтор, чем потерять новый план)
        return False
    return (r or "").strip().lower().startswith(("да", "yes"))


CONFIRM = ("Your plan with the owner \"for later\": «{plan}».\nTheir latest messages:\n{talk}\n\nAre they in that very "
           "situation of the plan right now, or about to be? Not just a similar word and not a talk on the same topic in "
           "general — that situation, right now. Answer with one word: yes or no.")


async def _is_now(ctx, plan: str, talk: str) -> bool:
    """Дешёвая модель: совпадение слов — правда та самая ситуация плана? Ошибка — нет (лучше не начать, чем невпопад)."""
    from app.sdk import ask
    try:
        r = await ask(ctx, "Answer with one word: yes or no.", CONFIRM.format(plan=plan[:300], talk=talk[-800:]),
                      max_tokens=5)
    except Exception:
        return False
    return (r or "").strip().lower().startswith(("да", "yes"))


@hook("notes", order=13)
async def plans_note(ctx, topic):
    """Общие планы «на потом» (memory/близость.md, «## на потом»). Слово владельца совпало с планом — дешёвая модель
    проверяет, что это правда та самая ситуация (вне сцены; «на работе завал» — не «созвон по работе»); да — 20 минут
    подсказка прямая: начать самой, как договаривались. Без совпадения — ничего, и в сцене тоже: план «на потом» — для
    своей ситуации, посреди другой сцены он сбивает (сандбокс 2026-12-19). Вспомнила сама в этой сцене — тормоз: не
    возвращаться. Что именно сказать — файлы персоны."""
    if not ctx.is_owner or ctx.is_group or not ctx.batch:
        return None
    plans = _lines(ctx, "на потом")
    if not plans:
        return None
    hot = (card(ctx).get("mode") or "нет") != "нет"
    mine = _stems(ctx.text or "")
    rows = ctx.db.recent_messages(ctx.chat_id, 8, since=time.time() - 1800)
    recent = mine | _stems(" ".join(r["text"] or "" for r in rows if r["direction"] == "in"))
    now = [p for p in plans if _stems(p) & mine]
    fired = {k: v for k, v in (ctx.db.get("plans:fired") or {}).items() if time.time() - v < 6 * 3600}
    new = [p for p in now if p[:120] not in fired]
    if new:          # слово совпало — а ситуация та же? И в сцене тоже: «расскажи что делаешь» совпало с одним словом плана —
        # и посреди другой сцены шло «начни это сама» (сандбокс 2026-12-19). Не больше двух проверок.
        talk = "\n".join(" ".join((r["text"] or "").split())[:200] for r in rows[-4:] if r["direction"] == "in")
        talk = (talk + "\n" + " ".join((ctx.text or "").split())[:300]).strip()
        new = [p for p in new[:2] if await _is_now(ctx, p, talk)]
        now = [p for p in now if p[:120] in fired or p in new]
    for p in new:
        fired.setdefault(p[:120], time.time())
    if new:
        ctx.db.set("plans:fired", fired)
    live = [p for p in plans if time.time() - fired.get(p[:120], 0) < PLAN_LEAD_SEC and (p in now or _stems(p) & recent)]
    if live:
        return ("[This is that very situation from your plans for later: " + "; ".join(live[:2]) + ". You agreed on "
                "it — start it yourself, in this reply, in your own words and the way you agreed (if you meant to write "
                "first — write). Do not swap the roles and do not talk them out of it.]")
    if not hot:
        return None
    said = _stems(" ".join(r["text"] or "" for r in rows if r["direction"] == "out"))
    told = [p for p in plans if len(_stems(p) & said) >= 2]   # сама вспомнила в этой сцене (из памяти) — тормоз
    if told:
        return ("[You already recalled the plan for later («" + told[0][:80] + "») — it is for the future. Do not play it "
                "now and do not return to it: you are in a different situation.]")
    return None


TEMPLATE = """# Близость — мой вкус

Что мне нравится с владельцем, чего хочу попробовать и чего не люблю. Пишу я (ночью — что понравилось за день);
владелец может дописать. В сцене движок берёт отсюда одно-два — то, куда меня тянет.

## нравится

## хочу попробовать

## на потом

## не люблю
"""
