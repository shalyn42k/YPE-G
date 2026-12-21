"""Ночная память (04:30 по времени владельца): долгая память, резюме дня, отношения.

Файлы собирает и пишет КОД (с бэкапом): читает слоями (state → персона → persona/ плагинов), пишет в paths.state; модель только возвращает новые тексты —
она не может случайно затереть чужой файл или «забыть» сохранить. Разговоры берутся из базы (все за сутки).
"""
from __future__ import annotations

import json
import re
import time

from app.llm.base import ChatRequest, LLMError
from app.render import NOT_ME, addressee, short
from app.skills import daily
from core.debug import thoughts
from core.life import state as S
from app.persona import persona_file
from core.work.files import _backup

PROMPT = """Night task: the day's memory. You are {name}. Below: your memory files and all conversations of the last day.
Return STRICTLY a JSON object with these fields (strings; a field that does not change — null):
"memory": the new full text of MEMORY.md — your long-term memory about {owner} and the two of you, first person, short:
  what important things they told you (news, plans, mood, problems, successes); your new jokes, references,
  agreements; what they taught you (style, reactions, what they dislike); what is left unfinished. A digest, not a log,
  up to ~150 lines. This is an EDIT of the current version, not a retelling: keep its structure and everything still
  relevant word for word, add the new, remove only what is surely outdated. Shrinking the file by more than a third is
  not allowed — memory gets lost that way.
"summary": 3–5 points «- …» — summary of the day {day} (no heading).{rel}{budget}
Write in the language your memory files are already written in. Invent nothing about {owner} — only what was in the
conversations.
A preference or a rule about {owner} ("likes", "dislikes", "wants it like this") goes in only if it happened at least
twice or {owner} said it directly; one episode is not a rule.
{no_record}
In groups "Name → Whom" is whom the message is addressed to. {not_me}"""

# плагин relationship: журнал и очки отношений ведутся только когда он включён
REL = """
"relationship": the new full text of memory/relationship.md (with frontmatter) OR null if nothing changes.
  If events from the "triggers" section happened and the log does not have them — add them. Strictly follow "what does
  not count": tests, tuning, bugs and the owner's corrections of facts do not count; what was already logged during the
  day does not count again. Points — only for items from the triggers and exactly their price; do not invent your own
  reasons. Flirting and role-play are not a confession and not a key moment.
  Log lines «- YYYY-MM-DD — what happened (+N)», in the file's language. Add up the day's points and update points
  (the owner's silence — "gone for N days" — and "ignored me in private but wrote in a group" are counted by the system
  itself and written to the log; do NOT take points off for them). Mark completed milestones. Check the transition
  rules: conditions met — raise stage, stage_name, stage_since={today} and add to the log «— transition: <stage>».
  Rollback — by the rules. Check the jealousy section if the file has one. Be strict: in doubt — do not change. Leave the
  rest of the file untouched."""


def _read(ctx, rel: str) -> str:
    """Текущий текст файла через слои — в том числе заготовка из persona/ плагина (memory/relationship.md)."""
    return ctx.persona.text(rel)


def _bak(ctx, rel: str) -> None:
    if p := ctx.persona.find(rel):
        _backup(ctx, [p], "nightly")


def _parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else {}


ABSENCE_DAYS, ABSENCE_POINTS = 3, 2   # за каждые 3 дня молчания владельца — −2 (как в «Триггерах» relationship.md)


