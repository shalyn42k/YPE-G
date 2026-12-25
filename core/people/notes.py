"""Записная книжка персоны про людей и группы: memory/друзья.md и memory/группы.md (пишутся в paths.state, читаются слоями).

Раздел на каждого: «## Имя · id 123». Владельца здесь нет — про него MEMORY.md.
- В чате с человеком/в группе пометка с тем, что персона о них записала, подставляется сама.
- people_note — дописать (из любого чата: это заметки персоны, не данные владельца). people_recall — вспомнить/поискать.
- Ночью (04:45) — разбор переписок за сутки: что нового узнала о людях и группах (в том числе то, что прочитала молча).
- A line written from a foreign chat ends with « [chat <id>]»; a foreign chat is shown only the lines written from it.
  Files are read and written whole (the persona's ordinary layers); the filtering is in what is shown.
"""
from __future__ import annotations

import json
import re
import time
from typing import Annotated

from app.llm.base import ChatRequest, LLMError
from app.persona import persona_file
from app.render import NOT_ME, addressee
from app.skills import daily, hook, tool
from core.debug import thoughts
from core.life import state as S

# шаблоны новых файлов памяти персоны (её язык; пути — латиницей позже, docs/architecture.md §17)
FILES = {"person": ("memory/друзья.md", "# Друзья и знакомые\n\nЧто я знаю о людях, с которыми общаюсь (кроме владельца — "
                                       "о нём MEMORY.md). Коротко, по пунктам, с датой.\n"),
         "group": ("memory/группы.md", "# Группы\n\nЧаты, где я есть: кто там, о чём говорят, какие там шутки и правила. "
                                       "Коротко, по пунктам, с датой.\n")}
MAX_SECTION = 2500
DATE_HEAD = re.compile(r"^\d{4}-\d{2}-\d{2}\s*[:—–-]?\s*")
MARK = re.compile(r"[ \t]*\[chat (-?\d+)\][ \t]*$", re.M)      # which foreign chat a line was written from
ANY_MARK = re.compile(r"\s*\[chat(?: -?\d+)?\]")                 # a mark is put by code only: cut from incoming text


def _read(ctx, kind: str) -> str:
    return ctx.engine.persona.text(FILES[kind][0], FILES[kind][1])   # never the guest view: it is read to be written back


def _unmarked(text: str) -> str:
    return MARK.sub("", text)


def _visible(ctx, body: str, chat: int | None = None) -> str:
    """The part of a section a chat (default: the turn's) may see, without marks: all of it in the owner's private chat,
    elsewhere only the lines written from this very chat."""
    chat = ctx.chat_id if chat is None else chat
    if chat != ctx.cfg.owner_id:
        body = "\n".join(line for line in body.splitlines() if (m := MARK.search(line)) and int(m[1]) == chat)
    return _unmarked(body)


