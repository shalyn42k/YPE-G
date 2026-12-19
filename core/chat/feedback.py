"""Оценки владельца на реплики персоны: реакция владельца в личке на сообщение персоны — образец «так живо» или «так
не надо».

Канал пишет в журнал статус k="his_reaction" (msg, emoji). Раз в минуту разбираем новые: 👍 ❤️ 🔥 😂 … — реплика уходит
в раздел «## зашло» примеры.md персоны, 👎 🤡 💩 … — в «## не так». Свежие сверху, по 30 в разделе, без повторов.
Каждый ход — пометка: несколько «зашло» как образец манеры и несколько «не так» как анти-пример (на языке чата).
Так голос персоны со временем собирается из её же реальных удачных сообщений, а не из выдуманных примеров.
"""
from __future__ import annotations

import json
import re

from app.persona import persona_file
from app.skills import every, hook
from core.chat.lang import chat_lang, detect
from core.core.examples import examples

GOOD = set("👍 ❤ ❤️ 🔥 😂 🤣 😭 💯 👏 🥰 😍 ❤‍🔥 💘 😁 🤩 👌 🏆 🍓 💋".split())
BAD = set("👎 🤡 💩 🤮 😐 🥱 🤨 😴 🙈 🗿".split())
KEEP = 30
SECTIONS = {"good": "зашло", "bad": "не так"}


def kind(emoji: str) -> str | None:
    e = (emoji or "").replace("️", "")
    if e in {x.replace("️", "") for x in GOOD}:
        return "good"
    if e in {x.replace("️", "") for x in BAD}:
        return "bad"
    return None


def add_example(text: str, section: str, body: str) -> str:
    """Вставить реплику первой в раздел «## <section>» (раздел создаётся в конце); дубль переезжает наверх."""
    line = _line(text)
    m = re.search(rf"^##\s*{re.escape(section)}\s*\n(.*?)(?=^##\s|\Z)", body, re.M | re.S)
    items = [l.strip()[1:].strip() for l in m.group(1).splitlines() if l.strip().startswith("-")] if m else []
    items = [line] + [i for i in items if i != line]
    block = f"## {section}\n" + "".join(f"- {i}\n" for i in items[:KEEP]) + "\n"
    if m:
        return body[:m.start()] + block + body[m.end():]
    return body.rstrip("\n") + "\n\n" + block


def _line(text: str) -> str:
    line = " / ".join(x.strip() for x in re.split(r"\n\s*\n|\n", text) if x.strip())
    return re.sub(r"\[\[reply_to:\d+\]\]\s*", "", line)[:200]


def drop_example(body: str, text: str, section: str) -> str:
    """Убрать реплику из раздела (владелец передумал: было 👍, стало 👎 — или наоборот)."""
    line = _line(text)
    m = re.search(rf"^##\s*{re.escape(section)}\s*\n(.*?)(?=^##\s|\Z)", body, re.M | re.S)
    if not m:
        return body
    kept = "".join(l + "\n" for l in m.group(1).splitlines() if l.strip() and l.strip()[1:].strip() != line)
    return body[:m.start()] + f"## {section}\n" + kept + "\n" + body[m.end():]


@every("1m")
async def feedback_sync(ctx):
    last = int(ctx.db.get("feedback:last_event") or 0)
    rows = ctx.db.conn.execute("SELECT id, data FROM events WHERE kind='status' AND id>? AND data LIKE '%his_reaction%' "
                               "ORDER BY id", (last,)).fetchall()
    if not rows:
        return
    seen = set(ctx.db.get("feedback:seen") or [])
    path = persona_file(ctx, "примеры.md")
    body = path.read_text(encoding="utf-8") if path.exists() else ctx.persona.text("примеры.md", "# Примеры\n")
    changed = False
    for r in rows:
        last = r["id"]
        d = json.loads(r["data"] or "{}")
        k = kind(d.get("emoji", ""))
        key = f"{d.get('msg')}:{k}"
        if not k or key in seen:
            continue
        seen.add(key)
        m = ctx.db.conn.execute("SELECT text FROM messages WHERE chat_id=? AND tg_id=? AND direction='out'",
                                (ctx.cfg.owner_id, d.get("msg"))).fetchone()
        if not m or not (m["text"] or "").strip() or m["text"].startswith("["):
            continue
        other = "bad" if k == "good" else "good"
        seen.discard(f"{d.get('msg')}:{other}")            # передумал — последняя оценка главнее
        body = drop_example(add_example(m["text"], SECTIONS[k], body), m["text"], SECTIONS[other])
        changed = True
        ctx.db.event("feedback", verdict=k, emoji=d.get("emoji"), text=m["text"][:120])
    ctx.db.set("feedback:last_event", last)
    ctx.db.set("feedback:seen", sorted(seen)[-500:])
    if changed:
        path.write_text(body, encoding="utf-8")


def _same_lang(items: list[str], lang: str) -> list[str]:
    return [i for i in items if detect(i, 6) in (lang, None)]


@hook("notes", order=41)
def liked(ctx, topic):
    if ctx.service and not ctx.batch:
        return None
    lang = chat_lang(ctx)
    good = _same_lang(examples(ctx, SECTIONS["good"], 30), lang)[:6]
    bad = _same_lang(examples(ctx, SECTIONS["bad"], 30), lang)[:5]
    out = []
    if good:
        out.append("[Your lines the owner liked (lively, human) — this is the manner: "
                   + " · ".join(f"«{g}»" for g in good) + ". Do not repeat them verbatim.]")
    if bad:
        out.append("[Your lines that sounded like a bot / not funny — do NOT write like this: "
                   + " · ".join(f"«{b}»" for b in bad) + ".]")
    return "\n".join(out) or None