def absence(ctx, tz: str) -> str | None:
    """Владелец молчит — каждую ночь строка в журнал отношений, за каждые полные 3 дня −2 очка. Считает код, а не модель:
    ночная модель в дни без разговоров не запускается, а когда запускается — про пропажу забывает."""
    his = ctx.db.conn.execute("SELECT MAX(ts) FROM messages WHERE chat_id=? AND direction='in'", (ctx.cfg.owner_id,)).fetchone()[0]
    if not his:
        return None
    days = int((time.time() - his) // 86400)
    st = ctx.db.get("rel:absence", {}) or {}
    if st.get("since") != his:
        st = {"since": his, "n": 0, "noted": 0}
    if days < 1 or st["noted"] >= days:
        return None
    text = _read(ctx, "memory/relationship.md")
    if not text.startswith("---") or not re.search(r"^points:", text, re.M):
        return None
    due = days // ABSENCE_DAYS
    pen = ABSENCE_POINTS * (due - st["n"])
    if pen:
        text = re.sub(r"^points:\s*(-?\d+)", lambda m: f"points: {int(m.group(1)) - pen}", text, count=1, flags=re.M)
    text = text.rstrip() + f"\n- {S.day(tz)} — от владельца нет сообщений уже {days} дн. (последнее — {S.day(tz, his)}) " \
        + (f"(−{pen})" if pen else "(0)") + "\n"
    _bak(ctx, "memory/relationship.md")
    persona_file(ctx, "memory/relationship.md").write_text(text, encoding="utf-8")
    st.update(n=due, noted=days)
    ctx.db.set("rel:absence", st)
    return f"отношения: он молчит {days} дн." + (f", −{pen}" if pen else "")


def grudges(ctx, tz: str) -> str | None:
    """Эпизоды «не отвечал мне в личке, а в группе писал» (core/life/grudge.py) — строкой в журнал отношений, −points.
    Не чаще одной записи в сутки (самый долгий эпизод дня) и только если эпизод на деле кончился без ответа дольше minH:
    длина считается по базе (до его первого ответа в личке или до сейчас). points = 0 — ни строки, ни очков."""
    log = ctx.db.get("grudge:log", []) or []
    text = _read(ctx, "memory/relationship.md")
    if not log or not text.startswith("---") or not re.search(r"^points:", text, re.M):
        return None
    from core.life.grudge import cfg
    c = cfg(ctx)
    ctx.db.set("grudge:log", [])                       # разобрано в любом случае: не копится до следующей ночи
    if int(c["points"]) <= 0:
        return None
    best: dict[str, dict] = {}
    for e in log:
        hours = float(e["hours"])
        if e.get("ep"):
            ans = ctx.db.conn.execute("SELECT MIN(ts) FROM messages WHERE chat_id=? AND direction='in' AND ts>?",
                                      (ctx.cfg.owner_id, e["ep"])).fetchone()[0]
            hours = ((ans or time.time()) - e["ep"]) / 3600
        d = S.day(tz, e["ts"])
        if hours >= float(c["minH"]) and hours > best.get(d, {}).get("hours", 0):
            best[d] = {**e, "hours": hours}
    if not best:
        return None
    pen = int(c["points"]) * len(best)
    text = re.sub(r"^points:\s*(-?\d+)", lambda m: f"points: {int(m.group(1)) - pen}", text, count=1, flags=re.M)
    lines = [f"- {d} — владелец не отвечал мне в личке ~{e['hours']:.0f} ч, а в «{e['group']}» писал — обидно "
             f"(−{int(c['points'])})" for d, e in sorted(best.items())]
    _bak(ctx, "memory/relationship.md")
    persona_file(ctx, "memory/relationship.md").write_text(text.rstrip() + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return f"отношения: обиды за игнор ×{len(best)}, −{pen}"


MEM_KEEP = 0.6   # новый MEMORY.md короче 60% старого — не принимаем (модель пересказала вместо правки)
ARCHIVE = "факты/из-памяти.md"   # что не влезло в memory.budget — сюда; подтягивается по словам темы (keys: auto)
BUDGET = """
LIMIT: MEMORY.md — at most {n} characters (now {cur}). It is what you always remember: the main things about the owner
and the two of you, fresh agreements, unfinished business. If it does not fit — remove details and old episodes from
MEMORY.md (shrinking by more than a third is allowed, but only by moving):
"archive": what you removed from MEMORY.md — items «- YYYY-MM-DD: …» word for word, lose nothing (null — if nothing).
  They will not disappear: they come back when the conversation touches the same subject."""


@daily("04:30", name="nightly_memory")
async def nightly_memory(ctx):
    from core.life import memlock
    e0 = memlock.epoch()                           # стёрли период, пока ждали модель, — результат выбросим
    tz = S.his_tz(ctx)
    since = time.time() - 26 * 3600
    # чат владельца и личные чаты целиком; группы — только те, где персона сама говорила (остальное разбирает записная книжка)
    rows = ctx.db.conn.execute(
        "SELECT * FROM messages WHERE ts>? AND (chat_id>0 OR chat_id IN "
        "(SELECT DISTINCT chat_id FROM messages WHERE chat_id<0 AND direction='out' AND ts>?)) ORDER BY ts", (since, since)).fetchall()
    owner = ctx.cfg.owner_id
    from app.plugins import active
    gone = ", ".join(x for x in (absence(ctx, tz), grudges(ctx, tz)) if x) if active(ctx, "relationship") else None
    if not active(ctx, "relationship") and ctx.db.get("grudge:log"):
        ctx.db.set("grudge:log", [])                  # «отношений» нет — журнал обид не копится до их включения
    if not any(r["chat_id"] == owner for r in rows):
        thoughts.post(ctx, "🌙 Ночная память: за сутки разговоров с ним не было" + (f" — {gone}." if gone else " — ничего не меняю."))
        if gone:
            ctx.db.event("nightly", done=[gone])
        return
    yday, today = S.day(tz, time.time() - 86400), S.day(tz)
    name, oname = ctx.cfg.get("persona.name", "the persona"), S.owner_name(ctx)

    me_id = getattr(getattr(ctx.channel, "me", None), "id", None)

    def who(r):
        if r["direction"] == "out":
            return "you"
        if r["chat_id"] < 0:                       # в группе — кто именно и кому (а не имя группы)
            w = oname if r["sender_id"] == owner else short(ctx.cfg.who(r["sender_id"] or 0))
            to = addressee(ctx.db, ctx.cfg, r, me_id)
            return w + (f" → {to}" if to else "")
        return oname if r["chat_id"] == owner else ctx.cfg.who(r["chat_id"])
    chats = "\n".join(f"[{S.hm(tz, r['ts'])}]{'' if r['chat_id'] == owner else ' (chat ' + ctx.cfg.who(r['chat_id']) + ')'} "
                      f"{who(r)}: {' '.join((r['text'] or '').split())[:600]}" for r in rows)[-120_000:]
    rel_on = active(ctx, "relationship")
    files = {rel: _read(ctx, rel) for rel in ("SOUL.md", "USER.md", "MEMORY.md", "memory/relationship.md",
                                              f"memory/{yday}.md", f"memory/{today}.md")}
    if not rel_on:
        files["memory/relationship.md"] = ""
    from core.life.journal import entries
    diary = "\n".join(f"{S.hm(tz, e['ts'])} {e['label']}: {e['text']}" for e in entries(ctx, 26))
    body = "\n\n".join(f"=== {k} ===\n{v}" for k, v in files.items() if v) + \
        (f"\n\n=== Your diary of the day (all chats, condensed) ===\n{diary}" if diary else "") + f"\n\n=== Conversations of the last day ===\n{chats}"
    lim = int(ctx.cfg.get("memory.budget") or 0)      # лимит MEMORY.md в символах; 0 — без лимита, как раньше
    try:
        r = await ctx.engine.llm.chat(ChatRequest(
            system=(PROMPT.format(name=name, owner=oname, day=yday, rel=REL.format(today=today) if rel_on else "", not_me=NOT_ME, no_record=S.NO_RECORD,
                                                  budget=BUDGET.format(n=lim, cur=len(files["MEMORY.md"])) if lim else "")),
            messages=[{"role": "user", "content": body}], max_tokens=8000, reasoning="none"), role="service")
        out = _parse(r.text)
    except (LLMError, ValueError) as e:
        thoughts.post(ctx, f"🌙 Ночная память: не вышло ({e}) — файлы не тронуты.")
        ctx.db.event("job_error", job="nightly_memory", error=str(e))
        return
    async with memlock.lock():                     # замок — только на запись; модель — выше, снаружи
        if memlock.epoch() != e0:
            thoughts.post(ctx, "🌙 Ночная память: пока модель думала, стёрли период — результат выброшен, файлы не тронуты.")
            ctx.db.event("nightly", done=["discarded: a period was forgotten meanwhile"])
            return
        _write(ctx, out, files, gone, lim, rel_on, yday, today)


def _write(ctx, out: dict, files: dict, gone, lim: int, rel_on: bool, yday: str, today: str) -> None:
    """Запись результата ночной модели в файлы (под замком памяти). Файл, который поменяли, пока модель думала, не затираем."""
    for key, rel in (("memory", "MEMORY.md"), ("relationship", "memory/relationship.md")):
        if (key == "memory" or rel_on) and _read(ctx, rel) != files[rel] and out.get(key) is not None:
            out[key] = None
            thoughts.post(ctx, f"🌙 Ночная память: {rel} поменяли во время разбора — не перезаписан.")
    done = [gone] if gone else []
    mem = out.get("memory")
    arch = out.get("archive") if lim else None
    moved = bool(isinstance(arch, str) and arch.strip() and isinstance(mem, str)
                 and len(mem) + len(arch) >= len(files["MEMORY.md"]) * MEM_KEEP)
    if moved:                                         # ужатое не потеряно — лежит в архиве фактов
        p = persona_file(ctx, ARCHIVE)
        cur = _read(ctx, ARCHIVE) or "---\nkeys: auto\n---\n"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(cur.rstrip() + "\n" + arch.strip() + "\n", encoding="utf-8")
        done.append(f"в архив памяти {len(arch.splitlines())} строк")
    if isinstance(mem, str) and len(mem) > 200 and len(mem) < len(files["MEMORY.md"]) * MEM_KEEP and not moved:
        thoughts.post(ctx, f"🌙 Ночная память: MEMORY.md ужался бы с {len(files['MEMORY.md'])} до {len(mem)} символов — "
                           "не трогаю (так теряется память).")
        ctx.db.event("nightly_memory_shrink", was=len(files["MEMORY.md"]), got=len(mem))
    elif isinstance(mem, str) and len(mem) > 200:
        _bak(ctx, "MEMORY.md")
        persona_file(ctx, "MEMORY.md").write_text(mem.rstrip() + "\n", encoding="utf-8")
        done.append(f"MEMORY.md ({len(mem.splitlines())} строк)")
    summ = out.get("summary")
    if isinstance(summ, str) and summ.strip():
        cur = _read(ctx, f"memory/{yday}.md") or f"# {yday}\n"
        cur = re.sub(r"\n## Резюме дня.*?(?=\n## |\Z)", "", cur, flags=re.S).rstrip()
        persona_file(ctx, f"memory/{yday}.md").write_text(f"{cur}\n\n## Резюме дня\n{summ.strip()}\n", encoding="utf-8")
        done.append(f"резюме {yday}")
    rel = out.get("relationship") if rel_on else None
    if isinstance(rel, str) and rel.startswith("---") and re.search(r"^stage:", rel, re.M) and S.minor(ctx):
        rel = re.sub(r"^stage:\s*\S+", "stage: 1", rel, count=1, flags=re.M)   # младше 18 — выше дружбы не растёт
    if isinstance(rel, str) and rel.startswith("---") and re.search(r"^stage:", rel, re.M) and rel.strip() != files["memory/relationship.md"].strip():
        _bak(ctx, "memory/relationship.md")
        persona_file(ctx, "memory/relationship.md").write_text(rel.rstrip() + "\n", encoding="utf-8")
        st = re.search(r"^stage:\s*(\S+)", rel, re.M).group(1)
        pts = (re.search(r"^points:\s*(\S+)", rel, re.M) or [None, "?"])[1]
        done.append(f"отношения (стадия {st}, очки {pts})")
    ctx.db.event("nightly", done=done)
    thoughts.post(ctx, "🌙 Ночная память: обновлено — " + (", ".join(done) if done else "ничего (модель не вернула изменений)"))
