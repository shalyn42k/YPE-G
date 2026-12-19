"""Пасхалки: слово-триггер → случайная заготовка без модели (в любом чате, даже если занята; не во сне).
Настройки: plugins.eggs.items = [{"match": "слово|🍇", "replies": ["ответ раз", "ответ два"]}]
(в persona.json или settings.json); plugins.eggs.cooldownH (12) — одна пасхалка в чате не чаще раза в столько часов;
plugins.eggs.maxWords (6) — только на короткое сообщение: в разговоре, где слово просто встретилось,
отвечает модель (иначе персонаж с работой в кофейне на каждое «кофе» отвечал бы одной и той же шуткой)."""
from __future__ import annotations

import random
import re
import time

from app.sdk import Gate, hook, plugin_cfg, state as S


@hook("gate", order=10)
def easter_eggs(ctx, batch):
    if S.asleep(ctx.db):
        return None
    cfg = plugin_cfg(ctx, "eggs")
    text = ctx.text or ""
    if len(text.split()) > int(cfg.get("maxWords", 6)):
        return None
    key = f"eggs:last:{ctx.chat_id}"
    last = ctx.db.get(key, {}) or {}
    for egg in cfg.get("items") or []:
        if re.search(egg["match"], text, re.I):
            if time.time() - float(last.get(egg["match"], 0)) < float(cfg.get("cooldownH", 12)) * 3600:
                return None
            ctx.db.set(key, {**last, egg["match"]: time.time()})
            ctx.report["group_direct"] = True
            return Gate(f"🥚 Пасхалка: {egg['match'][:30]}", random.choice(egg["replies"]))
    return None
