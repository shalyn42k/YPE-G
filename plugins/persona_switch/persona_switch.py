"""Смена персоны из пульта: выбрать → проверка, что память не смешается → перезапуск с --persona <id>.

Память не смешивается, потому что у каждой персоны свои файлы: база (история, сессии, память), рабочая папка
(memory/, MEMORY.md, медиа, бэкапы), галерея и сессия Telegram — пути выводятся из id персоны. Если в settings.json
какой-то из этих путей задан явно, он общий для всех персон — тогда переключение запрещено.
"""
from __future__ import annotations

from pathlib import Path

from app.sdk import button as B, home_persona, hook, peek_config, personas, request_restart

# что у каждой персоны должно быть своим — иначе одна прочтёт переписку другой
OWN = {"paths.db": "database (history, memory)", "paths.state": "working folder (memory/, media)",
       "paths.gallery": "gallery", "telegram.session": "Telegram session"}


def _same(a, b) -> bool:
    return bool(a) and bool(b) and Path(a).resolve() == Path(b).resolve()


def check(ctx, pid: str):
    """(конфиг персоны или None, проблемы — блокируют, заметки — просто знать)."""
    try:
        cfg = peek_config(ctx, pid)
    except ValueError as e:
        return None, [str(e)], []
    problems, notes = [], []
    for key, what in OWN.items():
        if _same(cfg.get(key), ctx.cfg.get(key)):
            problems.append(f"shared {what}: <code>{cfg.get(key)}</code> — set in settings.json ({key}); "
                            f"remove the key so each persona has its own")
    mode = cfg.get("telegram.mode")
    if mode == "userbot":
        sess = Path(cfg.get("telegram.session") or "")
        if not sess.is_file():
            problems.append(f"not logged in to Telegram: <code>PERSONA={pid} python -m tools.tg_login send-code +7…</code>")
        notes.append("userbot: a different Telegram account (own session)")
    elif mode == "bot":
        notes.append("the same chat bot: you still see old messages in the chat, the persona doesn't — it has its own database. "
                     "Don't reply to old messages: the quote would get into its context")
    return cfg, problems, notes


def _cur(ctx) -> str:
    return str(ctx.cfg.get("persona.id") or "")


@hook("menu_persona")
def menu_button(ctx):
    return [B(f"🎭 Switch persona · now {ctx.cfg.get('persona.name') or _cur(ctx)}", "ps:list")]


def scr_list(ctx):
    cur, home = _cur(ctx), home_persona(ctx)
    rows = []
    for pid in personas(ctx):
        mark = "✅ " if pid == cur else ""
        rows.append([B(f"{mark}{pid}{' 🏠' if pid == home else ''}", "noop" if pid == cur else f"ps:pick:{pid}")])
    text = (f"🎭 <b>Personas</b>\nnow: <b>{cur}</b> · home 🏠: <b>{home or '—'}</b>\n\n"
            "Switching restarts the process. Temporary: restarting the container brings back the home one. "
            "Each persona has its own memory, chats don't mix.")
    return text, rows + [[B("‹ Menu", "main")]]


def scr_pick(ctx, pid: str):
    cfg, problems, notes = check(ctx, pid)
    name = cfg.get("persona.name", pid) if cfg else pid
    lines = [f"🎭 <b>{name}</b> ({pid})"]
    if cfg:
        lines.append(f"database: <code>{cfg.get('paths.db')}</code>")
    lines += [f"❌ {p}" for p in problems] + [f"ℹ️ {n}" for n in notes]
    if problems:
        return "\n\n".join(lines), [[B("‹ Personas", "ps:list")]]
    lines.append("Restart with this persona? The bot will be gone for a few seconds.")
    return "\n\n".join(lines), [[B("✅ Switch", f"ps:go:{pid}"), B("‹ Personas", "ps:list")]]


@hook("panel")
def on_press(ctx, data: str):
    if not data.startswith("ps:"):
        return None
    what, _, pid = data[3:].partition(":")
    if what == "list":
        return scr_list(ctx), None
    if what == "pick":
        return scr_pick(ctx, pid), None
    if what == "go":
        if pid == _cur(ctx):
            return scr_list(ctx), "Already active"
        cfg, problems, _ = check(ctx, pid)       # ещё раз: могли поменять settings.json, пока смотрел
        if problems or pid not in personas(ctx):
            return scr_pick(ctx, pid), "Can't — see the reasons"
        request_restart(None if pid == home_persona(ctx) else pid)
        name = cfg.get("persona.name", pid)
        return (f"🔄 Restarting with <b>{name}</b>…\nopen the menu again in a few seconds (/menu)",
                []), "🔄 Restarting"
    return None
