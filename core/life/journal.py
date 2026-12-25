"""Дневник дня — общая память всех чатов персоны.

Раз в 2 мин: в чатах, где разговор притих (≥ 2 мин тишины) или копится давно (≥ 15 мин), свежие сообщения сжимаются
одним вызовом модели в 0–2 строки от первого лица: «в чате друзей Макс сказал, что настроил меня полегче — я огрызнулась».
Каждая строка помечена private (личное с владельцем / доверенное по секрету) — такие видны только в чате с владельцем.
Лента подставляется в каждый ход в ЛЮБОМ чате (кроме строк про этот же чат) — персона помнит свой день целиком и может
переносить новости из чата в чат. Лежит в state «journal» и файлом memory/день-<дата>.md (можно читать и править).
Конфиг behavior.journal: {"enabled": true, "lines": 18, "maxChats": 6}.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from zoneinfo import ZoneInfo

from app.llm.base import ChatRequest, LLMError
from app.persona import persona_file
from app.render import NOT_ME, addressee, media_text, short
from app.skills import every, hook
from app.text import CHAT_LABEL_GROUP, CHAT_LABEL_PRIVATE
from app.timeutil import clock, day_label
from core.debug import thoughts
from core.life import state as S

PROMPT = """You are {name}. You keep a short diary of your day. Below are fresh messages from your chats (each chat
separately; "you" is you). For each chat write 0–2 lines in the first person, short and human: what happened, who
said/asked what, what you answered, what is worth remembering (news, plans, agreements, jokes, who went at whom). Empty
small talk with no point — 0 lines. Each line is ONE sentence, at most 200 characters. Write each line in the language of that chat.
In every sentence say who did it: "I wrote to <name> first and asked…", "<name> wrote to me and asked…", "{owner} asked
me…". Never without a subject ("Wrote to <name>", "Asked…") — later nobody can tell who wrote to whom. Who started the
conversation — only as the chat's "started:" line says; if it says the conversation began earlier, do not write who
started it. About yourself — in the same grammatical form as your own lines (see "your earlier lines here", form
only — never write about their content). Only lines marked "you" are yours. What {owner} or anyone else wrote is theirs — "{owner}
answered…", never "I answered…"; if you wrote nothing in a chat, do not write what you did there. Names — as in the chat. Do not invent anything and do not read ambiguity in the worst
way: understand slang and abbreviations as people in that chat use them; not sure what was meant — stay close to the
text or skip it.
private = true if the line is about {owner}'s personal matters (their affairs, work, health, money, plans, relationships,
secrets, what they confided in you) or something a person told you in secret. Everything else (what happened in groups,
your mood, what you did) — false.
"Name → Whom" — whom the message is addressed to (by reply, @username); "→ probably Whom" — a guess.
{not_me}
{no_record}
Return STRICTLY JSON: {{"entries": [{{"chat": <chat id>, "text": "...", "private": false, "mine": false}}]}}
"mine": true if the entry describes something you did yourself (answered, wrote, joked…); false if it only reports what others said or did."""


def own_lines(ctx, chat: int, before: float, n: int = 3) -> list[str]:
    """Её последние исходящие в ЭТОМ же чате раньше куска: образец формы речи о себе (не новости). Из других чатов не
    берём: личное владельца не должно перетечь в запись про группу. Длиннее 25 знаков, без медиа, каждая ≤ 160 знаков."""
    out: list[str] = []
    for r in ctx.db.conn.execute("SELECT text, media FROM messages WHERE chat_id=? AND direction='out' AND ts<? "
                                 "ORDER BY ts DESC LIMIT 50", (chat, before)):
        t = " ".join((r["text"] or "").split())
        if r["media"] or len(t) <= 25:
            continue
        out.append(t[:160])
        if len(out) >= n:
            break
    return out[::-1]


MAX_LEN = 300     # длиннее — запись не пишем целиком (обрывок хуже отсутствия)
DEDUP_SEC = 6 * 3600


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def strip_author(text: str, names) -> str:
    """Срезает ведущее «<имя>:» — модель иногда начинает запись с имени автора строки. Имена — участников куска
    (структурно: сравнение с известными именами, а не разбор слов)."""
    head, sep, rest = text.partition(":")
    h = head.strip().casefold()
    if sep and rest.strip() and h and any(h == n or h == n.split()[0] for n in names if n):
        return rest.strip()
    return text


def seen_recently(ctx, chat: int, text: str, label_: str, tz: str, now: float) -> bool:
    """Та же запись (по нормализованному тексту) в этом чате за последние 6 ч — в state или в файле дня."""
    key = _norm(text)
    if any(e["chat"] == chat and now - e["ts"] < DEDUP_SEC and _norm(e["text"]) == key for e in (ctx.db.get("journal", []) or [])):
        return True
    cur = ctx.persona.text(f"memory/день-{S.day(tz, now)}.md") or ""
    mins = int(S.hm(tz, now)[:2]) * 60 + int(S.hm(tz, now)[3:5])
    for ln in cur.splitlines():
        m = re.match(rf"- (?:(\d{{4}}-\d{{2}}-\d{{2}}) )?(\d\d):(\d\d) {re.escape(label_)}: (.*?)(?: \[private\])?$", ln)
        if not m or _norm(m[4]) != key:
            continue
        if m[1]:                                   # полное время события — сравниваем точно
            at = _line_dt(tz, m[1], m[2], m[3])
            if at is not None and 0 <= now - at < DEDUP_SEC:
                return True
        elif 0 <= mins - (int(m[2]) * 60 + int(m[3])) < DEDUP_SEC // 60:
            return True
    return False


def _line_dt(tz: str, day: str, hh: str, mm: str) -> float | None:
    try:
        d = dt.date.fromisoformat(day)
        return dt.datetime(d.year, d.month, d.day, int(hh), int(mm), tzinfo=ZoneInfo(tz)).timestamp()
    except ValueError:
        return None


def _cfg(ctx) -> dict:
    return ctx.cfg.get("behavior.journal") or {}


def label(ctx, chat: int) -> str:
    if chat == ctx.cfg.owner_id:
        return CHAT_LABEL_PRIVATE.format(name=S.owner_name(ctx))
    name = short(ctx.cfg.who(chat))
    return CHAT_LABEL_GROUP.format(name=name) if chat < 0 else CHAT_LABEL_PRIVATE.format(name=name)


def entries(ctx, hours: float = 24) -> list[dict]:
    since = time.time() - hours * 3600
    return [e for e in (ctx.db.get("journal", []) or []) if e["ts"] > since]


def _write_file(ctx, new: list[dict]) -> None:
    tz = S.his_tz(ctx)
    rel = f"memory/день-{S.day(tz)}.md"
    cur = ctx.persona.text(rel) or f"# Day {S.day(tz)}\n\nShared memory of all chats ([private] — the owner's personal matters, not told to others).\n\n"
    # файл назван по дню записи, а событие могло быть вчера вечером (запись после полуночи): время в строке — полное
    persona_file(ctx, rel).write_text(cur + "".join(f"- {S.day(tz, e['ts'])} {S.hm(tz, e['ts'])} {e['label']}: {e['text']}{' [private]' if e['private'] else ''}\n" for e in new),
                                     encoding="utf-8")


GAP = 3 * 3600   # тише стольких часов перед сообщением — с него начался новый разговор


def started(ctx, chat: int, rows, oname: str) -> str:
    """Кто начал разговор — фактом из базы, а не догадкой модели по куску: кусок дневника часто середина разговора,
    и модель писала «я написала первой» и «он написал первым» про один и тот же разговор."""
    first = rows[0]
    prev = ctx.db.conn.execute("SELECT ts FROM messages WHERE chat_id=? AND ts<? ORDER BY ts DESC LIMIT 1",
                               (chat, first["ts"])).fetchone()
    if prev and first["ts"] - prev["ts"] < GAP:
        return "started: earlier (this is the continuation of a conversation)"
    who = "you" if first["direction"] == "out" else (oname if chat == ctx.cfg.owner_id or first["sender_id"] == ctx.cfg.owner_id
                                                     else short(ctx.cfg.who(first["sender_id"] or chat)))
    return f"started: here — the first message is by {who}"


@every("2m")
async def journal_tick(ctx):
    from core.life import memlock
    c = _cfg(ctx)
    if not c.get("enabled", True):
        return
    now = time.time()
    e0 = memlock.epoch()                           # стёрли период, пока ждали модель, — результат выбросим
    cur = ctx.db.get("journal:cursor", {}) or {}
    from core.chat.memes import source_chats
    skip = source_chats(ctx)
    chats = [r[0] for r in ctx.db.conn.execute(
        "SELECT chat_id FROM messages WHERE ts>? GROUP BY chat_id ORDER BY MAX(ts) DESC", (now - 6 * 3600,))]
    todo = []
    for chat in chats:
        if chat in skip:
            continue
        since = max(cur.get(str(chat), 0), now - 6 * 3600)
        rows = ctx.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND ts>? ORDER BY ts", (chat, since)).fetchall()
        if not rows:
            continue
        quiet = now - rows[-1]["ts"] >= 120
        old = now - rows[0]["ts"] >= 15 * 60
        if quiet or old or len(rows) >= 40:
            todo.append((chat, rows[-40:]))
        if len(todo) >= c.get("maxChats", 6):
            break
    if not todo:
        return
    tz = S.his_tz(ctx)
    oname = S.owner_name(ctx)
    parts = []
    names: dict[int, set[str]] = {}
    for chat, rows in todo:
        lines = []
        nm = names.setdefault(chat, {oname.casefold(), str(ctx.cfg.get("persona.name") or "").casefold(), "you", "i"})
        for r in rows:
            who = "you" if r["direction"] == "out" else (oname if r["sender_id"] == ctx.cfg.owner_id or (chat == ctx.cfg.owner_id)
                                                         else short(ctx.cfg.who(r["sender_id"] or chat)))
            nm.add(who.casefold())
            if chat < 0 and (to := addressee(ctx.db, ctx.cfg, r, getattr(getattr(ctx.channel, "me", None), "id", None))):
                who += f" → {to}"
            body = " ".join(((r["text"] or "") + " " + media_text(r["media"], ctx.cfg.owner_id, ctx.cfg.owner_id)).split())[:220]
            if body:
                lines.append(f"  {S.hm(tz, r['ts'])} {who}: {body}")
        if lines:
            own = own_lines(ctx, chat, rows[0]["ts"])
            here = ("\n  your earlier lines here (form only, not news): " + " / ".join(f"«{t}»" for t in own)) if own else ""
            parts.append(f"=== chat {chat} ({label(ctx, chat)}) ===\n{started(ctx, chat, rows, oname)}{here}\n" + "\n".join(lines))
    async with memlock.lock():                     # замок — только на запись; модель (ниже) — снаружи
        if memlock.epoch() != e0:
            return
        cur = ctx.db.get("journal:cursor", {}) or {}
        for chat, rows in todo:
            cur[str(chat)] = rows[-1]["ts"]
        ctx.db.set("journal:cursor", cur)
    if not parts:
        return
    try:
        r = await ctx.engine.llm.chat(ChatRequest(
            system=PROMPT.format(name=ctx.cfg.get("persona.name", "the persona"), owner=oname, not_me=NOT_ME, no_record=S.NO_RECORD),
            messages=[{"role": "user", "content": "\n\n".join(parts)}], max_tokens=4000), role="service")
        m = re.search(r"\{.*\}", r.text or "", re.S)
        data = json.loads(m.group(0)) if m else {}
    except (LLMError, ValueError) as e:
        ctx.db.event("job_error", job="journal", error=str(e)[:200])
        return
    async with memlock.lock():
        if memlock.epoch() != e0:
            ctx.db.event("suppressed", what="journal_forgotten", n=len(todo))
            return
        _apply(ctx, data, todo, names, tz, now)


def _apply(ctx, data: dict, todo: list, names: dict, tz: str, now: float) -> None:
    """Записи модели → state и файл дня (под замком памяти)."""
    ids = {chat for chat, _ in todo}
    wrote = {chat for chat, rows in todo if any(r["direction"] == "out" for r in rows)}
    last = {chat: rows[-1]["ts"] for chat, rows in todo}
    new = []
    for e in data.get("entries") or []:
        try:
            chat = int(e.get("chat"))
        except (TypeError, ValueError):
            continue
        text = " ".join(str(e.get("text") or "").split())
        if chat in ids and len(text) > MAX_LEN:            # обрубок хуже, чем ничего
            ctx.db.event("suppressed", what="journal_long", chat=chat, n=len(text))
            continue
        if chat in ids:
            text = strip_author(text, names.get(chat, ()))
        if chat in ids and text and (seen_recently(ctx, chat, text, label(ctx, chat), tz, now)
                                     or any(n["chat"] == chat and _norm(n["text"]) == _norm(text) for n in new)):
            ctx.db.event("suppressed", what="journal_dup", chat=chat, text=text[:120])
            continue
        if chat in ids and text and chat not in wrote and e.get("mine") is True:
            # её строк в куске нет, а модель пометила запись как её действие — чужое действие, приписанное себе
            ctx.db.event("suppressed", what="journal_self", chat=chat, text=text[:120])
            continue
        if chat in ids and text:
            new.append({"ts": last[chat], "chat": chat, "label": label(ctx, chat), "text": text,
                        "private": bool(e.get("private")) or (chat == ctx.cfg.owner_id and bool(e.get("private", True)))})
    if not new:
        return
    j = [e for e in (ctx.db.get("journal", []) or []) if e["ts"] > now - 3 * 86400] + new
    ctx.db.set("journal", j)
    _write_file(ctx, new)
    thoughts.post(ctx, "📓 Дневник: " + " · ".join(f"{e['label']}: {e['text']}{' 🔒' if e['private'] else ''}" for e in new))


@hook("notes", order=4)
def journal_note(ctx, topic):
    if not _cfg(ctx).get("enabled", True):
        return None
    mine = ctx.is_owner and not ctx.is_group
    tz = S.his_tz(ctx)
    day = entries(ctx)
    rows = [e for e in day if e["chat"] != ctx.chat_id and (mine or not e["private"])][-int(_cfg(ctx).get("lines", 18)):]
    if not rows:
        return None
    now = clock()                       # часы персоны со сдвигом переигровки, как at() для пустой метки
    body = "\n".join(f"  {day_label(tz, e['ts'], now)} {S.hm(tz, e['ts'])} {e['label']}: {e['text']}" for e in rows)
    # что уже было в ЭТОМ чате — иначе после паузы история короткая, и персона снова «рассказывает новость», которую уже рассказала
    here = [e for e in day if e["chat"] == ctx.chat_id and e["ts"] > rows[0]["ts"]][-8:]
    told = ("\nAlready here, in this chat (you have told or discussed it — do not bring it up again):\n"
            + "\n".join(f"  {day_label(tz, e['ts'], now)} {S.hm(tz, e['ts'])} {e['text']}" for e in here)) if here else ""
    tail = ("" if mine else f" About {S.owner_name(ctx)} only general things here — you do not tell others their "
            "personal matters.")
    return ("[Your day — what happened in your other chats (time by the owner's clock). You remember it yourself: you may "
            "mention it where it fits, carry news from one chat to another, joke about it, ask. Each piece of news once: if "
            "it is already in this conversation or below in \"already here\", do not return to it yourself. Do not retell "
            "everything and do not quote word for word; what is not here — do not invent." + tail + "\n" + body + told + "]")
