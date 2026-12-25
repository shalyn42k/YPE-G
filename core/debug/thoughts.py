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
        and not ctx.db.get("thoughts_off", False) and not ctx.engine.persona.find("memory/.thoughts-off")


_SECRETS = [
    (re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+@"), "***@"),
    (re.compile(r"\b(?:bot)?\d{6,}:[A-Za-z0-9_\-]{30,}"), "***"),      # Telegram bot token, also inside a request address
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "***"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "***"),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9\-]{8,}"), "***"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=\-]{8,}"), r"\1***"),
    (re.compile(r"(?i)(\b(?:\w+[_-])?(?:api_?key|token|key|password|secret)\b[\"']?\s*[:=]\s*)([\"'])[^\"'\n]*\2"), r"\1\2***\2"),
    (re.compile(r"(?i)(\b(?:\w+[_-])?(?:api_?key|token|key|password|secret)\b[\"']?\s*[:=]\s*)(?![\"'*])[^\s\"',;&}]+"), r"\1***"),
]


def mask(text: str) -> str:
    """Hide the value of the obvious kinds of secret (keys with a known prefix, Bearer, `token=…`, `"password": "…"`,
    `://user:pass@`, a Telegram bot token `<digits>:<30+ chars>`) before a post leaves: a tool's argument or result
    can carry one. No rule for "any long string"."""
    for rx, rep in _SECRETS:
        text = rx.sub(rep, text)
    return text


def _safe_err(e: BaseException) -> str:
    """An error for the log without the foreign text: the request address holds the bot token, and aiohttp puts it into
    the message. Only the class name and, from our own RuntimeError, `telegram N`; all of it goes through `mask`."""
    m = re.fullmatch(r"telegram (\d{3})", str(e)) if isinstance(e, RuntimeError) else None
    return mask(type(e).__name__ + (f" {m.group(0)}" if m else ""))


def post(ctx, text: str, full: str | None = None, db: bool = True, part: str = "") -> None:
    """Поставить сообщение в очередь (отправка с паузой 0.7 с, без звука). У сообщений других модулей («🌦 Настроение: …»)
    переводится заголовок, если «мозг» на английском (core/debug/i18n); свои строки «мозга» уже на его языке.
    `part` — номер части длинного поста («2/3») для журнала сбоев отправки.
    `db=False` — не писать копию в базу (следующие части длинного поста: целиком она уже записана с первой)."""
    global _queue, _task
    if not _enabled(ctx):
        return
    text = mask(tr_head(ctx, text))
    if db and _to_db(ctx):                       # копия в базу — чтобы разбирать ходы потом (python -m tools.brain)
        ctx.db.event("brain", chat=getattr(ctx, "chat_id", None), text=mask(tr_head(ctx, full)) if full else text)
    if not _bot():
        return
    if _queue is None:
        _queue = asyncio.Queue()
    if _task is None or _task.done():
        chat = ctx.cfg.get("debug.thoughtsChat") or ctx.cfg.owner_id
        _task = asyncio.get_running_loop().create_task(_sender(int(chat)))
    _queue.put_nowait(Part(text[:POST_CAP], part))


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


class Part(str):
    """A text message in the queue with the number of its part ("2/3") for the log."""
    part: str = ""

    def __new__(cls, text: str, part: str = ""):
        o = super().__new__(cls, text)
        o.part = part
        return o


