"""Обещания: персона пообещала владельцу что-то на потом — в это время сама вспоминает.

- После ответа персоны в личке с владельцем: в её словах обещание со сроком («в обед пришлю», «вечером покажу»,
  «завтра расскажу», «днём будет») — модель (models.service) достаёт что и через сколько минут. Записывается в db «promises».
- Пока срок не настал — пометка, только если владелец сам заговорил об этом (фото, «когда», «обещала»): иначе персона
  напоминает сама каждый ход. В срок — вспоминает сама (ниже).
- Срок настал (персона не спит, личка владельца не на паузе) — служебный ход в его личку: сделать (фото — отправить),
  напомнить или честно сказать, что не вышло; уже сделала / не к месту — NO_REPLY. Одно обещание — один раз.
Выключен плагин — ничего этого нет: обещания персона помнит только из истории чата, как раньше.
"""
from __future__ import annotations

import json
import re
import random
import time

from app.sdk import ask, every, hook, plugin_cfg, signal, thoughts
from app.sdk import state as S

KEY = "promises"
LATER = re.compile(r"\b(завтра|послезавтра|в обед|после обеда|днём|днем|вечером|утром|ночью|позже|потом|через \S+|"
                   r"в \d{1,2}(:\d\d)?|после (пар|палочек|работы|урока|сна)|как (проснусь|приду|вернусь|освобожусь)|"
                   r"tomorrow|tonight|later|in the (morning|evening|afternoon)|after (class|work|lunch))\b", re.I)
WILL = re.compile(r"\b(пришлю|скину|кину|покажу|отдам|расскажу|напишу|отправлю|будет тебе|сделаю|обещаю|обещал|"
                  r"закроем|i'?ll|will send|will show|promise)\b", re.I)

EXTRACT = """You analyse the persona's ({name}) lines to the owner. It is now {now} ({day}) for the persona.
Is there a promise to the owner to do something LATER with a deadline (send a photo, show, tell, write)?
A refusal, a joke, a "maybe" without a promise or "right now" — is not a promise.
Answer strictly JSON: {{"promise": true|false, "what": "what was promised, briefly, in the third person, in the language of the lines",
"in_minutes": in how many minutes from now the deadline is (lunch ≈ 13:00, evening ≈ 19:00, morning ≈ 9:00, afternoon ≈ 13:00, later ≈ 120)}}"""


def cfg(ctx) -> dict:
    c = {"maxHours": 48, "graceMin": 20}
    c.update(plugin_cfg(ctx, KEY) or {})
    return c


def _st(ctx) -> dict:
    return ctx.db.get(KEY, {}) or {}


def _save(ctx, st: dict) -> None:
    ctx.db.set(KEY, st)


def _his_dm(ctx) -> bool:
    return ctx.is_owner and not ctx.is_group


def looks_like_promise(text: str) -> bool:
    return bool(LATER.search(text or "") and WILL.search(text or ""))


@hook("turn_done", order=50)
async def catch(ctx, report):
    """Ответ персоны владельцу — есть обещание на потом? Записать со сроком."""
    if not _his_dm(ctx) or ctx.service:
        return
    said = [s for s in report.get("sent") or [] if s and not s.startswith("[")]
    text = " / ".join(said)
    if not looks_like_promise(text):
        return
    tz = S.her_tz(ctx)
    raw = await ask(ctx, EXTRACT.format(name=ctx.cfg.get("persona.name", "the persona"), now=S.hm(tz), day=S.day(tz)),
                    "The persona's lines:\n" + text, max_tokens=200)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
        mins = int(data.get("in_minutes") or 0)
    except (ValueError, TypeError):
        return
    what = " ".join(str(data.get("what") or "").split())[:160]
    if not data.get("promise") or not what or not 5 <= mins <= cfg(ctx)["maxHours"] * 60:
        return
    st = _st(ctx)
    items = [p for p in st.get("items", []) if p["status"] == "open"]
    if any(p["what"].lower() == what.lower() for p in items):
        return
    items.append({"what": what, "said": text[:200], "at": time.time(), "due": time.time() + mins * 60, "status": "open",
                  "asked": time.time() - (ctx.db.get(f"owner_asked:{ctx.chat_id}") or 0) < 600})   # просили в последние минуты (метку ставит ядро)
    st["items"] = items[-10:]
    _save(ctx, st)
    thoughts.decision(ctx, "promises", "remember", f"{what} — через {mins} мин")


def open_items(ctx) -> list[dict]:
    return [p for p in _st(ctx).get("items", []) if p["status"] == "open"]


ABOUT = re.compile(r"обещ|долг|фот|фотк|скин|кин[уь]|пришл|покаж|когда|ну\s*\?|жду|забыл|promis|photo|send|when", re.I)


