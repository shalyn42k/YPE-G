"""Пульт в боте «мозг»: меню с кнопками для владельца — управляет персоной (юзерботом или чат-ботом).

Где открыть: в боте «мозг» — /start или /menu; если персона сама чат-бот (telegram.mode = bot) — то же меню
прямо в чате с ней (/start или /menu от владельца; остальные видят обычную персону).
Принимаются только сообщения владельца. Одно сообщение-меню обновляется на месте при нажатиях.
Настройки сохраняются в settings.json сразу, без перезапуска. Сборка из переписки — core/debug/panel_build.py.
Язык пульта — английский (решение владельца 2026-12-19: один язык, эмодзи — где помогают); «мозг» — core/debug/i18n.py.

.env: THOUGHTS_BOT_TOKEN (тот же бот, куда идут мысли). Выключить пульт в «мозге»: debug.panel = false.
"""
from __future__ import annotations

import asyncio
import json
import re
import logging
import os
import time
from pathlib import Path

from app.channels.botapi import Api
from app.skills import every, hook
from core.debug import panel_build as PB
from core.life import state as S

log = logging.getLogger("panel")
_task: asyncio.Task | None = None

# (подпись, путь, шаг, мин, макс, пример) — шанс показывается в процентах
FREQ = [("🔠 CAPS on strong reactions", "style.chat.capsChance", 0.05, 0, 1, "«NO WAY»"),
        ("🤏 1–3 word replies", "behavior.voice.tinyReply", 0.05, 0, 1, "«ok», «lol»"),
        ("🤬 swearing on emotions", "behavior.voice.mat", 0.05, 0, 1, ""),
        ("✂️ split messages longer than (words)", "style.chat.splitWords", 1, 4, 30, "")]


def B(text: str, data: str, style: str | None = None) -> dict:
    """Кнопка; style — цвет в Telegram (Bot API 9.4): primary — синяя, success — зелёная, danger — красная."""
    return {"text": text, "callback_data": data, **({"style": style} if style else {})}


def _name(ctx) -> str:
    return ctx.cfg.get("persona.name", "persona")


def _status(ctx) -> str:
    """Одна строка: спит / не спит / сон выключен, занята — чем и до скольки (время владельца)."""
    st = S.sleep_state(ctx.db)
    tz = S.his_tz(ctx)
    sleep = f"😴 asleep until {S.hm(tz, st.get('wakeAt'))}" if S.asleep(ctx.db) else "🙂 awake"
    if not ctx.cfg.get("behavior.sleep.enabled", True):
        sleep = "🙂 sleep mode off"
    busy = f"\n💼 busy until {S.hm(tz, S.busy_state(ctx.db)['until'])}: {S.busy_state(ctx.db).get('why') or 'things to do'}" \
        if S.busy(ctx.db) else ""
    return f"{sleep}{busy}"


def _session(ctx) -> str:
    started = ctx.db.session_started(ctx.cfg.owner_id)
    return f"chat memory since {S.hm(S.his_tz(ctx), started)}" if started else "chat memory is empty"


# вода на ходы — грубая оценка, мл на 1000 токенов (debug.water): охлаждение дата-центра + вода на выработку электричества.
# Ориентир: медианный запрос Gemini — 0,26 мл только на охлаждение (Google, 2025); с электростанцией — в 2–3 раза больше.
# Новые токены запроса и ответ считать дорого, кешированный запрос — почти даром.
WATER = {"inMl": 0.1, "cachedMl": 0.02, "outMl": 1.0}