async def _deliver(s, url: str, body: dict, label: str) -> bool:
    """Send one message; on any failure (also a refusal of Telegram) log it and try once more — after `retry_after`
    when the error or the answer names one, but not longer than 30 s. The second failure is logged too; the caller goes on."""
    for attempt in (1, 2):
        try:
            resp = await s.post(url, json=body)
            status = getattr(resp, "status", 200)
            if isinstance(status, int) and status >= 400:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {}
                err = RuntimeError(f"telegram {status}")
                err.retry_after = ((data or {}).get("parameters") or {}).get("retry_after")
                raise err
            return True
        except Exception as e:
            log.warning("мозг: часть %s не ушла (попытка %d из 2): %s", label or "1/1", attempt, _safe_err(e))
            if attempt == 1:
                try:
                    wait = min(30.0, float(getattr(e, "retry_after", 0) or 0))
                except (TypeError, ValueError):
                    wait = 0.0
                await asyncio.sleep(wait)
    log.warning("мозг: часть %s потеряна после повтора", label or "1/1")
    return False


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
                await _deliver(s, url, {"chat_id": chat, "text": str(text), "disable_notification": True,
                                        "link_preview_options": {"is_disabled": True}}, getattr(text, "part", ""))
            except Exception as e:
                log.debug("мозг: %s", _safe_err(e))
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
        return _("t_voice", mood=' (' + a['mood'] + ')' if a.get('mood') else '', x=str(a.get('text', '')))
    if name == "forward_from":
        return _("t_forward", who=a.get('who', '?'), x=str(a.get('quote', ''))) + (f" + «{a['comment']}»" if a.get("comment") else "")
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
    return f"{name} {json.dumps(a, ensure_ascii=False)}"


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
            line = f"👁 {md.kind}: {(shown or d)}"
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


# --- the thought of a v2 turn and the cost of both steps ----------------------------------------
SHORT = ("answer", "task", "serious", "use", "scene")
POST_CAP = 3990                      # one Telegram message (the same cut `post` applies)
MAX_PARTS = 5                        # a longer post ends with a note, the whole text stays in the `brain` event


def _norm_usage(u) -> dict:
    """Raw provider usage (OpenAI-style or Anthropic-style) or an already folded one -> prompt/completion/cached/cost.
    The same formula as `_sum_usage` in app/engine.py, kept here so core/debug does not import the engine.
    `cost` is None when the provider gave none (a price is never invented)."""
    u = u if isinstance(u, dict) else {}
    det = u.get("prompt_tokens_details")

    def num(*keys):
        for k in keys:
            try:
                if v := int(u.get(k) or 0):
                    return v
            except (TypeError, ValueError):
                pass
        return 0
    cached = 0
    if isinstance(det, dict):
        try:
            cached = int(det.get("cached_tokens") or 0)
        except (TypeError, ValueError):
            cached = 0
    try:
        cost = float(u.get("cost") or 0) or None
    except (TypeError, ValueError):
        cost = None
    return {"prompt": num("prompt_tokens", "input_tokens", "prompt"),
            "completion": num("completion_tokens", "output_tokens", "completion"),
            "cached": cached or num("cache_read_input_tokens", "cached"), "cost": cost}


def _tok_part(ctx, u: dict) -> str:
    cost = f" · ${u['cost']:.4f}" if u["cost"] else ""
    return f"{u['prompt']:,} ({t(ctx, 'cache')} {u['cached']:,}) → {u['completion']:,}{cost}".replace(",", " ")


def usage_line(ctx, r: dict) -> str:
    """The `📊` line. A v1 turn (no `usage_think`): one step, as it always was. A v2 turn: the thought, then the say step,
    then the sum of the two (only when both have a price). The sum is not "total": a redo or a dropped attempt is not in it."""
    say = _norm_usage(r.get("usage"))
    if "usage_think" not in r:
        if not say["prompt"]:
            return ""
        cost = f" · ${say['cost']:.4f}" if say["cost"] else ""
        return f"📊 {say['prompt']:,} {t(ctx, 'tokens')} ({t(ctx, 'cache')} {say['cached']:,}) → {say['completion']:,}{cost}".replace(",", " ")
    think = _norm_usage(r.get("usage_think"))
    parts = [f"{t(ctx, 'u_think')}: " + (_tok_part(ctx, think) if think["prompt"] or think["completion"] else "—"),
             f"{t(ctx, 'u_say')}: " + (_tok_part(ctx, say) if say["prompt"] else t(ctx, "u_none"))]
    if think["cost"] and say["cost"]:
        parts.append(f"{t(ctx, 'u_sum')}: ${round(think['cost'] + say['cost'], 6):.4f}")
    return "📊 " + " | ".join(parts)


def _field(v) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v if x not in (None, ""))
    return "" if v is None else str(v)


