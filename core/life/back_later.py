"""«Напишу через 30 мин»: владелец сказал, что занят и вернётся, — персона это помнит.

Из его последних сообщений (за 6 ч) — к какому времени обещал вернуться: «через 30 мин», «ещё полчаса», «через час»,
«скоро напишу», «in 20 min», «brb»… Берётся самое позднее. «Ещё занят / работаю» после — продолжение того же: владелец
не вернулся. Написал что-то другое после последнего такого — вернулся, обещание закрыто.

Пока срок не вышел (+ graceMin) — пинки, «затишье» и «пропал посреди сцены» молчат: владелец предупредил.
Вышел, а его нет, — один раз персона сама напоминает о себе, своими словами (по её файлам). После напоминания ещё
holdMin обиды «бросил» нет — дальше обычная логика пинков.

behavior.backLater: {"graceMin": 10, "holdMin": 90}; false — выключено.
"""
from __future__ import annotations

import re
import time

from core.debug import thoughts
from core.life import state as S

DEFAULTS = {"graceMin": 10, "holdMin": 90}
WINDOW = 6 * 3600
MAX_MIN = 6 * 60

_N = r"(\d{1,3})"
RULES: list[tuple[re.Pattern, object]] = [
    (re.compile(rf"через\s+{_N}\s*(?:-?\s*)?(?:мин|м\b)", re.I), 1),
    (re.compile(rf"(?:ещё|еще)\s+{_N}\s*мин", re.I), 1),
    (re.compile(rf"(?:ещё|еще)\s+мин\w*\s+{_N}", re.I), 1),
    (re.compile(rf"{_N}\s*мин\w*\s+(?:и\s+)?(?:напишу|вернусь|приду|освобожусь|буду)", re.I), 1),
    (re.compile(rf"через\s+{_N}\s*час", re.I), 60),
    (re.compile(r"через\s+пол\s*-?\s*часа|(?:ещё|еще)\s+пол\s*-?\s*часа", re.I), 30),
    (re.compile(r"через\s+(?:один\s+)?час\b|(?:ещё|еще)\s+час\b", re.I), 60),
    (re.compile(r"через\s+(?:пару|пять|5)\s+мин", re.I), 5),
    (re.compile(r"\b(?:скоро|щас|сейчас)\s+(?:вернусь|напишу|приду|отпишу)|\b(?:вернусь|напишу|приду|отпишу)\s+скоро", re.I), 20),
    (re.compile(r"\b(?:напишу|вернусь|приду|отпишу)\s+(?:позже|попозже|потом)|\b(?:позже|попозже|потом)\s+(?:напишу|вернусь|приду)",
                re.I), 30),
    (re.compile(rf"\bin\s+{_N}\s*(?:min|m\b)", re.I), 1),
    (re.compile(r"\bbrb\b|\bbe right back\b", re.I), 10),
    (re.compile(r"\b(?:be back|text you) (?:later|soon)\b", re.I), 30),
]
STILL = re.compile(r"\b(?:ещё|еще|пока)\s+(?:занят|работаю|на работе|не могу)|^\W*(?:занят|работаю)\W*$|still busy", re.I)


def cfg(ctx) -> dict | None:
    c = ctx.cfg.get("behavior.backLater")
    if c is False:
        return None
    return {**DEFAULTS, **(c if isinstance(c, dict) else {})}


def minutes(text: str) -> int | None:
    """Через сколько минут владелец обещал вернуться (из его фразы); нет такого — None."""
    best = None
    for rx, k in RULES:
        m = rx.search(text or "")
        if m:
            n = int(m.group(1)) * k if m.groups() else k
            best = max(best or 0, min(n, MAX_MIN))
    return best


def promise(ctx, rows) -> dict | None:
    """{"ts": когда сказал, "due": к какому времени, "text": что} — если владелец ещё не вернулся; иначе None."""
    now, due, said, last = time.time(), 0.0, None, None
    for r in rows:
        if r["direction"] != "in" or now - r["ts"] > WINDOW:
            continue
        n = minutes(r["text"] or "")
        if n is not None:
            if r["ts"] + n * 60 > due:
                due, said = r["ts"] + n * 60, r
            last = r
        elif last is not None and not STILL.search(r["text"] or ""):
            due, said, last = 0.0, None, None      # написал что-то своё — вернулся
    return {"ts": said["ts"], "due": due, "text": said["text"]} if said else None


async def check(ctx) -> bool:
    """Вызывается из пинков раз в минуту. True — владелец предупредил, что занят: остальным пинкам молчать."""
    c = cfg(ctx)
    if not c:
        return False
    p = promise(ctx, S.owner_view(ctx, 60))
    if not p:
        return False
    now, st = time.time(), ctx.db.get("backLater", {}) or {}
    if st.get("ts") != p["ts"]:
        st = {"ts": p["ts"]}
    if now < p["due"] + c["graceMin"] * 60:
        return True                                 # ещё не время — ждём, не дёргаем
    if st.get("reminded"):
        return now - st["reminded"] < c["holdMin"] * 60
    if S.quiet_now(ctx) or S.asleep(ctx.db):
        st["reminded"] = now
        ctx.db.set("backLater", st)
        thoughts.decision(ctx, "backLater", "skip", "срок вышел, но тихие часы")
        return True
    if not S.can_initiate(ctx, ctx.cfg.owner_id, "back_later")[0]:
        return True                                 # общая пауза / лимит — повторим на следующей минуте, нечего дёргать пинками
    st["reminded"] = now
    ctx.db.set("backLater", st)
    tz = S.his_tz(ctx)
    late = round((now - p["due"]) / 60)
    thoughts.decision(ctx, "backLater", "write", f"обещано к {S.hm(tz, p['due'])}, нет уже {late} мин — напоминание")
    said = await ctx.say("\n".join([
        f"At {S.hm(tz, p['ts'])} the owner wrote: «{' '.join(p['text'].split())[:160]}» — that is, promised to be back "
        f"around {S.hm(tz, p['due'])}. It is {S.hm(tz)} now, {late} min later than that, and they still have not written.",
        "Remind them of yourself once — the way you do it, in your own words, 1–2 short messages. If you were in the "
        "middle of something (a scene, a conversation), you may call them back to it. Do not take offence seriously: "
        "they may have been held up.",
    ]), label="⏰ обещал вернуться")
    if said:
        S.record_initiate(ctx, ctx.cfg.owner_id, "back_later")
    return True
