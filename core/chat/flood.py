"""Не заваливать сообщениями, когда собеседник молчит.

Когда персона пишет сама (первой, рассказать новость, «осмотрелась в чате», догоняющее «ну??»), а собеседник ещё не
ответил на предыдущее, — всего подряд без его ответа (ответ персоны на его сообщение не в счёт) не больше
behavior.maxUnanswered сообщений (по умолчанию 4). Лишние пузыри срезаются, а если лимит уже выбран — ход молчит.
Ответ на сообщение собеседника не трогается: там пачка может быть длинной (ржёт, возмущается), его сообщение лимит
обнуляет.
"""
from __future__ import annotations

from app.skills import hook
from app.text import split_bubbles

DEFAULT = 4


REPLY_GAP = 180         # пузыри персоны после сообщения собеседника с паузами меньше этого — одна пачка-ответ


def unanswered(ctx) -> int:
    """Сколько сообщений персоны подряд «без ответа собеседника». ОТВЕТ персоны на его последнее (первая пачка сразу
    после него) не в счёт: это ответ, а не навязчивость. Иначе после длинного ответа (7 пузырей) любое «эй» персоны
    срезалось целиком."""
    rows = ctx.db.conn.execute("SELECT direction, ts FROM messages WHERE chat_id=? ORDER BY ts DESC, id DESC LIMIT 50",
                               (ctx.chat_id,)).fetchall()
    mine = []
    for r in rows:
        if r["direction"] == "in":
            break
        mine.append(r["ts"])
    else:
        return len(mine)                     # сообщений собеседника не видно — считаем всё
    mine.reverse()
    if not mine:
        return 0
    i = 1
    while i < len(mine) and mine[i] - mine[i - 1] < REPLY_GAP:   # пропустить пачку-ответ
        i += 1
    return len(mine) - i


@hook("outgoing", order=85)
def cap_unanswered(ctx, text):
    if ctx.batch or ctx.is_group or ctx.report.get("uncapped"):   # ответ собеседнику / группа / обещанное (ctx.say uncapped)
        return text
    cap = int(ctx.cfg.get("behavior.maxUnanswered", DEFAULT) or 0)
    if cap <= 0:
        return text
    room = cap - unanswered(ctx)
    if room <= 0:
        ctx.report["flood"] = ctx.report["silent_why"] = f"уже {cap} сообщений подряд без ответа — молчит"
        return None
    bubbles = split_bubbles(text)
    if len(bubbles) <= room:
        return text
    ctx.report["flood"] = f"срезано {len(bubbles) - room} из {len(bubbles)}: без ответа не больше {cap}"
    return "\n\n".join(b.text for b in bubbles[:room])
