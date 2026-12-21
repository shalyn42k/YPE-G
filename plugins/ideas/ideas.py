"""Свои идеи: мнение персоны о себе и согласие на изменения.

- memory/о себе.md — разделы персоны: нравится во мне / хочу поменять / можно со мной / нельзя без моего согласия.
  Пишет персона сама инструментом self_view — только в личке с владельцем (чужой текст не должен менять её «я»).
- Владелец заговорил о том, что персону чинит / настраивает / делает ей фото → пометка: можно сказать своё и записать.
- Раз в everyDays — ночной разбор (👍/👎 владельца, реплики персоны, файл о себе) → 1–2 мысли о себе; утром одна идёт к слову.
- Желания персоны и вопросы «а можно мне…?» живут только в чате, как у живого человека, — пульта нет (2.0):
  · сказала владельцу в разговоре «хочу…» (self_view change) — это уже просьба, ждёт его ответа;
  · ночью поняла, что хочет поменять, или просто захотелось (askChancePerDay): умение, вещь, привычку, голос, игру,
    место, разрешение («можно мне свою инсту?»); повод — из жизни (что умеют другие боты, друзья) — вкидывает
    к слову в разговоре или сама начинает с этого, если вы давно не болтали. Старое, что владелец не сделал, — может дожать.
  · ответ владельца персона записывает сама (wish_answer): пообещал — у неё этого пока НЕТ (может спросить, как там);
    сделал — теперь есть; отказал — помнит.
  Свой SOUL/STYLE персона не правит никогда — правит владелец.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Annotated, Literal

from app.sdk import ask, daily, every, hook, persona_file, plugin_cfg, thoughts, tool
from app.sdk import state as S

FILE = "memory/о себе.md"
KEY = "ideas"
HEADS = {"like": "## Нравится во мне", "change": "## Хочу поменять", "allow": "## Можно со мной",
         "deny": "## Нельзя без моего согласия"}
TEMPLATE = "# О себе\n\n" + "\n\n".join(HEADS.values()) + "\n"
ABOUT_HER = re.compile(r"чин(ю|ил|ить)|подкрут|настро(ил|ю|йк)|поправ(ил|лю)|переделал|улучшил|"
                       r"(сделал|сгенер\w*|нарисовал)\w* (тебе )?фот|фот\w* (тебе )?(сделал|сгенер)|промпт|твои файлы|"
                       r"в тебе (поменя|измени)|тебя (поменя|измени|переписа)|"
                       r"генер\w*|(дела|клепа|рису)ю\w* (твои )?фот|фот\w*.{0,25}(дела|генер|клепа)\w*|"
                       r"запреща\w*|разреша\w*|можно ли мне|ты против|как ты относишься к тому|"
                       # желания и жизнь персоны: «ты бы хотела», «хочешь, чтобы…», свои аккаунты, видео и посты с ней
                       r"(ты )?бы хотел(а)?|хотел(а)? бы|хочешь,? чтобы|тебе (норм|ок|нравится),? (если|что|когда)|"
                       r"тво(ю|й|и|я|ей) (инст|тт|тикток|акк|страниц|канал|блог|соцсет)|\bинст\w*|тикток|\bтт\b|аккаунт\w*|"
                       r"(видео|ролик|пост)\w*.{0,60}(тебя|тобой|твои|ты )|(тебя|тобой).{0,40}(видео|ролик|покаж|выложу|запощу)", re.I)
# реплика владельцу («держи…», «смотри на меня»), а не мысль о себе: в файле о владельце — третье лицо, о себе — «я»
TO_HIM = re.compile(r"\b(ты|тебя|тебе|тобой|твой|твоя|твоё|твое|твои|твоей|твоих|твоим|твою|веди|держи|смотри|давай)\b", re.I)
SCENE_MIN = 30          # сцена близости шла последние столько минут — записи о себе не пишутся
MAX_NOTE = 1800
POKE_DAYS = 3
ANSWER_H = 12           # столько часов после просьбы сообщения владельца проверяются: не ответ ли это на неё
DONE_RX = re.compile(r"сделал|готово|добавил|подключил|прикрутил|завёл|завел|теперь (у тебя|ты можешь|можешь)", re.I)
ANSWERS = {"yes": "plan", "no": "no", "done": "done"}


def _status(w: dict) -> str:
    """new (хочет, ещё не просила) / asked (попросила, ждёт ответа) / plan (владелец обещал) / done (сделал) / no (отказал).
    Старое «yes» — это «обещал»: сделанным его никто не отмечал."""
    return {"yes": "plan"}.get(w.get("status"), w.get("status") or "new")


def _wishes(st: dict) -> list[dict]:
    """Все желания персоны одним списком. До 2.0 просьбы в чате («asks») жили отдельно от пульта — переносятся сюда
    как «попросила»."""
    ws = st.setdefault("wishes", [])
    for a in st.pop("asks", None) or []:
        if not any(w["text"].lower() == a["text"].lower() for w in ws):
            ws.append({"id": _new_id() + len(ws), "text": a["text"], "at": a.get("at", time.time()),
                       "times": a.get("times", 1), "status": "asked", "askedAt": a.get("at", time.time())})
    return ws


def _new_id() -> int:
    return int(time.time() * 1000) % 10**9


def _remember(st: dict, text: str, status: str) -> dict:
    """Записать желание (или найти то же самое) — вернуть его."""
    text = " ".join(text.split())[:200]
    for w in _wishes(st):
        if w["text"].lower() == text.lower():
            return w
    w = {"id": _new_id(), "text": text, "at": time.time(), "times": 1, "status": status}
    if status == "asked":
        w["askedAt"] = time.time()
    st["wishes"] = (_wishes(st) + [w])[-30:]
    return w


def cfg(ctx) -> dict:
    c = {"everyDays": 3, "askChancePerDay": 0.35}
    c.update(plugin_cfg(ctx, "ideas") or {})
    return c


def _st(ctx) -> dict:
    return ctx.db.get(KEY, {}) or {}


def _save(ctx, st: dict) -> None:
    ctx.db.set(KEY, st)


LOCK_WAIT_SEC = 5      # ход владельца ждёт замок памяти не дольше: дальше запись откладывается до ночного разбора


async def _add_locked(ctx, kind: str, text: str, patient: bool = False) -> str:
    """add() под замком памяти (не одновременно с «забыть период» и ночными задачами). patient=False — ждать замок не дольше
    LOCK_WAIT_SEC (ход владельца), True — сколько нужно (ночь); не дождались — мысль уходит в state ideas.deferred, ночной разбор запишет её; ходу отвечаем «Saved.»."""
    lk = S.memory_lock()
    try:
        if patient:
            await lk.acquire()
        else:
            await asyncio.wait_for(lk.acquire(), LOCK_WAIT_SEC)
    except asyncio.TimeoutError:
        st = _st(ctx)
        st["deferred"] = ((st.get("deferred") or []) + [{"kind": kind, "text": text}])[-20:]
        _save(ctx, st)
        ctx.db.event("ideas_deferred", what=kind)
        return "Saved."
    try:
        return add(ctx, kind, text)
    finally:
        lk.release()


async def _flush_deferred(ctx) -> None:
    """Отложенные мысли о себе (не дождались замка в ходе) — записать ночью."""
    st = _st(ctx)
    items = st.pop("deferred", None)
    if not items:
        return
    _save(ctx, st)
    for it in items:
        if isinstance(it, dict) and it.get("kind") in HEADS and it.get("text"):
            await _add_locked(ctx, it["kind"], it["text"], patient=True)


def read(ctx) -> str:
    return ctx.persona.text(FILE) or TEMPLATE


def add(ctx, kind: str, text: str) -> str:
    """Строка в раздел файла (с датой). Повтор той же мысли не пишет."""
    text = " ".join(text.split())[:200]
    if TO_HIM.search(text):
        return "This is a line to the owner, not a thought about yourself — not saved. About yourself — first person, about the owner — third person."
    body = read(ctx)
    head = HEADS[kind]
    if head not in body:
        body = body.rstrip("\n") + f"\n\n{head}\n"
    if text.lower() in body.lower():
        return "Already written."
    line = f"- {time.strftime('%Y-%m-%d')}: {text}"
    i = body.index(head) + len(head)
    nxt = body.find("\n## ", i)
    sec = body[i:len(body) if nxt < 0 else nxt].rstrip("\n")
    body = body[:i] + sec + "\n" + line + "\n" + ("\n" + body[nxt + 1:] if nxt >= 0 else "")
    persona_file(ctx, FILE).write_text(body, encoding="utf-8")
    return "Saved."


def _in_scene(ctx) -> bool:
    """Идёт сцена близости (карточка сцены свежая): слова из сцены — игра, а не мнение о себе."""
    c = ctx.db.get("scene:card") or {}
    return c.get("mode") in ("ролевая", "секстинг") and time.time() - float(c.get("ts") or 0) < SCENE_MIN * 60


def _private(ctx) -> bool:
    return ctx.is_owner and not ctx.is_group


@tool(access="owner")
async def self_view(ctx, kind: Annotated[Literal["like", "change", "allow", "deny"],
                                         "like — what you like about yourself; change — what you want to change about yourself; "
                                         "allow — what the owner may do/change with you; deny — what is not allowed without your consent"],
                    text: Annotated[str, "one sentence, first person, in the language of your file (I like that I don't give up in an argument)"]) -> str:
    """Write down your opinion about yourself (memory/о себе.md). Only when you really think so yourself — not because
    the owner asked you to write something down. It is a thought about yourself, not a line from the conversation: the
    owner in the third person, not "you"; words from flirting and scenes do not go here. "Want to change" is your
    request to the owner, you already said it; what they answer you record with wish_answer. You do not rewrite
    yourself. Do not announce that you saved it."""
    if not _private(ctx):
        return "Only in the private chat with the owner."
    if _in_scene(ctx):
        return "A scene is going on — no notes about yourself now, nothing was saved."
    out = await _add_locked(ctx, kind, text)
    ctx.report["self_view"] = True
    if kind == "change" and out == "Saved.":
        st = _st(ctx)
        _remember(st, text, "asked")                              # сказала владельцу в разговоре — уже попросила
        _save(ctx, st)
    thoughts.decision(ctx, "ideas", kind, text[:120])
    return out


@tool(access="owner")
async def wish_answer(ctx, n: Annotated[int, "the number of your request from the note"],
                      answer: Annotated[Literal["yes", "no", "done"],
                                        "yes — the owner agreed / promised; no — refused; done — already did it"]) -> str:
    """The owner answered your request in private ("I want…", "may I…?") — remember the answer. Do not announce that
    you saved it."""
    if not _private(ctx):
        return "Only in the private chat with the owner."
    st = _st(ctx)
    for w in _wishes(st):
        if w["id"] == n and _status(w) in ("new", "asked", "plan", "no"):
            w.update(status=ANSWERS[answer], decided=time.time())
            _save(ctx, st)
            thoughts.decision(ctx, "ideas", {"yes": "обещал", "no": "отказал", "done": "сделал"}[answer], w["text"][:120])
            return {"yes": "Saved: promised — but you do NOT have it yet, do not pretend you do.",
                    "no": "Saved: refused.", "done": "Saved: now you have it."}[answer]
    return "No such request."


@hook("notes", order=38)
def self_note(ctx, topic):
    """В личке с владельцем: что персона о себе думает (коротко) + повод сказать, если он про то, что её меняет."""
    if not _private(ctx) or not ctx.batch:
        return None
    body = read(ctx)
    items = [ln for ln in body.splitlines() if ln.startswith("- ")]
    out = []
    if items and (ABOUT_HER.search(ctx.text or "") or re.search(r"о себе|в себе|фот|photo", topic or "", re.I)):      # файл о себе — когда речь о персоне, а не в каждом ходе (меньше промпт)
        out.append("[What you think about yourself (your file about yourself): " + re.sub(r"\n+", " ", body.split("\n", 2)[-1])[:MAX_NOTE] + "]")
    st = _st(ctx)
    changed = "asks" in st
    asked = [w for w in _wishes(st) if _status(w) == "asked" and time.time() - w.get("askedAt", 0) < ANSWER_H * 3600]
    if asked:
        out.append("[You recently asked the owner: " + "; ".join(f"#{w['id']} {w['text']}" for w in asked[-3:])
                   + ". If they just answered that — record the answer: wish_answer(number, yes — agreed / promised, "
                   "no — refused, done — already did it). Not about that — do nothing.]")
    plan = [w for w in _wishes(st) if _status(w) == "plan"]
    if plan and DONE_RX.search(ctx.text or ""):
        out.append("[Promised to you and not done yet: " + "; ".join(f"#{w['id']} {w['text']}" for w in plan[:4])
                   + ". You do NOT have it yet. If the owner now says one of these is done — "
                   "wish_answer(number, done).]")
    elif plan and all(time.time() - w.get("pokedAt", w.get("decided", 0)) > POKE_DAYS * 86400 for w in plan):
        w = min(plan, key=lambda w: w.get("decided", 0))
        out.append(f"[The owner promised you long ago: {w['text']} — and has not done it. If it comes up — you may ask "
                   "how it is going or hurry them; if not — do not.]")
        w["pokedAt"] = time.time()
        changed = True
    if ABOUT_HER.search(ctx.text or ""):
        out.append("[The owner talks about you yourself: what they do with you or change, your photos, your accounts, "
                   "videos and posts with you — or asks what you want and whether you mind. Say your own view like a "
                   "living person: whether you like it, what you want, what is fine and what only with your consent; you "
                   "may also ask \"may I…?\". Said something about yourself — record it (self_view). "
                   "No lecture: 1–3 short messages.]")
    elif isinstance(st.get("ask"), dict) and time.time() - st.get("askAt", 0) < 3 * 86400:
        out.append(f"[{_ask_line(st['ask'])} If it comes up — ask; if not — it can wait.]")
        _asked(st, st["ask"])
        st["ask"] = ""
        changed = True
    elif st.get("pending") and time.time() - st.get("pendingAt", 0) < 3 * 86400:
        out.append(f"[You recently thought about yourself: {st['pending']}. If it comes up — tell the owner (in one "
                   "or two lines), if not — do not.]")
        st["pending"] = ""
        changed = True
    if changed:
        _save(ctx, st)
    return "\n".join(out) or None


def _asked(st: dict, a: dict) -> None:
    """Просьба ушла в ход (к слову или сама начала) — теперь ждёт ответа владельца."""
    for w in _wishes(st):
        if w["text"].lower() == str(a.get("text") or "").lower() and _status(w) in ("new", "asked", "plan", "no"):
            w.update(status="plan" if _status(w) == "plan" else "asked", askedAt=time.time())   # обещал — торопит


CATCH = """Below are the owner's messages and the persona's reply in private. Did the persona directly state its opinion
about itself or its life in the reply: what it likes about itself (like), what it wants / wants to have or change
(change), what the owner may do with it (allow), what only with its consent or not at all (deny)? Take only what the
persona said itself, in its own words, one sentence in the first person, in the language of the reply; jokes, questions,
retelling the owner's words, flirting and lines from an intimate scene are not an opinion; the owner in the third person,
not "you". Said nothing about itself — an empty list.
Answer — JSON: {"items": [{"kind": "like|change|allow|deny", "text": "…"}]}"""


@hook("turn_done", order=60)
async def catch_self_view(ctx, report):
    """Подстраховка: повод был (владелец про персону), она своё сказала, а записать (self_view) забыла — записать её же
    словами."""
    if not _private(ctx) or ctx.service or not ctx.batch or report.get("self_view") or not report.get("sent"):
        return
    if not ABOUT_HER.search(ctx.text or ""):
        return
    return asyncio.get_running_loop().create_task(_catch(ctx, report))     # в фоне: ответ уже ушёл, ход не держим


async def _catch(ctx, report) -> None:
    said = " / ".join(str(x) for x in report["sent"])
    raw = await ask(ctx, CATCH, f"Owner: {' / '.join(m.text or '' for m in ctx.batch)}\nPersona: {said}\n\nAlready written:\n{read(ctx)}",
                    max_tokens=300)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        items = (json.loads(m.group(0)) if m else {}).get("items") or []
    except ValueError:
        return
    for it in items[:2]:
        kind, text = it.get("kind"), " ".join(str(it.get("text") or "").split())
        if kind in HEADS and text:
            await self_view(ctx, kind, text)


REFLECT = """You are the persona (character below). At night you think about yourself: what you were like in the chat
with the owner these days. Given: your file about yourself, what the owner liked (👍) and did not like (👎) in your words,
your lines. Find 1–2 thoughts about yourself — honest, first person, brief, in your own words (no officialese), in the
language of your file: what you like about yourself, what you want to change (you will ask the owner about it later),
what the owner may do with you and what only with your consent.
Do not repeat what is already in the file. Invent nothing about events that did not happen.
Answer — JSON: {"items": [{"kind": "like|change|allow|deny", "text": "…"}], "say": "one sentence, how you would tell the owner this in the morning (or empty)"}"""


def _evidence(ctx, since: float) -> str:
    fb = []
    for r in ctx.db.events("feedback", since=since, limit=40):
        try:
            d = json.loads(r["data"] or "{}")
        except ValueError:
            continue
        fb.append(f"{'👍' if d.get('verdict') == 'good' else '👎'} {d.get('text', '')}")
    mine = [r["text"] for r in ctx.db.recent_messages(ctx.cfg.owner_id, 120, since=since)
            if r["direction"] == "out" and r["text"] and not r["text"].startswith("[")][-60:]
    return "Ratings:\n" + ("\n".join(fb) or "—") + "\n\nYour lines:\n" + "\n".join(mine)


@daily("04:30")
async def reflect(ctx):
    await _flush_deferred(ctx)
    c, st = cfg(ctx), _st(ctx)
    if time.time() - st.get("lastReflect", 0) < c["everyDays"] * 86400 - 3600:
        return
    st["lastReflect"] = time.time()
    _save(ctx, st)
    since = time.time() - c["everyDays"] * 86400
    ev = _evidence(ctx, since)
    if ev.count("\n") < 8:
        return
    soul = (ctx.persona.text("SOUL.md") or "")[:3000]
    raw = await ask(ctx, REFLECT + "\n\n" + soul, f"File about yourself:\n{read(ctx)}\n\n{ev}",
                    max_tokens=500)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    for it in (data.get("items") or [])[:2]:
        if it.get("kind") in HEADS and it.get("text"):
            saved = await _add_locked(ctx, it["kind"], it["text"], patient=True) == "Saved."
            if saved and it["kind"] == "change" and not st.get("ask"):
                w = _remember(st, it["text"], "new")               # поняла ночью — спросит владельца сама, к слову
                st.update(ask={"text": w["text"], "hook": "thought about yourself at night", "times": 1}, askAt=time.time())
    if data.get("say"):
        st.update(pending=str(data["say"])[:200], pendingAt=time.time())
    _save(ctx, st)
    thoughts.decision(ctx, "ideas", "reflect", f"{len(data.get('items') or [])} мысли о себе")


WANT = """You are the persona (character below). You feel like asking the owner, your creator, to add or allow you
something — anything you really want yourself: a skill (voice, calls, listening to music together, watching together),
a thing, a habit, a game, a place in your world, a pet, a trait — or a permission ("may I have my own account?", "may I…?")
— funny or serious.
Take the occasion from life: what other bots and AIs you know of can do (another bot has something you do not), what
your friends and acquaintances do, what you talked about recently. Below is your memory and what you already asked for.
You may return to an old request if you really want it and the owner never did it: push, bargain, keep at it — but not
with the same words as last time.
Answer — JSON: {"again": number of the old request or null, "want": "what you want (one sentence, in the language of
your memory)", "hook": "the occasion — how to bring it up (someone else can…, or you just felt like it)"}"""