def _sections(text: str) -> dict[int, tuple[str, str]]:
    """id → (заголовок, тело)."""
    out = {}
    for m in re.finditer(r"^## (.+?) · id (-?\d+)[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S):
        out[int(m.group(2))] = (m.group(1).strip(), m.group(3).strip())
    return out


def section(ctx, chat_or_user: int, chat: int | None = None) -> str:
    """chat — only what this chat may see (default: the whole section)."""
    kind = "group" if chat_or_user < 0 else "person"
    sec = _sections(_read(ctx, kind)).get(chat_or_user)
    if not sec:
        return ""
    return _visible(ctx, sec[1], ctx.cfg.owner_id if chat is None else chat)[-MAX_SECTION:]


def fit(line: str, n: int) -> str | None:
    """Строка не длиннее n: слишком длинную режем по концу предложения; нет такого места — None (обрывок не пишем)."""
    if len(line) <= n:
        return line
    cut = max(line.rfind(c, 0, n) for c in ".!?…")
    return line[:cut + 1] if cut >= n // 2 else None


def append_note(ctx, about: int, text: str, name: str = "", chat: int | None = None) -> str:
    """chat — the chat the lines were learned in (default: the turn's chat)."""
    if about == ctx.cfg.owner_id:
        return "Not about the owner — that goes to MEMORY.md (done automatically at night)."
    kind = "group" if about < 0 else "person"
    name = (name or ctx.cfg.who(about)).replace("\n", " ")[:80]
    # модель часто начинает строку со своей даты — дата ставится кодом (по поясу персоны), своя срезается
    lines = [DATE_HEAD.sub("", l.strip().lstrip("-• ").strip()).strip() for l in str(text).strip().split("\n") if l.strip()]
    lines = [x for l in lines if (x := ANY_MARK.sub("", l).strip())]
    if not lines:
        return "Empty — nothing to write."
    today = S.day(S.her_tz(ctx))
    cur = _read(ctx, kind)
    m = re.search(rf"^## .+? · id {about}\b[^\n]*\n(.*?)(?=^## |\Z)", cur, re.M | re.S)
    src = ctx.chat_id if chat is None else chat
    mark = "" if src == ctx.cfg.owner_id else f" [chat {src}]"
    # a repeat is a line this chat already sees: the owner's — every line, a foreign one — only its own
    have = {DATE_HEAD.sub("", _unmarked(x).strip().lstrip("-• ").strip()).strip().casefold()
            for x in (m.group(1).splitlines() if m else []) if not mark or ((g := MARK.search(x)) and int(g[1]) == src)}
    fresh, seen = [], set()
    for l in lines[:10]:
        l = fit(l, 400)
        if l is None:
            ctx.db.event("suppressed", what="note_long", about=about)
            continue
        k = l.casefold()
        if k not in have and k not in seen:
            fresh.append(l)
            seen.add(k)
    if not fresh:
        return "Saved."                                # такая строка в разделе уже есть
    lines = fresh
    add = "\n".join(f"- {today}: {l}{mark}" for l in lines)
    if m:
        body = m.group(1).rstrip("\n")
        new = cur[:m.start(1)] + (body + "\n" if body else "") + add + "\n\n" + cur[m.end(1):].lstrip("\n")
    else:
        new = cur.rstrip("\n") + f"\n\n## {name} · id {about}\n{add}\n"
    persona_file(ctx, FILES[kind][0]).write_text(new.rstrip("\n") + "\n", encoding="utf-8")
    ctx.db.event("people_note", about=about, n=len(lines))
    return "Saved."


def _here(ctx) -> list[int]:
    """Про кого сейчас речь: собеседник или группа + те, кто пишет в пачке."""
    if not ctx.is_foreign_chat:
        return []
    ids = [ctx.chat_id]
    for m in ctx.batch:
        if m.sender_id and m.sender_id not in ids and m.sender_id != ctx.cfg.owner_id and m.sender_id != ctx.chat_id:
            ids.append(m.sender_id)
    return ids[:4]


@hook("notes", order=3, guest=True)
def people_memory(ctx, topic):
    ids = _here(ctx)
    out = []
    for i in ids:
        sec = section(ctx, i, ctx.chat_id)
        label = ("group «" + ctx.cfg.who(i) + "»") if i < 0 else ctx.cfg.who(i)
        out.append(f"{label} (id {i}):\n{sec}" if sec else f"{label} (id {i}): nothing written yet")
    if not ctx.is_foreign_chat:   # с владельцем: если он упомянул кого-то из записанных — подставить
        for kind in ("person", "group"):
            for i, (name, body) in _sections(_read(ctx, kind)).items():
                first = re.split(r"[ (@·]", name)[0].lower()
                if len(first) >= 3 and first in topic and body:
                    out.append(f"{name} (id {i}):\n{_unmarked(body)[-1200:]}")
        if not out:
            return None
        return "[What you wrote about the people being talked about (your notebook):\n" + "\n\n".join(out[:3]) + "]"
    if not out:
        return None
    return ("[Your notebook about them (memory/друзья.md, memory/группы.md) — this you know and remember:\n" + "\n\n".join(out)
            + "\nLearned something worth keeping (name, who they are, what they do, what you agreed on, shared jokes) — "
              "silently add it with people_note. Do not remember — people_recall; do not invent.]")


@tool(access="guest")
async def people_note(ctx, text: Annotated[str, "what to remember — briefly, 1–3 points, each on a new line, in the language "
                                                  "of your notebook; who did what — in the first person (I asked them…, they "
                                                  "asked me…), not impersonal"],
                      about_id: Annotated[int, "id of the person or group (from the note); 0 — the current person, in a group — the group itself"] = 0) -> str:
    """Write something about a person or a group into your notebook (not about the owner — that is MEMORY.md). Do it
    silently."""
    about = about_id or ctx.chat_id
    if ctx.is_group and about not in (ctx.chat_id, *[m.sender_id for m in ctx.batch]) and about_id:
        # в группе можно про группу и про участников; про чужие чаты — только из лички с владельцем
        if not ctx.db.conn.execute("SELECT 1 FROM messages WHERE chat_id=? AND sender_id=? LIMIT 1", (ctx.chat_id, about)).fetchone():
            return "This person is not in this group — write about those who are here."
    if not ctx.is_owner and about != ctx.chat_id and not ctx.is_group:   # any other id: a person or a group (< 0)
        return "Here you may only write about this person."
    return append_note(ctx, about, text)


@tool(access="guest")
async def people_recall(ctx, query: Annotated[str, "name, username, id or topic"]) -> str:
    """Look up in your notebook what you know about a person or a group."""
    q = query.lower().strip()
    # чужим — только про того, с кем говоришь, и про эту группу, и только строки, записанные из этого чата
    allowed = {ctx.chat_id, *[m.sender_id for m in ctx.batch]} if ctx.is_foreign_chat else None
    hits = []
    for kind in ("person", "group"):
        for i, (name, body) in _sections(_read(ctx, kind)).items():
            if allowed is not None:
                if i not in allowed:
                    continue
                name = ctx.cfg.who(i)                    # the heading in the file may have been written elsewhere
            body = _visible(ctx, body)                   # hidden lines are not searched either
            if body and q and (q in name.lower() or q == str(i) or q in body.lower()):
                hits.append(f"## {name} · id {i}\n{body[-1500:]}")
    return "\n\n".join(hits[:4]) if hits else "Nothing written."


# --- ночной разбор ------------------------------------------------------------------------
NIGHT_PROMPT = """You are {name}. Below is one chat over the last day ({where}) and what you have already written.
Write out ONLY what is new and worth remembering, briefly, as points: who is who (names, usernames, how they are related),
what they live by, what was agreed, recurring jokes and topics, how they treat you. Do not repeat what is already written.
Invent nothing. Do not write about {owner} (the owner has a separate memory). {no_record}
Write in the language of what is already
written (if nothing is — in the language of the chat).
Return STRICTLY JSON: {{"group": "points about the chat itself or an empty string", "people": {{"<id>": "points about the person"}}}}
(for a private chat — only "people" with the other person's id).
"Name → Whom" — whom the message is addressed to. {not_me}"""


@daily("04:45", name="people_nightly")
async def people_nightly(ctx):
    from core.life import memlock
    since = time.time() - 26 * 3600
    owner = ctx.cfg.owner_id
    chats = [r[0] for r in ctx.db.conn.execute(
        "SELECT chat_id, COUNT(*) n FROM messages WHERE ts>? AND chat_id!=? GROUP BY chat_id HAVING n>=3 ORDER BY n DESC LIMIT ?",
        (since, owner, int(ctx.cfg.get("behavior.peopleNightlyChats", 10)))).fetchall()]
    done = []
    for chat in chats:
        e0 = memlock.epoch()                       # стёрли период, пока ждали модель, — результат выбросим
        rows = ctx.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND ts>? ORDER BY ts",
                                   (chat, since)).fetchall()[-400:]
        name = ctx.cfg.get("persona.name", "the persona")
        me_id = getattr(getattr(ctx.channel, "me", None), "id", None)

        def who(r):
            if r["direction"] == "out":
                return "you"
            to = addressee(ctx.db, ctx.cfg, r, me_id) if chat < 0 else ""
            return f"{ctx.cfg.who(r['sender_id'] or 0)} (id {r['sender_id']})" + (f" → {to}" if to else "")
        convo = "\n".join(f"{who(r)}: {' '.join((r['text'] or '').split())[:300]}" for r in rows)
        ids = {r["sender_id"] for r in rows if r["direction"] == "in" and r["sender_id"] and r["sender_id"] != owner}
        # only what this chat may see: the result is marked with this chat, a hidden line retold here would open up
        known = "\n\n".join(f"{ctx.cfg.who(i)} (id {i}):\n{section(ctx, i, chat)[-1500:] or 'nothing'}" for i in [chat, *ids][:12])
        where = f"group «{ctx.cfg.who(chat)}»" if chat < 0 else f"private chat with {ctx.cfg.who(chat)}"
        try:
            r = await ctx.engine.llm.chat(ChatRequest(
                system=NIGHT_PROMPT.format(name=name, where=where, owner=S.owner_name(ctx), not_me=NOT_ME, no_record=S.NO_RECORD),
                messages=[{"role": "user", "content": f"=== Already written ===\n{known}\n\n=== The chat ===\n{convo}"}],
                max_tokens=5000), role="service")
            m = re.search(r"\{.*\}", r.text or "", re.S)
            data = json.loads(m.group(0)) if m else {}
        except (LLMError, ValueError) as e:
            ctx.db.event("job_error", job="people_nightly", chat=chat, error=str(e))
            continue
        n = 0
        async with memlock.lock():                 # замок — только на запись
            if memlock.epoch() != e0:
                ctx.db.event("suppressed", what="people_forgotten", chat=chat)
                continue
            if chat < 0 and isinstance(data.get("group"), str) and data["group"].strip():
                append_note(ctx, chat, data["group"], chat=chat)
                n += 1
            for pid, text in (data.get("people") or {}).items():
                try:
                    pid = int(pid)
                except ValueError:
                    continue
                if pid in ids or pid == chat:
                    if isinstance(text, str) and text.strip():
                        append_note(ctx, pid, text, chat=chat)
                        n += 1
        if n:
            done.append(f"{where}: {n}")
    if done:
        thoughts.post(ctx, "📒 Записная книжка: дописано — " + "; ".join(done))