def _spent(ctx) -> tuple[float, int, float]:
    """Сегодня (день владельца): сколько стоили ходы, сколько их было и примерно сколько литров воды на это ушло."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    day = dt.datetime.now(ZoneInfo(S.his_tz(ctx))).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    k = {**WATER, **(ctx.cfg.get("debug.water") or {})}
    cost, n, ml = 0.0, 0, 0.0
    for (d,) in ctx.db.conn.execute("SELECT data FROM events WHERE kind='turn' AND ts>=?", (day,)):
        try:
            t = json.loads(d)
            cost += float(t.get("cost") or 0)
            n += 1
            cached = int(t.get("cached") or 0)
            ml += ((max(0, int(t.get("prompt") or 0) - cached) * k["inMl"] + cached * k["cachedMl"]
                    + int(t.get("completion") or 0) * k["outMl"]) / 1000)
        except (ValueError, TypeError):
            pass
    return cost, n, ml / 1000


def _board(ctx) -> str:
    """Как персона сейчас: строки «что · значение» от включённых плагинов (хук status) + расход за день."""
    lines = []
    for h in ctx.engine.reg.hooks_for("status"):
        try:
            if r := h.func(ctx):
                lines.append(r)
        except Exception:
            log.exception("status %s", h.module)
    cost, n, water = _spent(ctx)
    lines.append(("💸 today", f"${cost:.2f} · {n} turns"))
    lines.append(("💧 water", (f"≈ {water:.1f} L" if water >= 0.1 else f"≈ {water * 1000:.0f} ml") + " for replies"))
    w = max(len(k) for k, _ in lines)
    esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out = []
    for k, v in lines:                      # длинное значение — переносом, не обрезкой
        parts = _wrap(str(v), WRAP) or [""]
        out.append(f"{k.ljust(w)}  {esc(parts[0])}")
        out += [f"{' ' * w}  {esc(x)}" for x in parts[1:4]]
    return "<pre>" + "\n".join(out) + "</pre>"


WRAP = 36


def _wrap(text: str, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    return lines + ([cur] if cur else [])


# --- экраны: (текст, кнопки) ------------------------------------------------------------
def _plugin_rows(ctx, where: str = "menu") -> list[list[dict]]:
    """Кнопки включённых плагинов (хук menu — главный экран, menu_persona — «Персонаж») — по строке на плагин."""
    rows = []
    for h in ctx.engine.reg.hooks_for(where):
        try:
            if row := h.func(ctx):
                rows.append(list(row))
        except Exception:
            log.exception("%s %s", where, h.module)
    return rows


def scr_main(ctx):
    """Главный — то, что нужно каждый день (кнопки плагинов: будильник, компьютер, состояние персоны), ниже — настройка."""
    return (f"<b>{_name(ctx)}</b>\n{_status(ctx)}\n{_board(ctx)}", [
        *_plugin_rows(ctx),
        [B("🧩 Plugins ›", "plugins"), B("⚙️ Settings ›", "tune")],
        [B("🎭 Persona ›", "persona"), B("🧹 Start chat over", "new?")],
        [B("✖️ Close", "close")]])


def scr_new(ctx):
    """Подтверждение «начать разговор заново» — чтобы не нажать случайно."""
    return ("<b>🧹 Start the chat over?</b>\n\nThe persona forgets the recent conversation "
            f"({_session(ctx)}). Long-term memory, diary and files stay.", [
        [B("🧹 Yes, start over", "new", "danger"), B("‹ Back", "main")]])


def scr_persona(ctx):
    return ("<b>🎭 Persona</b>\nfor when you change the persona's files\n\n"
            "🛠 <b>Build</b> — a new persona from a chat export\n"
            "🔍 <b>Check</b> — are all the persona's files in place\n"
            "📏 <b>Similarity</b> — how close the persona's replies are to the original", [
        [B("🛠 Build from chat export", "build", "primary")],
        [B("🔍 Check", "check"), B("📏 Similarity", "sim")],
        *_plugin_rows(ctx, "menu_persona"),
        [B("‹ Menu", "main")]])


BRAIN = {"brief": "results only", "checks": "turns with checks", "all": "everything (with dice)"}


def scr_tune(ctx):
    from core.debug.thoughts import level
    return ("<b>⚙️ Settings</b>\napplies right away, saved to settings.json", [
        [B("😴 Sleep ›", "sleep"), B("🎚 Frequencies ›", "freq")],
        [B(f"🧠 Brain shows: {BRAIN[level(ctx)]}", "brain")],
        [B("‹ Menu", "main")]])


def scr_sleep(ctx):
    c = ctx.cfg.get("behavior.sleep") or {}
    on = c.get("enabled", True)
    a, b = c.get("allowedHours") or [22, 5]
    w1, w2 = c.get("wakeWindow") or ["08:30", "10:30"]
    g = c.get("groggyAfter", 3)
    text = (f"<b>😴 Sleep</b>\n{_status(ctx)}\n\n"
            f"goes to bed between <b>{a}:00 – {b}:00</b> (persona's time)\n"
            f"wakes up between <b>{w1} – {w2}</b> (persona's time)\n"
            f"if woken up — the first <b>{g}</b> replies are sleepy\n\n"
            + ("sleep mode on — the persona sleeps at night and doesn't reply" if on
               else "sleep mode off — the persona never sleeps, always replies"))
    kb = [[B("🛏 Put to sleep", "s:sleep", "primary"), B("☀️ Wake up", "s:wake", "success")],
          [B(f"Sleep mode: {'✅ on' if on else '⛔ off'}", "s:toggle", None if on else "danger")],
          [B("− 1h", "s:a:-1"), B(f"🛏 from {a}:00", "noop"), B("+ 1h", "s:a:1")],
          [B("− 1h", "s:b:-1"), B(f"🛏 until {b}:00", "noop"), B("+ 1h", "s:b:1")],
          [B("− 30m", "s:w1:-30"), B(f"☀️ from {w1}", "noop"), B("+ 30m", "s:w1:30")],
          [B("− 30m", "s:w2:-30"), B(f"☀️ until {w2}", "noop"), B("+ 30m", "s:w2:30")],
          [B("−", "s:g:-1"), B(f"🥱 {g} sleepy replies", "noop"), B("+", "s:g:1")],
          [B("‹ Settings", "tune"), B("Menu", "main")]]
    return text, kb


def scr_freq(ctx):
    rows, lines = [], []
    for i, (label, path, step, _lo, _hi, ex) in enumerate(FREQ):
        v = ctx.cfg.get(path, 0) or 0
        shown = f"{round(float(v) * 100)}%" if isinstance(step, float) else f"{v}"
        lines.append(f"{label}: <b>{shown}</b>" + (f" — {ex}" if ex else ""))
        rows += [[B(label, "noop")], [B("−", f"f:{i}:-1"), B(shown, "noop"), B("+", f"f:{i}:1")]]
    return ("<b>🎚 Frequencies</b>\nhow often the persona does it, per reply\n\n" + "\n".join(lines),
            rows + [[B("‹ Settings", "tune"), B("Menu", "main")]])


def scr_check(ctx):
    from tools.builder.check import check
    probs = check(ctx.cfg.get("persona.dir"), None)
    return ("<b>🔍 Persona check</b>\n\n" + ("\n".join(probs) if probs else "✅ All the persona's files are in place."),
            [[B("‹ Persona", "persona")]])


def scr_sim(ctx):
    p = Path(ctx.cfg.get("builder.stats") or "")
    if not p.is_file():
        return ("<b>📏 Similarity</b>\n\nNo stats of the original yet — run 🛠 Build from chat export first.",
                [[B("‹ Persona", "persona")]])
    from tools.builder.compare import bot_msgs, compare
    from tools.builder.stats import analyze
    real = json.loads(p.read_text(encoding="utf-8"))["stats"]
    bot = analyze(bot_msgs(ctx.cfg.get("paths.db"), ctx.cfg.owner_id, 24), "bot")
    rows = compare(real, bot)
    score = round(100 * sum(r[3] for r in rows) / len(rows))
    names = {"words_median": "words per message", "one_word_%": "one-word replies, %", "with_comma_%": "with a comma, %",
             "all_caps_%": "in caps, %", "mat_%": "with swearing, %", "question_%": "with a question, %",
             "emoji_%": "with emoji, %"}
    lines = [f"{'✅' if ok else '⚠️'} {names[k]}: original <b>{a}</b> · bot <b>{b}</b>" for k, a, b, ok in rows if k in names]
    return (f"<b>📏 Writing similarity: {score}%</b>\nlast 24h, bot: {bot['messages']} messages\n\n" + "\n".join(lines),
            [[B("🔄 Refresh", "sim"), B("‹ Persona", "persona")]])


def _plug_state(ctx, p) -> tuple[bool, list[str]]:
    from app.plugins import enabled, enabled_names
    on = enabled(ctx.cfg, ctx.engine.reg, p.name)
    need = [r for r in p.requires if not enabled(ctx.cfg, ctx.engine.reg, r)] \
        if p.name in enabled_names(ctx.cfg, ctx.engine.reg) else []
    return on, need


# наборы плагинов: подпись и что это (сами списки — app/plugins.py PRESETS)
PRESET_UI = {"assistant": ("🧰 Assistant", "work help and stickers — no life, photos or relationship"),
             "friend": ("🙂 Friend", "life, photos, stickers, memes, writes first, grudges, promises — and work help"),
             "full": ("🎭 Whole persona", "every plugin on")}
MARK = {"on": "✅", "off": "⛔", "err": "⚠️"}


def _meta(p) -> dict:
    """plugin.json целиком — для summary (короткое описание для пульта, по-английски)."""
    try:
        return json.loads((Path(p.path) / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _esc(t) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def scr_plugins(ctx):
    """Коротко: по кнопке на плагин (✅ включён · ⛔ выключен · ⚠️ не работает), описание и выключатель — в карточке."""
    plugs = sorted(ctx.engine.reg.plugins.values(), key=lambda p: re.sub(r"^\W+", "", p.title).lower())   # без эмодзи
    if not plugs:
        return ("<b>🧩 Plugins</b>\n\nNone installed. A plugin is a folder with plugin.json in plugins/ "
                "(or data/plugins/), see docs/setup.md.", [[B("‹ Menu", "main")]])
    rows, cell = [], []
    for p in plugs:
        on, need = _plug_state(ctx, p)
        mark = MARK["err"] if p.error or need else MARK["on"] if on else MARK["off"]
        cell.append(B(f"{mark} {p.title}", f"pc:{p.name}"))
        if len(cell) == 2:
            rows.append(cell)
            cell = []
    if cell:
        rows.append(cell)
    from app.plugins import PRESETS
    presets = [[B(PRESET_UI.get(k, (title,))[0], f"preset:{k}") for k, (title, _) in PRESETS.items()]]
    n_on = sum(_plug_state(ctx, p)[0] for p in plugs)
    return (f"<b>🧩 Plugins</b> · {n_on} of {len(plugs)} on\n✅ on · ⛔ off · ⚠️ not working\n"
            "tap a plugin for what it does and its switch; the sets below switch many at once",
            rows + presets + [[B("‹ Menu", "main")]])


def scr_preset(ctx, key: str):
    """Набор меняет много плагинов разом — сначала показать, что включится и выключится."""
    from app.plugins import PRESETS, enabled_names
    title, why = PRESET_UI.get(key, (PRESETS[key][0], ""))
    want = PRESETS[key][1]
    plugs = {p.name: p for p in ctx.engine.reg.plugins.values() if not p.error}
    keep = {"persona_switch", "learning"}
    now = enabled_names(ctx.cfg, ctx.engine.reg)
    on = set(plugs) if "*" in want else {n for n in want if n in plugs} | (keep & now)
    turn_on = sorted(plugs[n].title for n in on - now if n in plugs)
    turn_off = sorted(plugs[n].title for n in (now & set(plugs)) - on - keep)
    text = (f"<b>{title}</b>\n{why}\n\n"
            + (f"✅ turns on: {', '.join(turn_on)}\n" if turn_on else "")
            + (f"⛔ turns off: {', '.join(turn_off)}\n" if turn_off else "")
            + ("" if turn_on or turn_off else "nothing changes — this set is already on\n"))
    return text, [[B(f"Apply {title}", f"preset!:{key}", "primary"), B("‹ Back", "plugins")]]


def scr_plugin(ctx, name: str):
    p = ctx.engine.reg.plugins.get(name)
    if not p:
        return scr_plugins(ctx)
    on, need = _plug_state(ctx, p)
    meta = _meta(p)
    summary = meta.get("summary") or ""
    d = meta.get("defaults") or p.defaults or {}
    own = ((d.get("plugins") or {}).get(p.name) if isinstance(d.get("plugins"), dict) else None) or {}
    keys = ", ".join(own)                                  # свои ключи plugins.<имя>.* — подсказка для settings.json
    text = (f"<b>{_esc(p.title)}</b> · v{p.version} · {MARK['on'] + ' on' if on else MARK['off'] + ' off'}\n\n"
            + (_esc(summary) if summary else "<i>no description yet</i>")
            + (f"\n\n<blockquote expandable>⚙️ settings: plugins.{p.name} · {_esc(keys)}</blockquote>" if keys else "")
            + (f"\n\n{MARK['err']} <b>Error:</b> {_esc(p.error)}" if p.error else "")
            + (f"\n\n{MARK['err']} Needs: {', '.join(need)}" if need else ""))
    kb = [] if p.error else [[B("⛔ Turn off", f"p:{name}", "danger") if on else B("✅ Turn on", f"p:{name}", "success")]]
    kb += [[B(f"{label} ›", data)] for label, data in (meta.get("screens") or {}).items() if on]
    return text[:4000], kb + [[B("‹ Plugins", "plugins"), B("Menu", "main")]]


# --- действия -----------------------------------------------------------------------------
def _hhmm(s: str, delta_min: int) -> str:
    h, m = map(int, s.split(":"))
    t = (h * 60 + m + delta_min) % (24 * 60)
    return f"{t // 60:02d}:{t % 60:02d}"


def act(ctx, data: str):
    """Нажатие → (экран, всплывашка)."""
    cfg = ctx.cfg
    if data.startswith("preset:"):
        return scr_preset(ctx, data[7:]), None
    if data.startswith("preset!:"):
        from app.plugins import apply_preset
        on = apply_preset(cfg, ctx.engine.reg, data[8:])
        return scr_plugins(ctx), f"{PRESET_UI.get(data[8:], ('Set',))[0]}: {len(on)} on"
    if data.startswith("p:"):
        from app.plugins import toggle
        on = toggle(cfg, data[2:], ctx.engine.reg)
        return scr_plugin(ctx, data[2:]), ("✅ on" if on else "⛔ off")
    if data.startswith("pc:"):
        return scr_plugin(ctx, data[3:]), None
    if data in ("main", "tune", "sleep", "freq", "check", "sim", "plugins", "persona"):
        return globals()[f"scr_{data}"](ctx), None
    if data == "new?":
        return scr_new(ctx), None
    if data == "brain":                      # уровень подробности «мозга» по кругу
        from core.debug.thoughts import LEVELS, level
        nxt = LEVELS[(LEVELS.index(level(ctx)) + 1) % len(LEVELS)]
        cfg.set("debug.thoughtsLevel", nxt)
        return scr_tune(ctx), "🧠 Brain shows: " + BRAIN[nxt]
    if data == "new":
        from core.core.menu import new_session
        new_session(ctx, cfg.owner_id)
        return scr_main(ctx), "🧹 Chat started over"
    if data.startswith("s:"):
        _, what, *rest = data.split(":")
        c = cfg.get("behavior.sleep") or {}
        note = None
        if what == "sleep":
            if not c.get("enabled", True):
                note = "Sleep mode is off"
            else:
                S.go_sleep(ctx)
                note = "🛏 Put to sleep"
        elif what == "wake":
            s = S.sleep_state(ctx.db)
            ctx.db.set("sleep", {**s, "asleep": False, "wakeAt": time.time(), "greeted": True})
            note = "☀️ Woken up"
        elif what == "toggle":
            cfg.set("behavior.sleep.enabled", not c.get("enabled", True))
        elif what in ("a", "b"):
            h = list(c.get("allowedHours") or [22, 5])
            i = 0 if what == "a" else 1
            h[i] = (h[i] + int(rest[0])) % 24
            cfg.set("behavior.sleep.allowedHours", h)
        elif what in ("w1", "w2"):
            w = list(c.get("wakeWindow") or ["08:30", "10:30"])
            i = 0 if what == "w1" else 1
            w[i] = _hhmm(w[i], int(rest[0]))
            cfg.set("behavior.sleep.wakeWindow", w)
        elif what == "g":
            cfg.set("behavior.sleep.groggyAfter", max(1, min(20, int(c.get("groggyAfter", 3)) + int(rest[0]))))
        return scr_sleep(ctx), note
    if data.startswith("f:"):
        _, i, d = data.split(":")
        label, path, step, lo, hi, _ex = FREQ[int(i)]
        v = cfg.get(path, 0) or 0
        nv = max(lo, min(hi, round(v + step * int(d), 2)))
        cfg.set(path, int(nv) if isinstance(step, int) else nv)
        return scr_freq(ctx), None
    for h in ctx.engine.reg.hooks_for("panel"):     # экраны плагинов
        if (r := h.func(ctx, data)) is not None:
            return r
    return None, None


# --- Bot API -------------------------------------------------------------------------------
def _markup(kb):
    return {"inline_keyboard": kb}


async def _show(api, where, scr, new: bool = False, ctx=None):
    text, kb = scr
    if new:
        return await api("sendMessage", chat_id=where[0], text=text, parse_mode="HTML", reply_markup=_markup(kb))
    return await api("editMessageText", chat_id=where[0], message_id=where[1], text=text, parse_mode="HTML",
                     reply_markup=_markup(kb))


async def handle(ctx, api, upd: dict) -> bool:
    """Одно обновление (из бота «мозг» или из чата с персонажем-чат-ботом). True — это было для пульта."""
    owner = ctx.cfg.owner_id
    if "callback_query" in upd:
        q = upd["callback_query"]
        if q.get("from", {}).get("id") != owner:
            return False
        data, m = q.get("data", ""), q.get("message") or {}
        where = (m.get("chat", {}).get("id"), m.get("message_id"))
        if data == "close":
            await api("deleteMessage", chat_id=where[0], message_id=where[1])
            await api("answerCallbackQuery", callback_query_id=q["id"])
            return True
        if data == "noop":
            await api("answerCallbackQuery", callback_query_id=q["id"])
            return True
        try:
            if data == "build":
                data = "b:start"
            if data.startswith("b:"):
                scr, note = await PB.act(ctx, api, data, where)
            else:
                scr, note = act(ctx, data)
        except Exception as e:
            log.exception("panel %s", data)
            scr, note = None, f"Error: {e}"[:190]
        await api("answerCallbackQuery", callback_query_id=q["id"], **({"text": note} if note else {}))
        if scr:
            await _show(api, where, scr, ctx=ctx)
        return True
    msg = upd.get("message") or {}
    if msg.get("from", {}).get("id") != owner or msg.get("chat", {}).get("type", "private") != "private":
        return False
    chat = msg["chat"]["id"]
    doc = msg.get("document")
    if doc:
        name = (doc.get("file_name") or "").lower()
        if PB.st(ctx).get("step") in (None, "await_file") and (PB.st(ctx).get("step") == "await_file" or name == "result.json"
                                                                  or re.fullmatch(r"messages\d*\.html", name)):
            err = await PB.receive(ctx, api, doc)
            await _show(api, (chat, None), (f"Error: {err}", [[B("‹ Menu", "main")]]) if err else PB.screen(ctx), new=True, ctx=ctx)
            return True
        return False
    text = (msg.get("text") or "").strip().lower()
    if text.startswith(("/start", "/menu")):
        await _show(api, (chat, None), scr_main(ctx), new=True, ctx=ctx)
        await api("deleteMessage", chat_id=chat, message_id=msg["message_id"])
        return True
    return False


@hook("control")
async def in_bot(ctx, upd):
    """Персона — чат-бот: меню прямо в чате с ней (владельцу)."""
    api = getattr(ctx.channel, "api", None)
    if api is None or getattr(ctx.channel, "name", "") != "bot":
        return False
    return await handle(ctx, api, upd)


async def _poll(ctx) -> None:
    api = Api(os.environ["THOUGHTS_BOT_TOKEN"], ctx.cfg.get("debug.panelApiBase"))
    await api("setMyCommands", commands=[{"command": "menu", "description": "Persona menu"}])
    offset = 0
    while True:
        try:
            r = await api("getUpdates", offset=offset, timeout=30, allowed_updates=["message", "callback_query"])
            if not r.get("ok"):
                log.warning("пульт: getUpdates %s", r.get("description"))
                await asyncio.sleep(30)
                continue
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                await handle(ctx, api, u)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("пульт: %s", e)
            await asyncio.sleep(10)


@every("1m")
async def panel_keepalive(ctx):
    """Держит опрос бота «мозг» живым (запускается с первой минутой работы)."""
    global _task
    if not os.environ.get("THOUGHTS_BOT_TOKEN") or not ctx.cfg.get("debug.panel", True):
        return
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_poll(ctx))