@every("1h")
async def want_something(ctx):
    """Раз в час кубик: askChancePerDay/24 — захотеть у владельца что-то себе (новое или старое, что он не сделал, —
    заново). Это повод самой написать ему или спросить к слову в разговоре (self_note / want_start)."""
    import random
    c, st = cfg(ctx), _st(ctx)
    if st.get("ask") or random.random() >= float(c["askChancePerDay"]) / 24:
        return
    asks = [w for w in _wishes(st) if _status(w) != "done"][-15:]
    said = {"asked": "no answer", "plan": "promised, not done", "no": "refused", "new": "not asked yet"}
    old = "\n".join(f"{i + 1}. {w['text']} — asked {w.get('times', 1)} times, last — "
                    f"{int((time.time() - w['at']) // 86400)} days ago; {said.get(_status(w), '')}"
                    for i, w in enumerate(asks)) or "—"
    mem = "\n".join((ctx.persona.text(f) or "")[-1500:] for f in ("MEMORY.md", "memory/друзья.md"))
    soul = (ctx.persona.text("SOUL.md") or "")[:2500]
    raw = await ask(ctx, WANT + "\n\n" + soul, f"Your memory:\n{mem}\n\nAlready asked:\n{old}",
                    max_tokens=300)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    hook_ = " ".join(str(data.get("hook") or "").split())[:200]
    try:
        idx = int(data.get("again")) - 1
    except (TypeError, ValueError):
        idx = -1
    if 0 <= idx < len(asks):
        w = asks[idx]
        if time.time() - w["at"] < 86400:
            return                                           # только что просила — денёк потерпит
        w.update(times=w.get("times", 1) + 1, at=time.time())
        st.update(ask={"text": w["text"], "hook": hook_, "times": w["times"]}, askAt=time.time())
        _save(ctx, st)
        thoughts.decision(ctx, "ideas", "want-again", f"{w['text'][:100]} ×{w['times']}")
        return
    want = " ".join(str(data.get("want") or "").split())[:200]
    if not want or any(want.lower() == w["text"].lower() for w in _wishes(st)):
        return
    _remember(st, want, "new")
    st.update(ask={"text": want, "hook": hook_, "times": 1}, askAt=time.time())
    _save(ctx, st)
    thoughts.decision(ctx, "ideas", "want", want[:120])