def _worth_skip_floor(ctx, r: dict):
    """The threshold from this turn's `worth_skip` event (turn2 writes it when the worth filter silences the thought).
    The event belongs to this turn when no `thought` event of this chat is newer than it (`thought` is written first).
    None when there is no such event or the base answers badly: no mark, the post goes on."""
    if not r.get("t0"):
        return None
    try:
        rows = ctx.db.conn.execute("SELECT kind, data FROM events WHERE kind IN ('thought','worth_skip') AND ts>=? "
                                   "ORDER BY id DESC LIMIT 50", (r["t0"] - 600,)).fetchall()
        for kind, data in rows:
            d = json.loads(data)
            if d.get("chat") == ctx.chat_id:
                return d.get("floor") if kind == "worth_skip" else None
    except Exception:
        return None
    return None


def thought_lines(ctx, r: dict) -> list[str]:
    """Lines of the thought block: only non-empty fields, each whole (a long post is sent in parts, nothing is cut)."""
    th = r["thought"]

    def put(label, v, short=False):
        v = " ".join(_field(v).split())
        if not v:
            return
        lines.append(f"{label}: {v}")
    lines: list[str] = []
    put(t(ctx, "th_other"), th.get("other"))
    put(t(ctx, "th_feel"), th.get("feel"))
    put(t(ctx, "th_want"), th.get("want"))
    form = " · ".join(x for x in (_field(th.get("form")), _field(th.get("length"))) if x)
    put(t(ctx, "th_form"), form)
    w = th.get("worth")
    if w is not None:
        mark = t(ctx, "th_worth", n=w)
        floor = _worth_skip_floor(ctx, r)
        if floor is not None:
            mark += " · " + t(ctx, "th_floor", n=floor)          # the worth filter turned this thought into silence
        lines.append(mark)
    put(t(ctx, "th_reply_to"), th.get("reply_to"))
    put(t(ctx, "th_answer"), th.get("answer"), True)
    put(t(ctx, "th_need"), th.get("need"))
    for key in ("task", "serious"):
        if th.get(key):
            put(t(ctx, "th_" + key), t(ctx, "yes") if th[key] is True else th[key], True)
    put(t(ctx, "th_use"), th.get("use"), True)
    put(t(ctx, "th_scene"), th.get("scene"), True)
    put(t(ctx, "th_facts"), th.get("facts"))
    return lines


def thought_block(ctx, r: dict) -> str:
    """The `🧠` block, or "" when there is nothing to show. `thought` present without `usage_think` means the think step
    failed (the thought is then an empty one), so one line says so instead of empty fields."""
    th = r.get("thought")
    if not isinstance(th, dict):
        return ""
    if "usage_think" not in r:
        return t(ctx, "th_failed")
    lines = thought_lines(ctx, r)
    if not any(not x.startswith(t(ctx, "th_form") + ":") for x in lines) and _field(th.get("form")) in ("", "text") \
            and not _field(th.get("length")):
        return ""                                # nothing but the default form: an empty thought is not shown
    body = "\n".join(lines)
    return t(ctx, "th_head") + "\n" + body


def _u16(s: str) -> int:
    """Length as Telegram counts a message: UTF-16 units (a character outside the BMP, e.g. most emoji, is two)."""
    return len(s.encode("utf-16-le")) // 2


def _head(s: str, lim: int) -> int:
    """How many characters of `s` fit in `lim` UTF-16 units."""
    units = 0
    for i, ch in enumerate(s):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > lim:
            return i
    return len(s)


def _chunks(line: str, lim: int) -> list[str]:
    """A line longer than a message is the only thing cut inside: at a space when there is one, else at the limit."""
    out = []
    while _u16(line) > lim:
        n = _head(line, lim)
        k = line.rfind(" ", 0, n)
        k = k if k > n // 2 else n
        out.append(line[:k].rstrip())
        line = line[k:].lstrip()
    return out + [line]