@hook("notes", order=10)
def promise_note(ctx, topic):
    """В разговоре с владельцем: что персона обещала — только когда он сам об этом (фото, «когда», «ты обещала»).
    Иначе персона начинает напоминать сама каждый ход («долг помню, не расслабляйся») — это уже не память, а зудение."""
    if not _his_dm(ctx) or not ctx.batch or not ABOUT.search(ctx.text or ""):
        return None
    tz = S.her_tz(ctx)
    items = [p for p in open_items(ctx) if time.time() < p["due"]]
    if not items:
        return None
    return ("[You promised the owner (not due yet): " + "; ".join(f"{p['what']} — by {S.hm(tz, p['due'])}" for p in items)
            + ". The owner brought it up — answer to the point; doing it earlier is fine, cancelling — say so honestly. "
            "Do not remind about it yourself and do not keep repeating that you remember.]")


@signal(order=12)
def promise_signal(ctx):
    """v2: то же, что promise_note, фактом — только когда владелец сам об этом."""
    if not _his_dm(ctx) or not ctx.batch or not ABOUT.search(ctx.text or ""):
        return None
    tz = S.her_tz(ctx)
    items = [p for p in open_items(ctx) if time.time() < p["due"]]
    return ("you promised them (not due yet; they brought it up): "
            + "; ".join(f"{p['what']} — by {S.hm(tz, p['due'])}" for p in items)) if items else None


TIMED = re.compile(r"\b(?:в|к|at|by)\s*\d{1,2}(?::\d\d)?\b|\b\d{1,2}:\d\d\b", re.I)   # час назван: «в 7», «at 18:30»
PHOTO = re.compile(r"фот|селфи|сним|photo|pic", re.I)   # откровенные просьбы — words.md «## nude_ask»


@every("5m")
async def keep(ctx):
    """Срок настал — вспомнить и решить самой."""
    now = time.time()
    due = [p for p in open_items(ctx) if now >= p["due"]]
    if not due or S.asleep(ctx.db) or ctx.db.get(f"pause:{ctx.cfg.owner_id}"):
        return
    p = due[0]
    timed = bool(TIMED.search(f"{p['said']} {p['what']}"))      # назвала час — пишет и в тихие часы; «потом/завтра» — нет
    reason = "promise_timed" if timed else "promise"
    if not ((p.get("asked") and S.core_initiate_ok(ctx, ctx.cfg.owner_id, "asked")[0])      # просил сам — ядро пускает мимо лимитов
            or S.can_initiate(ctx, ctx.cfg.owner_id, reason)[0]):
        return                                      # повторим через 5 минут
    st = _st(ctx)
    for q in st.get("items", []):
        if q["at"] == p["at"]:
            q["status"] = "done"
    _save(ctx, st)
    late = now - p["due"] > cfg(ctx)["graceMin"] * 60
    thoughts.decision(ctx, "promises", "due", p["what"][:120])
    nude = ctx.persona.words("nude_ask")
    photo = bool(PHOTO.search(p["what"]) or (nude and nude.search(p["what"])))
    if photo:                                   # обещала фото — на этот ход открыть персоне и «флирт» (галерея сама решит)
        ctx.db.set("flirt:allow", {"until": now + 600, "why": "обещание"})
    said = await ctx.say("\n".join([
        f"You promised the owner: {p['what']} (you wrote then: «{p['said']}»)." + (" The deadline has passed." if late else " Now is the time."),
        "Decide yourself, like a living person: do it now (promised a photo — send it), or bring it up your own way, "
        "or honestly say it is not working out and when it will be. No long excuses, 1–3 short messages.",
        "Already did it earlier (visible in the chat) — answer exactly NO_REPLY.",
    ]), label="🤝 обещание")
    if said:
        S.record_initiate(ctx, ctx.cfg.owner_id, reason)
    if photo and not ctx.db.conn.execute(
            "SELECT 1 FROM messages WHERE chat_id=? AND direction='out' AND ts>=? AND text LIKE '[фото%'",
            (ctx.cfg.owner_id, now)).fetchone():
        st = _st(ctx)                           # фото так и не ушло — обещание ещё висит, вспомнит позже (до 3 раз)
        for q in st.get("items", []):
            if q["at"] == p["at"] and q.get("tries", 0) < 2:
                q.update(status="open", due=now + random.randint(60, 120) * 60, tries=q.get("tries", 0) + 1)
                thoughts.decision(ctx, "promises", "later", "фото не ушло — обещание ещё висит")
        _save(ctx, st)


@hook("status", order=40)
def promise_status(ctx):
    items = sorted(open_items(ctx), key=lambda p: p["due"])
    if not items:
        return None
    p = items[0]
    return "🤞 promised", f"{p['what']} · by {S.hm(S.her_tz(ctx), p['due'])}" + (f" (+{len(items) - 1})" if len(items) > 1 else "")
