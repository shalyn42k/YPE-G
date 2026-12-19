"""План дня: один раз в день персона решает, как он пройдёт, — и потом не противоречит себе.

Без плана каждый ответ сочиняет день заново: «через час пары» → «я в 8 утра на паре» → «пробка» → через 3 минуты
«влетела в аудиторию» → «пар было три». Теперь:

- Утром, когда персона проснулась (или днём — при первом случае, если плана ещё нет), фоновая задача одним вызовом модели
  составляет план на сегодня по её фактам (`факты/`), дню недели, `memory/life-log.md` и тому, что она УЖЕ сказала
  владельцу сегодня. План — 3–8 блоков «HH:MM–HH:MM что»; блок с пометкой busy — когда занята (пары, смена, работа).
- В каждый ход с владельцем — пометка: весь план + «сейчас по плану: …». Поменялось по ходу — инструмент `day_plan` (переписать план).
- Занятость из плана: в busy-блок ставится `busy` до его конца (если персона не спит и не занята уже) — болтовня копится,
  отвечает урывками. Записи `busy_set` персона тоже может делать сама, план это не ломает.
- План лежит в state «dayplan» и строкой в `memory/life-log.md`, чтобы ночная память и другие чаты его видели.

Конфиг behavior.dayPlan: {"enabled": true, "autoBusy": true}.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from typing import Annotated
from zoneinfo import ZoneInfo

from app.llm.base import ChatRequest, LLMError
from app.persona import persona_file
from app.skills import every, hook, tool
from core.debug import thoughts
from core.life import state as S

KEY = "dayplan"
LANG = {"ru": "in Russian", "en": "in English (e.g. \"class at uni\", \"shift at the shop\")"}
LINE = re.compile(r"^\s*[-•*]?\s*(\d{1,2})[:.](\d{2})\s*[-–—]\s*(\d{1,2})[:.](\d{2})\s+(.+?)\s*$")
BUSY_MARK = re.compile(r"\s*[\[(](занята|busy)[\])]\s*$", re.I)

PROMPT = """You are {name}. It is {now} for you ({weekday}, {date}). Make a plan of your day TODAY — how it will really go.
Rely on the facts about yourself (studies, work, routine, habits) and on what you already told the owner today: what you
said is true, the plan must match it in time (said at 13:10 "class in an hour" — class from ~14:10; at 14:46 "on my
way" — at 14:46 you are on the road). What is not in the facts (schedule, where you study) — make up plausibly and
simply, no drama or big events. A day off is a day off. Include travel (if you commute), meals, the evening. Do not
invent anything that contradicts the facts (year of study, place, job).
Blocks — from waking up to sleep, no gaps, 3–8 of them; time — yours, HH:MM. busy: true — when you are busy and answer in
snatches (classes, a shift, work, an important task); travel, meals, home, rest — false.
Write "what" {lang}.
Return STRICTLY JSON: {{"items": [{{"from": "HH:MM", "to": "HH:MM", "what": "short, first person", "busy": false}}]}}"""


def _cfg(ctx) -> dict:
    return ctx.cfg.get("behavior.dayPlan") or {}


def enabled(ctx) -> bool:
    return bool(_cfg(ctx).get("enabled", True))


def _mins(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def _norm(hhmm: str) -> str | None:
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", str(hhmm or "").strip())
    if not m or int(m[1]) > 24 or int(m[2]) > 59:
        return None
    return f"{min(int(m[1]), 24):02d}:{m[2]}"


def clean(items) -> list[dict]:
    """Блоки плана: валидное время, по порядку; «до» раньше «от» — блок через полночь (до 24:00)."""
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        a, b = _norm(it.get("from")), _norm(it.get("to"))
        what = " ".join(str(it.get("what") or "").split())[:120]
        if not a or not b or not what:
            continue
        if _mins(b) <= _mins(a):
            b = "24:00"
        out.append({"from": a, "to": b, "what": what, "busy": bool(it.get("busy"))})
    return sorted(out, key=lambda x: _mins(x["from"]))


def parse_lines(text: str) -> list[dict]:
    """«13:00-14:30 дорога в вуз» / «14:30-18:10 пары [занята]» → блоки."""
    items = []
    for ln in (text or "").splitlines():
        m = LINE.match(ln)
        if not m:
            continue
        what = m[5]
        busy = bool(BUSY_MARK.search(what))
        items.append({"from": f"{m[1]}:{m[2]}", "to": f"{m[3]}:{m[4]}", "what": BUSY_MARK.sub("", what), "busy": busy})
    return clean(items)


def today(ctx) -> dict | None:
    """План на сегодня (день персоны) или None."""
    p = ctx.db.get(KEY) or {}
    return p if p.get("date") == S.day(S.her_tz(ctx)) and p.get("items") else None


def save(ctx, items: list[dict], by: str) -> dict:
    tz = S.her_tz(ctx)
    p = {"date": S.day(tz), "items": items, "made": time.time(), "by": by}
    ctx.db.set(KEY, p)
    ctx.db.event("dayplan", by=by, n=len(items))
    try:
        line = "; ".join(f"{i['from']}–{i['to']} {i['what']}" for i in items)
        f = persona_file(ctx, "memory/life-log.md")
        cur = f.read_text(encoding="utf-8") if f.exists() else ""
        f.write_text(cur.rstrip("\n") + ("\n" if cur else "") + f"- {p['date']} — план дня{' (изменён)' if by != 'утро' else ''}: {line}\n",
                     encoding="utf-8")
    except OSError:
        pass
    return p


def current(ctx, plan: dict | None = None, ts: float | None = None) -> tuple[dict | None, dict | None]:
    """(блок сейчас, следующий блок) по времени персоны."""
    plan = plan or today(ctx)
    if not plan:
        return None, None
    n = dt.datetime.fromtimestamp(ts or _now(), ZoneInfo(S.her_tz(ctx)))
    cur_m = n.hour * 60 + n.minute
    now_b = next((i for i in plan["items"] if _mins(i["from"]) <= cur_m < _mins(i["to"])), None)
    nxt = next((i for i in plan["items"] if _mins(i["from"]) > cur_m), None)
    return now_b, nxt


def _now() -> float:
    from app.timeutil import clock
    return clock()


def end_ts(ctx, block: dict) -> float:
    """Unix-время конца блока сегодня (пояс персоны)."""
    tz = ZoneInfo(S.her_tz(ctx))
    n = dt.datetime.fromtimestamp(_now(), tz)
    m = _mins(block["to"])
    return (n.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(minutes=m)).timestamp() - (_now() - time.time())


def render(plan: dict) -> str:
    return "; ".join(f"{i['from']}–{i['to']} {i['what']}{' (busy)' if i['busy'] else ''}" for i in plan["items"])


@hook("notes", order=7)
def dayplan_note(ctx, topic):
    if not enabled(ctx) or ctx.service or S.asleep(ctx.db) or not (ctx.is_owner or ctx.is_group):
        return None
    plan = today(ctx)
    if not plan:
        return None
    now_b, nxt = current(ctx, plan)
    at = S.hm(S.her_tz(ctx))
    if ctx.is_group:             # в группе — только где персона сейчас: своя жизнь в репликах, без всего плана
        return f"[You right now ({at}): {now_b['what'] if now_b else 'between things'}. Mention it if it fits.]"
    where = (f"now ({at}) by the plan: {now_b['what']}" if now_b
             else f"now ({at}) — between things" + (f", next {nxt['from']} {nxt['what']}" if nxt else ", the planned day is over"))
    return (f"[Your day today (plan, your time): {render(plan)}. {where}. "
            "Talk about your day within the plan and what you already said — do not contradict yourself (where you are, "
            "how many classes, at what time). If something really changed (a class cancelled, you got held up) — rewrite "
            "the plan with day_plan.]")


@tool(access="owner")
async def day_plan(ctx, plan: Annotated[str, "the whole plan for today again, one line per block: «HH:MM-HH:MM what» "
                                              "(your time); busy blocks end with « [busy]»"]) -> str:
    """Rewrite the plan of your day if it changed (a class cancelled, a shift extended, plans fell through)."""
    items = parse_lines(plan)
    if not items:
        return "Could not read the plan: lines «HH:MM-HH:MM what» are needed. The plan is unchanged."
    save(ctx, items, "правка")
    _apply_busy(ctx)
    return "Plan updated: " + render(today(ctx))


def _apply_busy(ctx) -> None:
    """Занятость по плану: в busy-блоке — busy до его конца; вышла из него — снять, если ставил план."""
    if not _cfg(ctx).get("autoBusy", True) or S.asleep(ctx.db):
        return
    now_b, _ = current(ctx)
    b = S.busy_state(ctx.db)
    if now_b and now_b["busy"]:
        if not S.busy(ctx.db) and not S.freed(ctx.db):
            ctx.db.set("busy", {"until": end_ts(ctx, now_b), "why": now_b["what"][:80], "pending": False,
                                "nextReplyAt": 0, "byPlan": True})
            thoughts.decision(ctx, "dayplan", "busy", f"по плану занято: {now_b['what']} до {now_b['to']}")
    elif b.get("byPlan") and S.busy(ctx.db):
        ctx.db.set("busy", {**b, "until": time.time()})


def _facts(ctx, limit: int = 6000) -> str:
    parts = [f"## {d.name}\n{d.body.strip()}" for d in ctx.persona.folder("факты") if d.body.strip()]
    return "\n\n".join(parts)[:limit]


def _said_today(ctx, tz: str, limit: int = 6000) -> str:
    """Реплики персоны владельцу за сегодня (все, с утра): где она, что делает — из них план и строится. Реплики
    владельца не нужны."""
    start = dt.datetime.fromtimestamp(time.time(), ZoneInfo(tz)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows = ctx.db.conn.execute("SELECT ts, text FROM messages WHERE chat_id=? AND direction='out' AND ts>? AND text<>'' "
                               "AND text NOT LIKE '[%' ORDER BY ts", (ctx.cfg.owner_id, start)).fetchall()
    out = "\n".join(f"[{S.hm(tz, r['ts'])}] {' '.join(r['text'].split())[:140]}" for r in rows)
    return out[-limit:]


async def make_plan(ctx) -> dict | None:
    tz = S.her_tz(ctx)
    name = ctx.cfg.get("persona.name", "the persona")
    log = (ctx.persona.text("memory/life-log.md") or "").splitlines()[-12:]
    said = _said_today(ctx, tz)
    body = "\n\n".join(x for x in (
        f"=== Facts about yourself ===\n{_facts(ctx)}",
        "=== Latest life-log lines ===\n" + "\n".join(log) if log else "",
        f"=== What you already told the owner today (your time; this happened — the plan must match it) ===\n{said}" if said else "",
    ) if x)
    try:
        r = await ctx.engine.llm.chat(ChatRequest(
            system=PROMPT.format(name=name, now=S.hm(tz), weekday=S.weekday(tz), date=S.day(tz),
                                 lang=LANG.get(str(ctx.cfg.get("persona.language") or "ru"), LANG["ru"])),
            messages=[{"role": "user", "content": body}], max_tokens=900, reasoning="none"), role="service")
        m = re.search(r"\{.*\}", r.text or "", re.S)
        items = clean(json.loads(m[0]).get("items") if m else [])
    except (LLMError, ValueError) as e:
        ctx.db.event("job_error", job="dayplan", error=str(e))
        return None
    if not items:
        return None
    p = save(ctx, items, "утро")
    thoughts.post(ctx, f"🗓 План дня: {render(p)}")
    return p


@every("5m")
async def dayplan_tick(ctx):
    """Нет плана на сегодня и персона не спит — составить; дальше — следить за занятостью по плану."""
    if not enabled(ctx) or S.asleep(ctx.db):
        return
    if not today(ctx):
        if S.hour_in(S.her_tz(ctx)) < 6:          # ночью не планирует — дождётся утра
            return
        if (ctx.db.get("dayplan:tried") or 0) > time.time() - 30 * 60:
            return
        ctx.db.set("dayplan:tried", time.time())
        if not await make_plan(ctx):
            return
    _apply_busy(ctx)


@hook("signals", order=7)
def dayplan_signal(ctx):
    """v2: что у персоны сейчас по плану дня — факт (одна строка, а не весь план)."""
    if not enabled(ctx) or not ctx.is_owner or ctx.is_group or S.asleep(ctx.db):
        return None
    plan = today(ctx)
    if not plan:
        return None
    now_b, nxt = current(ctx, plan)
    return ("now by the day plan: " + (now_b["what"] if now_b else "between things")
            + (f"; next {nxt['from']} {nxt['what']}" if nxt else ""))


@hook("status", order=20)
def dayplan_status(ctx):
    plan = today(ctx) if enabled(ctx) else None
    if not plan:
        return None
    now_b, nxt = current(ctx, plan)
    if now_b:
        return "🕒 now", f"{now_b['what']} (until {now_b['to']})"
    return "🕒 now", "in between" + (f" · at {nxt['from']}: {nxt['what']}" if nxt else "")