def _pack(ctx, sections: list[str], tail: list[str], lim: int) -> list[str]:
    body: list[str] = []
    cur = ""
    for sec in sections:
        for k, line in enumerate(sec.split("\n")):
            for j, piece in enumerate(_chunks(line, lim)):
                sep = "" if not cur else ("\n\n" if k == j == 0 else "\n")
                if cur and _u16(cur) + len(sep) + _u16(piece) > lim:
                    body.append(cur)
                    cur, sep = "", ""
                cur += sep + piece
    if cur:
        body.append(cur)
    tail_text = "\n\n".join(tail)
    joins = bool(body) and _u16(body[-1]) + 2 + _u16(tail_text) <= lim
    if len(body) + (0 if joins or not tail_text else 1) > MAX_PARTS:
        dropped = sum(len(x) for x in body[MAX_PARTS:])
        last = body[MAX_PARTS - 1]
        room = lim - _u16(tail_text) - 120               # 120: the note and the separators
        if _u16(last) > room:
            h = _head(last, room)
            dropped += len(last) - h
            last = last[:h].rsplit("\n", 1)[0]
        body = body[:MAX_PARTS - 1] + ["\n\n".join(x for x in (last, t(ctx, "more", n=dropped), tail_text) if x)]
    elif tail_text:
        if joins:
            body[-1] += "\n\n" + tail_text
        else:
            body.append(tail_text)
    return body


def split_post(ctx, sections: list[str], tail: list[str]) -> list[str]:
    """The post as messages of at most POST_CAP UTF-16 units: sections in order, cut only between lines (a thought field is
    one line), `tail` (usage, compaction) always in the last one. Parts after the first start with "(continued i/n)".
    More than MAX_PARTS: the last message gets a note with the number of characters left out."""
    body = _pack(ctx, sections, tail, POST_CAP)
    if len(body) > 1:
        body = _pack(ctx, sections, tail, POST_CAP - 40)        # room for the continuation mark
    n = len(body)
    return [body[0]] + [t(ctx, "cont", i=i, n=n) + "\n" + x for i, x in enumerate(body[1:], 2)] if n > 1 else body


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
        out.append(t(ctx, "reason") + " ".join(ctx.service.split()))
    for g in (r.get("gate"), r.get("gate_note")):
        if g:
            out.append(tr(ctx, g))
    if r.get("dice"):
        out.append(t(ctx, "dice") + "\n" + "\n".join("• " + tr(ctx, d) for d in r["dice"]))
    if r.get("incoming"):
        out.append(t(ctx, "incoming") + r["incoming"])
    if lv != "brief" and (cb := checks_block(ctx, r)):
        out.append(cb)
    thoughts = [s["reasoning"].strip() for s in steps if s.get("kind") == "model" and s.get("reasoning")]
    if tb := thought_block(ctx, r):
        out.append(tb)
    if thoughts:
        out.append(t(ctx, "thought") + "\n" + "\n\n".join(thoughts))     # whole: a long post goes in parts
    acts = []
    for s in steps:
        if s.get("kind") == "tool":
            line = tool_line(s["name"], s.get("args") or {}, ctx)
            res = str(s.get("result") or "").replace("\n", " ")
            acts.append(f"• {line}" + (f"  → {res}" if res else ""))
    if acts:
        out.append(t(ctx, "did") + "\n" + "\n".join(acts))
    sent = r.get("sent") or []
    if r.get("error"):
        out.append(t(ctx, "error") + r['error'])
    elif sent:
        out.append(t(ctx, "result") + "\n" + "\n".join(sent))
    else:
        out.append(t(ctx, "silent") + (tr(ctx, r["silent_why"]) if r.get("silent_why")
                                         else t(ctx, "kept_quiet") if not r.get("gate") else t(ctx, "no_reply")))
    if lv != "brief" and r.get("t0") and (tl := timeline(ctx, r["t0"])):
        out.append(tl)
    tail = [x for x in (usage_line(ctx, r), t(ctx, "compacted", n=r["compacted"]["dropped"]) if r.get("compacted") else "") if x]
    out, tail = [mask(x) for x in out], [mask(x) for x in tail]      # before the split: a secret is not cut in two parts
    full = "\n\n".join(out + tail)             # the database gets it whole, in one event
    parts = split_post(ctx, out, tail)
    for i, part in enumerate(parts):             # each part is its own `post`; a failing one does not stop the others or the turn
        try:
            post(ctx, part, full=full if i == 0 and len(parts) > 1 else None, db=i == 0,
                 part=f"{i + 1}/{len(parts)}")
        except Exception as e:
            log.warning("мозг: часть %d/%d не ушла: %s", i + 1, len(parts), _safe_err(e))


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
    ctx.db.conn.execute("DELETE FROM events WHERE kind IN ('think_input', 'length_cut') AND ts<?", (time.time() - t_days * 86400,))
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
