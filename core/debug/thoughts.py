"""«Мозг»: мысли и решения персоны — в отдельного Telegram-бота владельцу, в реальном времени.

Один ход = одно сообщение: повод → гейт → кубики → пришло → думала → сделала → итог (+ цена).
Каждый бросок кубика фоновых задач — отдельной строкой. Раз в час — сводка решений.

.env:   THOUGHTS_BOT_TOKEN=<токен бота, куда слать>
конфиг: "debug": {"thoughts": true, "thoughtsChat": <id, по умолчанию владелец>, "thoughtsLevel": "checks"}
Уровни (меню → 🎛 Тюнинг → 🧠): brief — только итоги ходов, где что-то сделала; checks — каждый ход с проверками
(какие гейты прошли/остановили, что увидело зрение, какие подсказки попали в промпт); all — плюс каждый бросок кубика.
Выключить на ходу: файл memory/.thoughts-off (в paths.state или папке персоны) или db.set("thoughts_off", true).
Копия в базу: каждое сообщение «мозга» — событие brain (debug.thoughtsDb, по умолчанию да; хранится
debug.thoughtsDbDays = 7 дней). Читать: python -m tools.brain (в контейнере). Пишется и без THOUGHTS_BOT_TOKEN.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time

import aiohttp

from app.skills import every, hook
from core.debug.i18n import STATUS, status, t, tr, tr_head
from core.debug.i18n import brain_lang as lang_of
from core.life.state import his_tz, hm

log = logging.getLogger("thoughts")

_queue: asyncio.Queue | None = None
_task: asyncio.Task | None = None

LABEL = {"proactive": "✍️ Начать разговор", "lull": "💬 Продолжить затихший разговор",
         "nudge": "👊 Пинок за неотвеченный вопрос", "ghost": "⌨️ «Печатает» без сообщения",
         "busy": "⏸ Ответ после занятости", "snitch": "🗣 Рассказать про другие чаты",
         "group_share": "👥 Пост в группу", "grudge": "😤 Обида: игнорит в личке, а в группе пишет"}


def _bot() -> bool:
    return bool(os.environ.get("THOUGHTS_BOT_TOKEN"))


def _to_db(ctx) -> bool:
    return bool(ctx.cfg.get("debug.thoughtsDb", True))


def _enabled(ctx) -> bool:
    """«Мозг» включён и ему есть куда писать: в бота (токен) и/или в базу (debug.thoughtsDb)."""
    return (_bot() or _to_db(ctx)) and ctx.cfg.get("debug.thoughts", True) \
        and not ctx.db.get("thoughts_off", False) and not ctx.persona.find("memory/.thoughts-off")


def post(ctx, text: str, full: str | None = None) -> None:
    """Поставить сообщение в очередь (отправка с паузой 0.7 с, без звука). У сообщений других модулей («🌦 Настроение: …»)
    переводится заголовок, если «мозг» на английском (core/debug/i18n); свои строки «мозга» уже на его языке."""
    global _queue, _task
    if not _enabled(ctx):
        return
    text = tr_head(ctx, text)
    if _to_db(ctx):                              # копия в базу — чтобы разбирать ходы потом (python -m tools.brain)
        ctx.db.event("brain", chat=getattr(ctx, "chat_id", None), text=tr_head(ctx, full) if full else text)
    if not _bot():
        return
    if _queue is None:
        _queue = asyncio.Queue()
    if _task is None or _task.done():
        chat = ctx.cfg.get("debug.thoughtsChat") or ctx.cfg.owner_id
        _task = asyncio.get_running_loop().create_task(_sender(int(chat)))
    _queue.put_nowait(text[:3990])


def photo(ctx, data: bytes, caption: str = "") -> None:
    """Картинку — в «мозг» (только в бота, под спойлером, без звука): посмотреть, что нарисовал генератор."""
    global _queue, _task
    if not _enabled(ctx) or not _bot() or not data:
        return
    if _queue is None:
        _queue = asyncio.Queue()
    if _task is None or _task.done():
        chat = ctx.cfg.get("debug.thoughtsChat") or ctx.cfg.owner_id
        _task = asyncio.get_running_loop().create_task(_sender(int(chat)))
    _queue.put_nowait((data, tr_head(ctx, caption)[:1000]))


async def _sender(chat: int) -> None:
    token = os.environ["THOUGHTS_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        while True:
            text = await _queue.get()
            try:
                if isinstance(text, tuple):
                    form = aiohttp.FormData()
                    for k, v in (("chat_id", str(chat)), ("caption", text[1]), ("has_spoiler", "true"),
                                 ("disable_notification", "true")):
                        form.add_field(k, v)
                    form.add_field("photo", text[0], filename="photo.jpg", content_type="image/jpeg")
                    await s.post(f"https://api.telegram.org/bot{token}/sendPhoto", data=form)
                    await asyncio.sleep(0.7)
                    continue
                await s.post(url, json={"chat_id": chat, "text": text, "disable_notification": True,
                                        "link_preview_options": {"is_disabled": True}})
            except Exception as e:
                log.debug("мозг: %s", e)
            await asyncio.sleep(0.7)


LEVELS = ("brief", "checks", "all")


def level(ctx) -> str:
    lv = ctx.cfg.get("debug.thoughtsLevel") or "checks"
    return lv if lv in LEVELS else "checks"


def roll_line(ctx, label: str, chance: float, roll: float, extra: str = "") -> None:
    """Бросок фоновой задачи. В «мозг» — только выпавшие (промахи — в часовую сводку); уровень all — каждый."""
    ok = roll < chance
    if not ok and level(ctx) != "all":
        return
    post(ctx, f"🎲 {hm(his_tz(ctx))} {tr(ctx, label)}: {t(ctx, 'chance')} {chance * 100:.1f}% · {t(ctx, 'rolled')} {roll * 100:.1f} → "
              f"{t(ctx, 'yes') if ok else t(ctx, 'no')}{' · ' + tr(ctx, extra) if extra else ''}")


def decision(ctx, script: str, outcome: str, reason: str) -> None:
    """Решение фоновой задачи (сделала / почему нет) — в журнал для часовой сводки."""
    ctx.db.event("decision", s=script, o=outcome, r=reason[:120])


# --- ход -------------------------------------------------------------------------------
def label_of(ctx) -> str:
    if ctx.report.get("label"):
        return tr(ctx, ctx.report["label"])
    if ctx.is_group:
        return "👥 " + (ctx.cfg.person(ctx.chat_id).get("name") or str(ctx.chat_id))
    if ctx.is_owner:
        return "💬 " + (ctx.cfg.get("owner.name") or t(ctx, "owner"))
    return "👤 " + ctx.cfg.who(ctx.chat_id)


def tool_line(name: str, a: dict, ctx=None) -> str:
    """Строка инструмента для «мозга». ctx — для языка «мозга» (без него — по-русски)."""
    base = lambda p: str(p or "").split("/")[-1]
    _ = (lambda k, **kw: t(ctx, k, **kw)) if ctx is not None else (lambda k, **kw: T_RU(k, **kw))
    if name == "sticker_send":
        return _("t_sticker", x=a.get('about') or a.get('emoji') or a.get('id') or '?')
    if name == "react_message":
        return _("t_react", x=a.get('emoji'))
    if name == "voice_send":
        return _("t_voice", mood=' (' + a['mood'] + ')' if a.get('mood') else '', x=str(a.get('text', ''))[:120])
    if name == "forward_from":
        return _("t_forward", who=a.get('who', '?'), x=str(a.get('quote', ''))[:60]) + (f" + «{a['comment']}»" if a.get("comment") else "")
    if name == "media_send":
        return _("t_media", x=a.get('query') or a.get('kind') or a.get('id') or '?')
    if name == "media_save":
        return _("t_save", x=a.get('description', ''))
    if name == "avatar_set":
        return _("t_avatar", x=a.get('query') or a.get('id') or '')
    if name == "busy_set":
        return _("t_busy", m=a['minutes'], x=a.get('why', '')) if a.get("minutes") else _("t_free")
    if name == "sleep_start":
        return _("t_sleep", x=a.get('wake_at') or '?')
    if name == "sleep_end":
        return _("t_wake")
    if name == "yandere_set":
        return _("t_yandere", x=_("on") if a.get('on') else _("off"))
    if name == "memory_search":
        return _("t_memory", x=a.get('query', ''))
    if name.startswith(("note_", "vault_")):
        return f"{name}: {base(a.get('path'))}"
    return f"{name} {json.dumps(a, ensure_ascii=False)[:100]}"


def T_RU(key: str, **kw) -> str:
    from core.debug.i18n import T
    return T[key][0].format(**kw) if kw else T[key][0]


def seen_lines(batch, ctx=None) -> list[str]:
    """Что увидело зрение в картинках хода (описание, свои ли сообщения на скрине)."""
    out = []
    for m in batch:
        for md in m.media:
            d = md.meta.get("description")
            if md.kind not in ("photo", "video", "animation", "video_note", "document") or not d:
                continue
            shown = md.meta.get("description_en") if ctx is not None and lang_of(ctx) == "en" else None
            line = f"👁 {md.kind}: {(shown or d)[:160]}"
            if d.lower().startswith("скриншот переписки"):
                own = t(ctx, "own_on_screen") if ctx is not None else T_RU("own_on_screen")
                nf = t(ctx, "not_found") if ctx is not None else T_RU("not_found")
                line += f"\n   {own}: {'✅ «' + md.meta['mine'] + '»' if md.meta.get('mine') else nf}"
            out.append(line)
    return out


def checks_block(ctx, r: dict) -> str:
    """🔍 Проверки: гейты (кто пропустил, кто остановил), зрение, подсказки и флаги хода."""
    lines = []
    gates = r.get("checks") or []
    passed = [n for n, why in gates if not why]
    if passed:
        lines.append(t(ctx, "gates") + " · ".join(passed))
    lines += [f"✗ {n}: {tr(ctx, why)}" for n, why in gates if why]
    lines += seen_lines(ctx.batch, ctx)
    notes = r.get("notes")
    if notes is not None:
        extra = ([t(ctx, "rules", n=notes['rules'])] if notes.get("rules") else []) + ([t(ctx, "lore")] if notes.get("lore") else [])
        lines.append(t(ctx, "hints") + (" · ".join(notes["hooks"] + extra) or t(ctx, "none")))
    if r.get("flags"):
        lines.append(t(ctx, "flags") + ", ".join(r["flags"]))
    if r.get("lang"):
        lines.append(t(ctx, "lang", lang=r["lang"]))
    return t(ctx, "checks") + "\n" + "\n".join(lines) if lines else ""


# --- таймлайн статусов ---------------------------------------------------------------------



def timeline_lines(rows, t0: float, chat: int, ctx=None) -> list[str]:
    """rows — (ts, data) событий status. Только этот чат и общее (в сети / вышла); время — от t0, по началу действия."""
    out = []
    for ts, d in sorted(rows, key=lambda r: r[1].get("at") or r[0]):
        if d.get("chat") not in (None, chat) or d.get("k") not in STATUS:
            continue
        at = d.get("at") or ts
        tpl = status(ctx, d["k"]) if ctx is not None else STATUS[d["k"]][0]
        sec = t(ctx, "sec") if ctx is not None else "с"
        out.append(f"+{max(0, at - t0):.0f}{sec} " + tpl.format(sec=d.get("sec", "?"), n=d.get("n", "?")))
    return out


def timeline(ctx, t0: float) -> str:
    rows = ctx.db.conn.execute("SELECT ts, data FROM events WHERE kind='status' AND ts>=? ORDER BY id", (t0 - 1,)).fetchall()
    lines = timeline_lines([(r[0], json.loads(r[1])) for r in rows], t0, ctx.chat_id, ctx)
    return t(ctx, "timeline") + "\n" + "\n".join(lines[:40]) if lines else ""


@hook("turn_done", order=900)
def turn_report(ctx, r: dict):
    if not _enabled(ctx):
        return
    lv = level(ctx)
    steps = r.get("steps") or []
    if lv == "brief" and not r.get("sent") and not steps and not r.get("error"):
        return                                   # молча отсеялось гейтом — в кратком режиме не шлём
    out = [f"━━ {label_of(ctx)} · {hm(his_tz(ctx))} ━━"]
    if ctx.service and lang_of(ctx) == "ru":       # повод — русский промпт движка; в английском «мозге» хватает метки хода
        out.append(t(ctx, "reason") + " ".join(ctx.service.split())[:400])
    for g in (r.get("gate"), r.get("gate_note")):
        if g:
            out.append(tr(ctx, g))
    if r.get("dice"):
        out.append(t(ctx, "dice") + "\n" + "\n".join("• " + tr(ctx, d) for d in r["dice"]))
    if r.get("incoming"):
        out.append(t(ctx, "incoming") + r["incoming"][:400])
    if lv != "brief" and (cb := checks_block(ctx, r)):
        out.append(cb)
    thoughts = [s["reasoning"].strip() for s in steps if s.get("kind") == "model" and s.get("reasoning")]
    at = None
    if thoughts:
        at = len(out)                            # в бота — первые 1500 символов мыслей; в базу — целиком (ниже)
        out.append(t(ctx, "thought") + "\n" + "\n\n".join(thoughts)[:1500])
    acts = []
    for s in steps:
        if s.get("kind") == "tool":
            line = tool_line(s["name"], s.get("args") or {}, ctx)
            res = str(s.get("result") or "").replace("\n", " ")[:140]
            acts.append(f"• {line}" + (f"  → {res}" if res else ""))
    if acts:
        out.append(t(ctx, "did") + "\n" + "\n".join(acts))
    sent = r.get("sent") or []
    if r.get("error"):
        out.append(t(ctx, "error") + r['error'][:300])
    elif sent:
        out.append(t(ctx, "result") + "\n" + "\n".join(sent))
    else:
        out.append(t(ctx, "silent") + (tr(ctx, r["silent_why"]) if r.get("silent_why")
                                         else t(ctx, "kept_quiet") if not r.get("gate") else t(ctx, "no_reply")))
    if lv != "brief" and r.get("t0") and (tl := timeline(ctx, r["t0"])):
        out.append(tl)
    u = r.get("usage") or {}
    if u.get("prompt"):
        cost = f" · ${u['cost']:.4f}" if u.get("cost") else ""
        out.append(f"📊 {u['prompt']:,} {t(ctx, 'tokens')} ({t(ctx, 'cache')} {u.get('cached', 0):,}) → {u.get('completion', 0):,}{cost}".replace(",", " "))
    if r.get("compacted"):
        out.append(t(ctx, "compacted", n=r["compacted"]["dropped"]))
    full = None
    if at is not None:
        whole = out[:at] + [t(ctx, "thought") + "\n" + "\n\n".join(thoughts)] + out[at + 1:]
        full = "\n\n".join(whole)
    post(ctx, "\n\n".join(out), full=full)


DONE = ("write", "photo")          # исходы «сделала»: написала, сняла и отправила фото
ROUTINE = re.compile(r"кубик не выпал|тихие часы|спит|недавно уже было")


@every("1m")
async def hourly_digest(ctx):
    """Раз в час: что фоновые задачи хотели сделать и почему нет."""
    hour_start = int(time.time() // 3600 * 3600)
    if ctx.db.get("thoughts:digest_hour") == hour_start:
        return
    ctx.db.set("thoughts:digest_hour", hour_start)
    days = float(ctx.cfg.get("debug.thoughtsDbDays", 7))
    ctx.db.conn.execute("DELETE FROM events WHERE kind='brain' AND ts<?", (time.time() - days * 86400,))
    t_days = float(ctx.cfg.get("debug.thinkInputDays", 7))          # the input of a thought is kept as long as `brain` (own term)
    ctx.db.conn.execute("DELETE FROM events WHERE kind='think_input' AND ts<?", (time.time() - t_days * 86400,))
    th_days = ctx.cfg.get("debug.thoughtDays")    # the thought of a turn: no key or not a positive number = kept forever
    if isinstance(th_days, (int, float)) and not isinstance(th_days, bool) and th_days > 0:
        ctx.db.conn.execute("DELETE FROM events WHERE kind='thought' AND ts<?", (time.time() - th_days * 86400,))
    rows = [json.loads(e["data"]) for e in ctx.db.events("decision", since=hour_start - 3600, limit=2000)
            if e["ts"] < hour_start]
    if not rows:
        return
    if not any(x["o"] != "skip" or not ROUTINE.match(x["r"]) for x in rows):
        return                                   # за час только «кубик не выпал» / тихие часы — не шумим
    groups: dict[str, dict] = {}
    for x in rows:
        g = groups.setdefault(x["s"], {"write": 0, "skip": {}})
        if x["o"] in DONE:
            g["write"] += 1
        else:
            r = re.sub(r"\s*\((шанс|окно)[^)]*\)?.*$", "", x["r"])   # «кубик не выпал (шанс 7%…)» ×N — одной строкой
            g["skip"][r] = g["skip"].get(r, 0) + 1
    lines = []
    for s, g in groups.items():
        skips = sorted(g["skip"].items(), key=lambda kv: -kv[1])
        sk = "; ".join(f"{r}{' ×' + str(n) if n > 1 else ''}" for r, n in skips[:5])
        lines.append(f"{tr(ctx, LABEL.get(s, s))}: {t(ctx, 'did_n', n=g['write']) if g['write'] else t(ctx, 'didnt')}"
                     + (f"\n   {t(ctx, 'on_way' if g['write'] else 'why_not')}: {tr(ctx, sk)}" if sk else ""))
    tz = his_tz(ctx)
    post(ctx, t(ctx, "digest", a=hm(tz, hour_start - 3600), b=hm(tz, hour_start)) + "\n" + "\n".join(lines))
