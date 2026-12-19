"""«Печатает…» без сообщения — хотела что-то добавить и передумала. Без модели.

Не таймер, а реакция на момент: владелец написал что-то цепляющее (вопрос, личное, длинное), персона ответила коротко,
и 1–6 мин тишины — тогда один бросок на этот момент (behavior.ghost.chance, 35%). ≤3 в день, тихие часы, не во сне.
"""
from __future__ import annotations

import random
import re
import time

from app.skills import every
from core.debug import thoughts
from core.life import state as S

HOOKY = re.compile(r"\?|\b(люблю|скучаю|прости|извини|обид\S*|честно|правда|почему|зачем|грустно|плохо|устал\S*|"
                   r"злишься|нравлюсь|нравится|ревну\S*|боюсь|страшно)\b", re.I)


def moment(rows) -> tuple[float, str] | None:
    """(ts последнего ответа персоны, почему цепляет) — если последнее слово её, короткое, а перед ним — цепляющее
    сообщение владельца."""
    if not rows or rows[-1]["direction"] != "out":
        return None
    i = len(rows)
    while i > 0 and rows[i - 1]["direction"] == "out":
        i -= 1
    if i == 0:
        return None
    hers = " ".join((r["text"] or "") for r in rows[i:])
    his = (rows[i - 1]["text"] or "").strip()
    if len(hers.split()) > 6:
        return None                       # ответила развёрнуто — колебаться не о чем
    why = "вопрос" if "?" in his else "личное" if HOOKY.search(his) else "длинное" if len(his.split()) >= 15 else ""
    return (rows[-1]["ts"], why) if why else None


@every("1m")
async def ghost(ctx):
    if S.asleep(ctx.db) or S.quiet_now(ctx):
        return
    owner = ctx.cfg.owner_id
    today = S.day(S.his_tz(ctx))
    st = ctx.db.get("ghost", {}) or {}
    if st.get("day") != today:
        st = {"day": today, "n": 0, "moment": st.get("moment", 0)}
    m = moment(S.owner_view(ctx, 8))
    if not m or m[0] == st.get("moment"):
        return                                         # нет повода или этот момент уже разыгран
    since = time.time() - m[0]
    if since < 60 or since > 6 * 60 or ctx.engine.busy(owner):
        return
    st["moment"] = m[0]
    ctx.db.set("ghost", st)
    cfg = ctx.cfg.get("behavior.ghost") or {}
    if st["n"] >= cfg.get("perDay", 3):
        thoughts.decision(ctx, "ghost", "skip", "дневной лимит")
        return
    p = float(cfg.get("chance", 0.35))
    roll = random.random()
    thoughts.roll_line(ctx, "⌨️ «печатает» без сообщения", p, roll, f"повод: {m[1]}, ответ был короткий")
    if roll >= p:
        thoughts.decision(ctx, "ghost", "skip", f"кубик не выпал ({m[1]})")
        return
    st["n"] += 1
    ctx.db.set("ghost", st)
    thoughts.decision(ctx, "ghost", "write", f"«печатает» без сообщения ({m[1]})")
    await ctx.act("typing", random.uniform(4, 15), chat_id=owner)
