"""Настроение дня. Утром бросается одно (proactive: тихий день / так себе / обычный / болтливый) — это вайб на весь день.
За день оно может сдвинуться, как у человека, но редко: что-то случилось (тёплый разговор, комплимент, смешное — вверх;
игнор, ссора, обида, плохая новость — вниз). Не больше maxShifts за день и не чаще раза в gapH часов — без скачков.

Сдвиг решает модель (models.service) раз в 20 мин, если с прошлой проверки было живое общение — в том числе группы, где
о персоне говорили или ответили ей, даже если она там молчала (смеются над ней — тоже повод); обида
(core/life/grudge.py) сдвигает вниз сама. Настроение и почему — в пометки каждого хода, тон ответа от него зависит.

behavior.mood: {"maxShifts": 2, "gapH": 3, "checkMin": 20}
"""
from __future__ import annotations

import json
import re
import time

from app.llm.base import ChatRequest, LLMError
from app.skills import every, hook
from core.debug import thoughts
from core.life import state as S

MOODS = {"тихий день": 0.0, "так себе": 0.6, "обычный": 1.0, "болтливый": 1.8}   # → k: как часто пишет первой
MEANS = {"тихий день": "quiet day — little energy for chatting, you write less and shorter",
         "так себе": "so-so — you are out of sorts, drier and more irritable than usual",
         "обычный": "normal",
         "болтливый": "good — chatty, warmer and softer than usual"}
DEFAULTS = {"maxShifts": 2, "gapH": 3, "checkMin": 20}

PROMPT = """You are {name}. Since the morning your mood has been «{mood}»{why}. Below is what happened in the last hours
(your chats). Did it shift your mood, as it would for a living person? Mood changes RARELY — only after something
noticeable: a long warm talk, a compliment, someone made you laugh, you made up, flirting you enjoyed, good news — up;
being ignored, a fight, being hurt, bad news, being pestered — down. Ordinary small talk and trifles change nothing.
If someone said they are busy and will be back / write later, that is not ignoring or abandoning you: until clearly more
than the promised time has passed (now {now}, message times in brackets), there is nothing to be hurt about.
Options: «тихий день» (low energy, not up for chatting), «так себе» (out of sorts), «обычный», «болтливый» (good, warm).
Return strictly JSON: {{"mood": "<option>" or null if unchanged, "why": "short, first person, {why_lang}: what caused it",
"angry": true if you are actually angry or hurt (a fight, ignored, offended), else false}}"""


def cfg(ctx) -> dict:
    return {**DEFAULTS, **(ctx.cfg.get("behavior.mood") or {})}


def current(ctx) -> dict:
    """{"mood", "k", "why", "shifts": [ts…]} — сегодняшнее (proactive хранит его в своём состоянии дня)."""
    return ctx.db.get("proactive", {}) or {}


UP_GAP_H = 1            # вверх (помирились, растаяла) — можно и сверх maxShifts, но не чаще раза в час


def bad(st: dict) -> bool:
    return bool(st.get("angry")) or MOODS.get(st.get("mood") or "обычный", 1.0) < 1.0


def can_shift(ctx, up: bool = False) -> bool:
    """Сдвиг сегодня ещё можно. up=True — только вверх: лимит maxShifts на него не действует (иначе с утра
    испортилось дважды — и до ночи «не в духе», хоть владелец и помирился)."""
    st, c = current(ctx), cfg(ctx)
    if not st.get("mood") or st.get("day") != S.day(S.his_tz(ctx)):
        return False                                    # дня ещё нет — сначала утренний бросок
    shifts = st.get("shifts") or []
    if up:
        return bad(st) and (not shifts or time.time() - shifts[-1] >= UP_GAP_H * 3600)
    return len(shifts) < c["maxShifts"] and (not shifts or time.time() - shifts[-1] >= c["gapH"] * 3600)


MAT_K = {"тихий день": 0.75, "так себе": 1.4, "обычный": 1.0, "болтливый": 1.0}   # мат: не в духе — чаще


def mat_chance(ctx, base: float) -> tuple[float, str]:
    """Шанс мата от состояния персоны: злая/обиженная — ×1.75, не в духе — ×1.4, тихий день — ×0.75 (не выше 85%)."""
    st = current(ctx)
    if ctx.report.get("grudge") or st.get("angry"):
        return min(0.85, base * 1.75), "злая"
    m = st.get("mood") or "обычный"
    return min(0.85, base * MAT_K.get(m, 1.0)), m


def shift(ctx, mood: str, why: str, angry: bool = False) -> bool:
    """Сдвинуть настроение (если можно сегодня). True — сдвинула."""
    if mood not in MOODS:
        return False
    st = current(ctx)
    up = MOODS[mood] > MOODS.get(st.get("mood") or "обычный", 1.0) or (st.get("angry") and not angry
                                                                        and MOODS[mood] >= MOODS.get(st.get("mood"), 1.0))
    if not (can_shift(ctx) or (up and can_shift(ctx, up=True))):
        return False
    if st.get("mood") == mood and not (st.get("angry") and not angry):
        return False
    old = st["mood"]
    st.update(mood=mood, k=MOODS[mood], why=why[:160], angry=bool(angry), shifts=(st.get("shifts") or []) + [time.time()])
    ctx.db.set("proactive", st)
    ctx.db.event("mood", old=old, new=mood, why=why[:160])
    thoughts.post(ctx, f"🌦 Настроение: «{old}» → «{mood}» — {why[:160]}")
    return True