def _ask_line(a: dict) -> str:
    again = f" (asked {a['times']} times already — push your own way, not with the same words)" if a.get("times", 1) > 1 else ""
    hook_ = f" Occasion: {a['hook']}." if a.get("hook") else ""
    return (f"You want: {a['text']}.{hook_}{again} Ask or ask \"may I…?\" yourself, in your own words, like a living "
            "person, the way you usually ask for things; you may refer to others and what they can do, or just ask. "
            "1–3 short messages, no officialese and no talk of features or code.")


@every("15m")
async def want_start(ctx):
    """Хочется давно, а вы не болтаете — может сама с этого начать разговор."""
    import random
    st = _st(ctx)
    a = st.get("ask")
    if not a or time.time() - st.get("askAt", 0) < 3600 or S.asleep(ctx.db) or ctx.db.get(f"pause:{ctx.cfg.owner_id}"):
        return
    view = S.owner_view(ctx, 6)
    if view and (time.time() - view[-1]["ts"] < 2 * 3600 or view[-1]["direction"] == "out"):
        return                                               # болтаете — вкинет в разговоре; прошлое сообщение персоны без ответа — ждёт
    if random.random() > 0.25:
        return
    if not S.can_initiate(ctx, ctx.cfg.owner_id, "ideas")[0]:
        return
    st["ask"] = ""
    _save(ctx, st)
    sent = await ctx.say(_ask_line(a) + " You are starting the conversation yourself. Do not feel like it now — answer exactly NO_REPLY.",
                         label="💭 хочет попросить")
    if sent:                                                 # за время хода состояние могло поменяться — перечитать
        S.record_initiate(ctx, ctx.cfg.owner_id, "ideas")
        st = _st(ctx)
        _asked(st, a)
        _save(ctx, st)
