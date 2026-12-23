"""Срез длины последним шагом (только при `behavior.voice.lengthAfterHooks: true`).

Ход v2 кладёт предел в `ctx.report["length_cap"]` (`length`, `allow`, `extra`); этот хук идёт после всех исходящих
(order 999 — последний, выше не ставить) и режет то, что реально уйдёт: после деления «а / б» и других фильтров.
Единица счёта — непустая строка пузыря. Ремарки: `behavior.voice.actionsInLength` (считаются наравне с репликой) или
`actionsMax` (сколько сверх реплик); без них — не считаются, всего строк не больше 2 × allow. Нет предела (служебный
`uncapped`, пустая длина, v1) или нет среза — текст возвращается как есть. Хук ничего не добавляет и не вызывает.
"""
from __future__ import annotations

from app.skills import hook
from app.text import cap_bubbles, count_lines, voice_mode


@hook("outgoing", order=999)
def cap_length(ctx, text):
    cap = ctx.report.get("length_cap")
    if not cap or not text:
        return text
    in_length, actions_max, _ = voice_mode(ctx.cfg.get)
    out, info = cap_bubbles(text, cap["allow"], in_length, actions_max)
    lines_in = count_lines(text)[0]
    lines_out, actions_out = count_lines(out)
    ctx.report["length_cut"] = {"lines_in": lines_in, "lines_out": lines_out, "actions_out": actions_out,
                                **({"kept_first": True} if info.get("kept_first") else {})}
    if info["cut"]:
        ctx.engine.db.event("suppressed", what="over_length", chat=ctx.chat_id, length=cap["length"], lines=info["cut"])
    return out
