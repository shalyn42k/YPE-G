"""Плагин «яндере»: особый режим по паролю. Включается паролем ТОЛЬКО от владельца, держится до конца его дня;
персона может войти/выйти сама (yandere_set). В гостях и группах не действует.
Конфиг: plugins.yandere = {"on": "пароль вкл", "off": "пароль выкл"}. Флаг для правил персоны: yandere.
Другие навыки узнают о режиме по флагу (ctx.report["flags"]), а не импортом — плагин можно выключить."""
from __future__ import annotations

import re
from typing import Annotated

from app.sdk import hook, plugin_cfg, tool
from app.sdk import state as S

FRAME = ("[You are in your yandere mood now («{on}» is the mode password, NOT about sleep).\n{how}\n"
         "Do not announce the mode. You may leave it yourself when you are tired of it (yandere_set off), silently.]")


def how(ctx) -> str:
    """Как персона ведёт себя в режиме — раздел «## яндере» её реакции.md (шаблон — persona/ плагина; персона главнее)."""
    for layer in ctx.persona.layers():
        p = layer / "реакции.md"
        if p.is_file():
            m = re.search(r"^##\s*яндере\s*\n(.*?)(?=^##\s|\Z)", p.read_text(encoding="utf-8"), re.M | re.S)
            if m and m.group(1).strip():
                return m.group(1).strip()
    return ""


def _words(ctx):
    m = plugin_cfg(ctx, "yandere")
    return m.get("on"), m.get("off")


def active(ctx) -> bool:
    """Режим есть, только если владелец задал пароль (plugins.yandere.on): без него ни владелец, ни персона его не включат."""
    return bool(_words(ctx)[0]) and ctx.is_owner and not ctx.is_group and S.yandere_on(ctx) and not S.asleep(ctx.db)


@tool(access="owner")
async def yandere_set(ctx, on: Annotated[bool, "enter (true) or leave (false)"]) -> str:
    """Enter or leave your yandere mood — by the vibe, yourself. Never announce it in the chat."""
    if on and not _words(ctx)[0]:
        return "you do not have this mode"
    S.set_yandere(ctx, bool(on), "self")
    return "ok"


@hook("incoming", order=30)
def password(ctx, msg):
    on, _ = _words(ctx)
    if on and ctx.is_owner and not msg.is_group and re.search(re.escape(on), msg.text or "", re.I) and not S.yandere_on(ctx):
        S.set_yandere(ctx, True, "password")
    return None


@hook("flags")
def mode_flag(ctx):
    return {"yandere"} if active(ctx) else set()


@hook("notes", order=30)
def mode_note(ctx, topic):
    if not active(ctx):
        return None
    on, off = _words(ctx)
    note = FRAME.format(on=on, how=how(ctx))
    if off and re.search(re.escape(off), ctx.text, re.I):
        note += f"\n[The owner asks you to leave yandere («{off}») — decide yourself.]"
    return note


@hook("signals", order=30)
def mode_signal(ctx):
    """v2: яндере включено — факт (как персона в нём себя ведёт — раздел «## яндере» её реакции.md)."""
    return "mode: yandere" if active(ctx) else None