@hook("notes", order=12, guest=True)
def mood_note(ctx, topic):
    """Настроение дня — не только «как часто пишет первой», но и тон ответов персоны."""
    st = current(ctx)
    m = st.get("mood")
    why = "" if ctx.is_foreign_chat else st.get("why")           # the reason is written from the owner's chat too
    if not m or (m == "обычный" and not why):
        return None
    return f"[Your mood today: {MEANS.get(m, m)}" + (f" (why: {why})" if why else "") + ".]"


def about_her_groups(ctx, since: float) -> set[int]:
    """Группы, где после since персоне ответили на сообщение или назвали по имени (telegram.mentionRegex / persona.name)."""
    pat = ctx.cfg.get("telegram.mentionRegex") or re.escape(ctx.cfg.get("persona.name", "") or "")
    rx = re.compile(pat, re.I) if pat else None
    mine = {(r[0], r[1]) for r in ctx.db.conn.execute(          # id сообщений в Telegram — свои в каждом чате
        "SELECT chat_id, tg_id FROM messages WHERE chat_id<0 AND direction='out' AND tg_id IS NOT NULL AND ts>?", (since - 86400,))}
    out = set()
    for r in ctx.db.conn.execute("SELECT chat_id, text, reply_to FROM messages WHERE chat_id<0 AND direction='in' AND ts>?",
                                 (since,)):
        if (r["reply_to"] and (r["chat_id"], r["reply_to"]) in mine) or (rx and rx.search(r["text"] or "")):
            out.add(r["chat_id"])
    return out


@every("1m", name="mood_drift")
async def mood_drift(ctx):
    c = cfg(ctx)
    last = ctx.db.get("mood:checked", 0) or 0
    if time.time() - last < c["checkMin"] * 60 or not (can_shift(ctx) or can_shift(ctx, up=True)) or S.asleep(ctx.db):
        return
    since = max(last, time.time() - 3 * 3600)
    about = about_her_groups(ctx, since)                # группы, где о персоне говорили, даже если она молчала
    rows = ctx.db.conn.execute(
        "SELECT chat_id, direction, sender_id, text, ts FROM messages WHERE ts>? AND text!='' AND (chat_id>0 OR chat_id IN "
        "(SELECT DISTINCT chat_id FROM messages WHERE chat_id<0 AND direction='out' AND ts>?)"
        f"{' OR chat_id IN (' + ','.join(map(str, about)) + ')' if about else ''}) ORDER BY ts", (since, since)).fetchall()
    ctx.db.set("mood:checked", time.time())
    if sum(r["direction"] == "in" for r in rows) < 2 or not (about or any(r["direction"] == "out" for r in rows)):
        return                                          # живого общения не было — настроению не с чего меняться
    tz = S.his_tz(ctx)
    ctx_rows = ctx.db.conn.execute(
        "SELECT chat_id, direction, sender_id, text, ts FROM messages WHERE ts>? AND text!='' AND chat_id IN "
        f"({','.join(str(x) for x in {r['chat_id'] for r in rows})}) ORDER BY ts", (time.time() - 3 * 3600,)).fetchall()
    talk = "\n".join(f"[{S.hm(tz, r['ts'])}] ({ctx.cfg.who(r['chat_id'])}) "
                     f"{'you' if r['direction'] == 'out' else ctx.cfg.who(r['sender_id'] or r['chat_id'])}: "
                     f"{' '.join((r['text'] or '').split())[:200]}" for r in ctx_rows[-80:])
    st = current(ctx)
    try:
        r = await ctx.engine.llm.chat(ChatRequest(
            system=PROMPT.format(name=ctx.cfg.get("persona.name", "the persona"), mood=st["mood"], now=S.hm(tz),
                                 why=f" (because of: {st['why']})" if st.get("why") else "",
                                 why_lang="in English" if str(ctx.cfg.get("persona.language") or "").lower() == "en"
                                 else "in Russian"),       # язык персоны: так «почему» читается и в пульте
            messages=[{"role": "user", "content": talk}], max_tokens=1500, reasoning="none"), role="service")
        m = re.search(r"\{.*\}", r.text or "", re.S)
        out = json.loads(m.group(0)) if m else {}
    except (LLMError, ValueError) as e:
        ctx.db.event("job_error", job="mood_drift", error=str(e)[:200])
        return
    if out.get("mood") and (out["mood"] != st["mood"] or (st.get("angry") and not out.get("angry"))):
        shift(ctx, out["mood"], str(out.get("why") or ""), angry=bool(out.get("angry")))


@hook("signals", order=12, guest=True)
def mood_signal(ctx):
    """v2: настроение дня как факт (что оно значит для персоны — в её реакции.md)."""
    st = current(ctx)
    m = st.get("mood")
    why = "" if ctx.is_foreign_chat else st.get("why")
    if not m or (m == "обычный" and not why):
        return None
    return f"mood of the day: {m}" + (f" (why: {why})" if why else "")


MOOD_EN = {"тихий день": "😶 quiet day", "так себе": "😒 so-so", "обычный": "🙂 normal", "болтливый": "😄 chatty"}


@hook("status", order=10)
def mood_status(ctx):
    """Пульт (по-английски): настроение и почему."""
    st = current(ctx)
    if not st.get("mood"):
        return None
    return "🌦 mood", MOOD_EN.get(st["mood"], st["mood"]) + (f" — {st['why']}" if st.get("why") else "")
