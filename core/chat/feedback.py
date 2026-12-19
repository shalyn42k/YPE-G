"""Оценка реплик персоны по тому, как ответил владелец: зашло — образец манеры, не зашло — анти-пример.

Раз в минуту берём её реплики в личке владельца, у которых окно ответа уже закрылось, и смотрим его ответ до её
следующей реплики (его реакция на её сообщение — тоже ответ): смех (words.md «## laugh» или смеющиеся эмодзи) +2, подхват (длинный ответ или вопрос) +1, отписка
целиком из words.md «## meh» −2, ответа нет — `silence` (по умолчанию 0: молчит часто от занятости, это не оценка).
Сумма ≥ goodMin — реплика в «## зашло» примеры.md персоны, ≤ badMax — в «## не так». Свежие сверху, по 30, без повторов.
Ручных 👍/👎 больше нет (решение владельца 2026-12-19): 👎 или 🤡 ничего не значат, а смеющаяся реакция — смех, как
в тексте; `/так` в `learning` остаётся.
Настройки plugins.learning.feedback: windowMin 10, goodMin 2, badMax -2, longChars 60, silence 0. Слова — шаблон
plugins/learning/persona/words.md, персона добавляет свои (слои складываются).
Каждый ход v1 — пометка: несколько «зашло» как образец манеры и несколько «не так» как анти-пример (на языке чата).
"""
from __future__ import annotations

import json
import re
import time

from app.persona import persona_file
from app.skills import every, hook
from core.chat.lang import chat_lang, detect
from core.core.examples import examples

LAUGH = set("😂 🤣 😹 😆 😄 😁 💀".split())
KEEP = 30
SECTIONS = {"good": "зашло", "bad": "не так"}
DEFAULTS = {"windowMin": 10, "goodMin": 2, "badMax": -2, "longChars": 60, "silence": 0}


def score(ctx, reply: list[str], opt: dict) -> int:
    """Сколько «зашло» в его ответе на её реплику; пустой список — не ответил в окно."""
    if not reply:
        return int(opt["silence"])
    text = "\n".join(reply)
    n = 0
    laugh = ctx.persona.words("laugh")
    if any(e in text for e in LAUGH) or (laugh and laugh.search(text)):
        n += 2
    if len(text) >= int(opt["longChars"]) or "?" in text:
        n += 1
    meh = ctx.persona.words("meh")
    if meh and all(meh.fullmatch(re.sub(r"[\s.!,)]+$", "", r.strip())) for r in reply if r.strip()):
        n -= 2
    return n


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
    """Убрать реплику из раздела (та же реплика получила противоположную оценку)."""
    line = _line(text)
    m = re.search(rf"^##\s*{re.escape(section)}\s*\n(.*?)(?=^##\s|\Z)", body, re.M | re.S)
    if not m:
        return body
    kept = "".join(l + "\n" for l in m.group(1).splitlines() if l.strip() and l.strip()[1:].strip() != line)
    return body[:m.start()] + f"## {section}\n" + kept + "\n" + body[m.end():]


def _replies(rows: list) -> list[tuple[list, list[str]]]:
    """Её реплика (подряд идущие её сообщения) → его сообщения до её следующей; по порядку."""
    out, mine, his = [], [], []
    for r in rows:
        if r["direction"] == "out":
            if his:
                out.append((mine, his))
                mine, his = [], []
            mine.append(r)
        elif mine:
            his.append(r["text"] or "")
    if mine:
        out.append((mine, his))
    return out


@every("1m")
async def feedback_sync(ctx):
    from app.plugins import plugin_cfg
    opt = {**DEFAULTS, **(plugin_cfg(ctx, "learning").get("feedback") or {})}
    owner, win = ctx.cfg.owner_id, float(opt["windowMin"]) * 60
    last = ctx.db.get("feedback:last_msg")
    if last is None:                                    # первый запуск: старую переписку не разбираем задним числом
        ctx.db.set("feedback:last_msg", ctx.db.conn.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0])
        return
    rows = ctx.db.conn.execute("SELECT id, direction, text, ts, tg_id FROM messages WHERE chat_id=? AND id>? ORDER BY id",
                               (owner, last)).fetchall()
    if not rows:
        return
    reacted: dict[int, list[str]] = {}                 # его реакции на её сообщения — тоже ответ (😂 на шутку)
    for e in ctx.db.conn.execute("SELECT data FROM events WHERE kind='status' AND ts>=? AND data LIKE '%his_reaction%'",
                                 (rows[0]["ts"],)):
        d = json.loads(e["data"] or "{}")
        reacted.setdefault(d.get("msg"), []).append(d.get("emoji") or "")
    path = persona_file(ctx, "примеры.md")
    body = path.read_text(encoding="utf-8") if path.exists() else ctx.persona.text("примеры.md", "# Примеры\n")
    changed = False
    reps = _replies(rows)
    for i, (mine, his) in enumerate(reps):
        if i == len(reps) - 1 and time.time() - mine[-1]["ts"] < win:
            break                                       # окно открыто: он ещё может ответить или дописать
        last = mine[-1]["id"]
        text = "\n".join(r["text"] or "" for r in mine if (r["text"] or "").strip() and not r["text"].startswith("["))
        if not text:
            continue
        his_in = [h for h in his if h.strip()] + [e for r in mine for e in reacted.get(r["tg_id"], [])]
        n = score(ctx, his_in, opt)
        k = "good" if n >= int(opt["goodMin"]) else "bad" if n <= int(opt["badMax"]) else None
        if not k:
            continue
        other = "bad" if k == "good" else "good"
        body = drop_example(add_example(text, SECTIONS[k], body), text, SECTIONS[other])
        changed = True
        ctx.db.event("feedback", verdict=k, score=n, text=text[:120], reply=" / ".join(his_in)[:120])
    ctx.db.set("feedback:last_msg", last)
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
