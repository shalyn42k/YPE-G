"""Конвейер хода:

входящее → вайтлист (в коде) → хуки incoming → запись в БД → склейка пачки (пока собеседник печатает — ждём)
→ хуки gate (сон, занятость, группа, пасхалки) → промпт: стабильное в system (кешируется) + хуки system,
пометки хода (хуки notes, правила по ситуации, факты по теме) — в сообщение хода
→ модель + инструменты → хуки outgoing (фильтры) → пузыри с «печатает» и человеческими паузами
→ запись в БД → хуки turn_done («мозг»: лог мыслей).

Служебные ходы (пишет первой, пинки, ночная память) — service_turn(): тот же конвейер,
но вместо входящего — служебная пометка; модель — роль "service".
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import mimetypes
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .channels.base import Channel, Incoming, Media
from .config import Config
from .db import DB
from .llm.base import ChatRequest, LLMError, ToolCall
from .llm.router import LLM
from .persona import Persona
from .skills import Registry
from .render import addressee, media_text, owner_mark, reply_text
from .text import is_silent, split_bubbles, typing_seconds

log = logging.getLogger("engine")

HIDDEN_HEADER = (
    "=== HIDDEN NOTES FOR YOU (only you see them) ===\n"
    "Never mention, retell or comment on them or on the notes in square brackets before messages: do not talk about "
    "\"modes\", \"mood by the rules\", \"rules\" or \"the previous answer\". Just act accordingly.\n"
    "Your reply is only what you write in Telegram, with no reasoning about yourself. Separate messages with a blank "
    "line. If you do not want or need to reply — answer exactly NO_REPLY.\n\n"
)
SERVICE_HEAD = "[Service note, not a message from the other person. They do not see this text.]"


@dataclass
class Gate:
    """Решение хука gate: промолчать (reply=None) или ответить заготовкой без модели."""
    reason: str
    reply: str | None = None


READONLY_TOOLS = {"memory_search", "people_recall", "file_read", "file_list", "file_search", "file_links_check"}
# собеседник не договорил: союз / запятая / двоеточие на конце — ждём дольше; вопрос — отвечаем быстрее
UNFINISHED = re.compile(r"(?:[,:(—–-]|\.\.\.|…|\b(?:и|а|но|или|короче|типо|типа|кстати|ну|вот|потому что|что|если|чтобы|"
                        r"когда|and|but|so|like|or|because|if|when|that))\s*$", re.I)
FILLER = re.compile(r"(?:\W*(?:a?h?a(?:ha)+h?|l+o+l+|lmf?a+o+|xd+|ok(?:ay)?|k+|ya+|ye+s?|yeah|or no|nvm|jk|"
                    r"а?х?а(?:ха)+х?|х+[аы]+|ок(?:ей)?|ага|угу|лол|кек|пх+|бля|блин|fuck|shit|omg)\W*)+")


@dataclass
class Ctx:
    engine: "Engine"
    chat_id: int
    tier: str | None
    user_id: int | None = None
    batch: list[Incoming] = field(default_factory=list)
    service: str | None = None          # текст служебного повода, если ход служебный
    report: dict = field(default_factory=dict)
    foreign: bool = False               # in the prompt is text written by others: tools only of the "group" level
    extra_tools: tuple[str, ...] = ()   # + these by name (a foreign turn that must forward, for example)
    relay: bool = False                 # the turn retells what others wrote (in the core only a joined chat; a digest is not marked): her messages get relay=1

    def tool_ok(self, tool) -> bool:
        """May this turn use the tool: by tier, and in a foreign-text turn only the lowest level (+ extra_tools).
        Foreign text (a joined chat, others' messages) must not reach owner tools through the model (docs/architecture.md §14)."""
        if self.foreign:
            return tool.allowed("group") or tool.name in self.extra_tools
        return tool.allowed(self.tier)

    @property
    def db(self) -> DB:
        return self.engine.db

    @property
    def cfg(self) -> Config:
        return self.engine.cfg

    @property
    def channel(self) -> Channel:
        return self.engine.channel

    @property
    def is_foreign_chat(self) -> bool:
        """Not the owner's private chat: every other person and every group, the owner's presence in it changes nothing.
        By chat_id, never by tier: Ctx.send and background tasks carry the owner's tier into other chats."""
        return self.chat_id != self.cfg.owner_id

    @property
    def persona(self) -> Persona:
        """The persona as this chat sees it (a foreign chat — the guest view)."""
        return self.engine.persona_for(self.chat_id)

    @property
    def their_tz(self) -> str:
        """Whose clock the turn's time is told by: the owner's in his private chat; elsewhere the person's
        (people.<id>.tz), without a usable one — the persona's. The owner's hours never go to a foreign chat."""
        if not self.is_foreign_chat:
            return self.cfg.get("owner.tz")
        if tz := self.cfg.person(self.chat_id).get("tz"):
            try:
                ZoneInfo(tz)
                return tz
            except (ValueError, ZoneInfoNotFoundError):
                log.warning("people.%s.tz: unknown time zone %r", self.chat_id, tz)
        return self.cfg.get("persona.tz")

    def persona_for(self, chat_id: int) -> Persona:
        """For a background task that has the owner's ctx and writes into another chat."""
        return self.engine.persona_for(chat_id)

    @property
    def is_owner(self) -> bool:
        return self.tier == "owner"

    @property
    def is_group(self) -> bool:
        return self.chat_id < 0

    @property
    def last(self) -> Incoming | None:
        return self.batch[-1] if self.batch else None

    @property
    def text(self) -> str:
        """Текст собеседника в этом ходе (вся пачка)."""
        return "\n".join(m.text for m in self.batch)

    async def act(self, kind: str, seconds: float, chat_id: int | None = None) -> bool:
        """Статус в чате на seconds секунд: «typing», «record_voice», «upload_photo», «choose_sticker»…"""
        return await self.engine.act(chat_id or self.chat_id, kind, seconds)

    def dice(self, line: str) -> None:
        """Строка про бросок кубика — попадёт в «мозг»."""
        self.report.setdefault("dice", []).append(line)

    async def say(self, prompt: str, chat_id: int | None = None, role: str = "chat", label: str = "",
                  uncapped: bool = False, foreign: bool = False, extra_tools: tuple[str, ...] = (),
                  relay: bool = False) -> list[str]:
        """Служебный ход: персонаж сам решает, что написать (или NO_REPLY). uncapped — не резать лимитом
        behavior.maxUnanswered (одно обещанное сообщение, о котором владелец просил сам; остальные фильтры — как всегда).
        foreign — в prompt или пометках хода чужой текст: инструменты только уровня group (+ extra_tools).
        relay — ход пересказывает то, что написал не владелец и не она (в ядре — только вход в чат; сводка не помечается): её сообщения помечаются
        relay=1 и не считаются ни её началом разговора, ни «последним сообщением» (docs/architecture.md §7). Её
        собственная инициатива (написать первой, пинок) — без relay."""
        kw = {"uncapped": True} if uncapped else {}                # обычный ход — прежний вызов (и прежние подмены в тестах)
        if foreign:
            kw |= {"foreign": True, "extra_tools": tuple(extra_tools)}
        if relay:
            kw["relay"] = True
        return await self.engine.service_turn(chat_id or self.engine.cfg.owner_id, prompt, role=role, label=label, **kw)

    async def send(self, text: str, chat_id: int | None = None, uncapped: bool = False) -> list[str]:
        """Отправить готовый текст без модели (заготовки). uncapped — обещанное сообщение: не режется лимитом «без ответа»."""
        c = Ctx(self.engine, chat_id or self.chat_id, self.tier)
        if uncapped:
            c.report["uncapped"] = True
        return await self.engine.deliver(c, text)


async def _call(f, *args):
    r = f(*args)
    return await r if inspect.isawaitable(r) else r


SAFETY_FAIL = object()      # метка: упал хук безопасности (safety=True) — вызывающий останавливает ход / ответ


async def _hook(ctx, h, *args, fail=None):
    """Единственный вызов хука: ошибка не роняет ход, пишется событие hook_error. Упавший хук безопасности
    (только gate и outgoing) → SAFETY_FAIL; любой другой → fail (по умолчанию None: «ничего не вернул»)."""
    try:
        return await _call(h.func, ctx, *args)
    except Exception as e:
        log.exception("хук %s %s", h.point, h.name)
        try:                                             # запись события не должна сама уронить ход
            ctx.engine.db.event("hook_error", chat=ctx.chat_id, point=h.point, module=h.module, func=h.func.__name__,
                                error=type(e).__name__, safety=h.safety)
        except Exception:
            log.exception("hook_error не записан")
        return SAFETY_FAIL if h.safety and h.point in ("gate", "outgoing") else fail


def journal(engine, kind: str, **data) -> None:
    """A journal event on the hot path of a turn: a failed write never drops the turn (the lesson of `_hook`)."""
    try:
        engine.db.event(kind, **data)
    except Exception:
        log.exception("событие %s не записано", kind)


def llm_error(engine, ctx, e: Exception) -> None:
    """The model failed the turn: `llm_error` with `timeout` (the provider gave up waiting)."""
    journal(engine, "llm_error", chat=ctx.chat_id, error=str(e), timeout=bool(getattr(e, "timeout", False)))


def llm_chain(engine, ctx, role: str, steps=(), exc: Exception | None = None, result=None) -> None:
    """Links of the model chain that failed during a call: one `llm_fallback` per link (model, error class, timeout; no
    provider text). `steps` — the model steps of a run (each carries its own list), `exc` — a chain that failed whole,
    `result` — one chat call. Calls outside a turn (night jobs, plugins) do not come here and write nothing."""
    links = [(role, f) for st in steps if st.get("kind") == "model" for f in st.get("failed") or []]
    links += [(role, f) for f in (getattr(exc, "failed", None) or []) + (getattr(result, "failed", None) or [])]
    for r, f in links:
        journal(engine, "llm_fallback", chat=ctx.chat_id, role=r, model=f.get("model"), error=f.get("error"),
                timeout=bool(f.get("timeout")))


class Phone:
    """Один телефон: печатать и отправлять — в одном чате за раз. Владелец (личка с ним) — вне очереди: ждёт только
    того, кто печатает прямо сейчас, а остальные пропускают владельца вперёд."""

    def __init__(self):
        self._cond: asyncio.Condition | None = None
        self.busy: int | None = None              # чей ход сейчас «в телефоне» (id задачи)
        self.owner_waiting = 0

    def _c(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    def hold(self, owner: bool = False):
        phone = self

        class _Hold:
            async def __aenter__(self):
                c = phone._c()
                async with c:
                    if owner:
                        phone.owner_waiting += 1
                    try:
                        await c.wait_for(lambda: phone.busy is None and (owner or phone.owner_waiting == 0))
                    finally:
                        if owner:
                            phone.owner_waiting -= 1
                    phone.busy = id(self)

            async def __aexit__(self, *exc):
                c = phone._c()
                async with c:
                    phone.busy = None
                    c.notify_all()
        return _Hold()


class Engine:
    def __init__(self, cfg: Config, db: DB, llm: LLM, persona: Persona, registry: Registry, channel: Channel):
        self.cfg, self.db, self.llm, self.persona, self.reg, self.channel = cfg, db, llm, persona, registry, channel
        if persona.state is None and cfg.get("paths.state"):     # верхний слой персоны — рабочая папка (сюда пишет бот)
            persona.state = Path(cfg.get("paths.state"))
        self._locks: dict[int, asyncio.Lock] = {}
        self._pending: dict[int, list[Incoming]] = {}
        self._timers: dict[int, asyncio.Task] = {}
        self.debounce = float(cfg.get("chat.debounceSec", 1.5))
        v2 = cfg.get("chat.turn") == "v2"                                  # v2 ждёт собеседника меньше
        self.burst_debounce = cfg.get("chat.burstDebounceSec", [2, 3] if v2 else [3, 4])   # собеседник пишет пачкой (2+ за 15 с) — ждём конца пачки
        self.minor_chars = int(cfg.get("chat.minorFollowupChars", 15))   # дописка короче — готовый ответ не выкидываем
        self._recent_in: dict[int, list[Incoming]] = {}
        self.quiet_after_typing = cfg.get("chat.quietAfterTypingSec", [2, 3] if v2 else [3, 4])
        self.history_limit = int(cfg.get("chat.historyChars", 120_000))
        self.tool_keep = int(cfg.get("chat.toolKeepChars", 1500))        # длинный ответ инструмента в истории — только начало; 0 — целиком
        self.reset_hour = int(cfg.get("chat.dayResetHour", 4))
        self.human_delay = bool(cfg.get("chat.humanDelay", True))
        self.typing_cps = cfg.get("chat.typingCps", [6, 9])            # симв/с с телефона; «печатает…» = символы / скорость
        self.read_cps = float(cfg.get("chat.readCps", 25))             # скорость чтения сообщений собеседника
        self.typing_max = float(cfg.get("chat.typingMaxSec", 30))      # потолок «печатает» на один пузырь
        self.bubble_pause = cfg.get("chat.bubblePauseSec", [0.4, 1.2]) # пауза между сообщениями персоны сверх «печатает»
        self.last_inbound: dict[int, Incoming] = {}
        self.phone = Phone()                                            # chat.onePhone: печатает в одном чате за раз
        self.max_rethinks = int(cfg.get("chat.maxRethinks", 2))       # собеседник дописал, пока персона думала, — передумать всё вместе
        self._carried: dict[int, int] = {}                             # сколько раз подряд неотвеченная пачка ушла в следующий ход
        cfg.names.update(db.get("names", {}) or {})
        if hasattr(channel, "on_joined"):
            channel.on_joined = self.on_joined
        if hasattr(channel, "on_control"):
            channel.on_control = self.on_control
        if hasattr(channel, "on_status"):
            channel.on_status = self.status

    def persona_for(self, chat_id: int) -> Persona:
        if chat_id == self.cfg.owner_id:
            return self.persona
        intro = "\n".join(f"{label}: {v}" for label, key in (("Name", "name"), ("Age", "age"), ("City", "city"),
                          ("Vibe", "vibe")) if (v := self.cfg.get(f"persona.{key}")))
        return self.persona.guest(intro)

    def lock(self, chat_id: int) -> asyncio.Lock:
        return self._locks.setdefault(chat_id, asyncio.Lock())

    def busy(self, chat_id: int) -> bool:
        """Идёт ход, ждёт пачка или чат на паузе (pause:<chat> — например, тренажёр) — фоновым задачам не встревать."""
        return self.lock(chat_id).locked() or bool(self._pending.get(chat_id)) or bool(self.db.get(f"pause:{chat_id}"))

    def tier_of(self, chat_id: int, sender_id: int | None = None) -> str | None:
        return self.cfg.tier(sender_id if sender_id is not None else chat_id, chat_id if chat_id < 0 else None)

    # --- входящие ------------------------------------------------------------
    async def on_message(self, msg: Incoming) -> None:
        tier = self.cfg.tier(msg.sender_id, msg.chat_id if msg.is_group else None)
        if tier is None:
            return   # вайтлист: чужих не видим вообще
        learned = self.cfg.learn_name(msg.sender_id, msg.sender_name) if msg.sender_id else False
        if msg.is_group and msg.chat_name:
            learned = self.cfg.learn_name(msg.chat_id, msg.chat_name) or learned
        if learned:
            self.db.set("names", self.cfg.names)
        ctx = Ctx(self, msg.chat_id, tier, msg.sender_id, [msg])
        # хуки до записи: могут дополнить сообщение (расшифровка голосового, описание стикера)
        for h in self.reg.hooks_for("incoming"):
            if await _hook(ctx, h, msg) == "drop":
                return
        self.db.add_message(msg.chat_id, "in", msg.text, tg_id=msg.msg_id, sender_id=msg.sender_id,
                            media=[m.__dict__ for m in msg.media] or None, reply_to=msg.reply_to, ts=msg.ts)
        if msg.is_channel:
            if self.db.get(f"chat_kind:{msg.chat_id}") != "channel":
                self.db.set(f"chat_kind:{msg.chat_id}", "channel")   # не «своя группа»: ни group_send, ни список мем-чатов
            return   # канал-рассылка: только читает (и навыки, например мемы, уже забрали своё)
        self.last_inbound[msg.chat_id] = msg
        self._recent_in[msg.chat_id] = [m for m in self._recent_in.get(msg.chat_id, []) if time.time() - m.ts < 120][-19:] + [msg]
        self._pending.setdefault(msg.chat_id, []).append(msg)
        t = self._timers.get(msg.chat_id)
        if t and not t.done():
            t.cancel()
        self._timers[msg.chat_id] = asyncio.create_task(self._flush_later(msg.chat_id))

    _recover_task: "asyncio.Task | None" = None

    def _unanswered(self, cid: int, minutes: float) -> list[Incoming]:
        """Пачка входящих личного чата, на которую не было ответа и по которой ход не состоялся; иначе []."""
        now = time.time()
        sleep = self.db.get("sleep", {}) or {}
        if (sleep.get("asleep") and now < (sleep.get("wakeAt") or 0)) or str(cid) in (self.db.get("sleep:missed", {}) or {}):
            return []                                       # сон ведёт sleep:missed / wake_inbox
        me = getattr(getattr(self.channel, "me", None), "id", None)
        bots = {int(x) for x in (self.cfg.get("people.bots") or []) if str(x).lstrip("-").isdigit()}
        if cid == me or cid in bots or self.db.get(f"chat_kind:{cid}") == "channel":
            return []                                       # «Избранное», боты, каналы
        r = self.db.conn.execute(
            "SELECT MAX(CASE WHEN direction='in' THEN ts END) AS li, MAX(CASE WHEN direction='out' THEN ts END) AS lo "
            "FROM messages WHERE chat_id=?", (cid,)).fetchone()
        li, lo = r["li"], r["lo"] or 0
        handled = float(self.db.get(f"turn:last_in:{cid}") or 0)
        if li is None or li < now - minutes * 60 or lo >= li or li <= handled or self.busy(cid):
            return []
        busy = self.db.get("busy", {}) or {}
        if cid == self.cfg.owner_id and (busy.get("pending") or busy.get("until", 0) > now):
            return []                                       # занята: ответ на накопившееся придёт сам («минутка»)
        batch, seen = [], set()
        for m in self.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND direction='in' AND ts>? AND ts>? ORDER BY ts, id",
                                      (cid, lo, handled)).fetchall()[-20:]:
            if m["tg_id"] is not None and m["tg_id"] in seen:
                continue
            seen.add(m["tg_id"])
            media = [Media(**{k: d.get(k) for k in ("kind", "path", "mime", "caption")}, meta=d.get("meta") or {})
                     for d in (json.loads(m["media"]) if m["media"] else [])]
            batch.append(Incoming(chat_id=cid, sender_id=m["sender_id"] or cid, text=m["text"] or "", msg_id=m["tg_id"],
                                  ts=m["ts"], media=media, reply_to=m["reply_to"]))
        if not batch or self.cfg.tier(batch[-1].sender_id) is None:
            return []
        key = f"{batch[-1].msg_id if batch[-1].msg_id is not None else int(batch[-1].ts)}"
        if self.db.get(f"recover:tries:{cid}") == key:
            return []                                       # на это сообщение уже пробовали: ход, роняющий процесс, не повторяем
        return batch

    def recover_unanswered(self, minutes: float | None = None, max_chats: int = 5) -> int:
        """После старта: личный чат, где последнее входящее моложе chat.recoverMin (30; 0 — выключено), исходящего после
        него нет, а ход по нему не состоялся (процесс перезапустили или ход упал), — отвечаем обычным ходом. Чаты строго
        по одному (следующий — после хода предыдущего и паузы), не больше max_chats, владелец первым; на одно сообщение —
        одна попытка. Группы, «Избранное», боты, каналы не трогаем. Возвращает число чатов в очереди; идёт фоновой
        задачей self._recover_task."""
        minutes = float(self.cfg.get("chat.recoverMin", 30) if minutes is None else minutes)
        if minutes <= 0:
            return 0
        rows = self.db.conn.execute("SELECT chat_id, MAX(ts) AS li FROM messages WHERE chat_id>0 AND direction='in' "
                                    "GROUP BY chat_id HAVING li>=?", (time.time() - minutes * 60,)).fetchall()
        todo = [(r["chat_id"], r["li"]) for r in sorted(rows, key=lambda r: (r["chat_id"] != self.cfg.owner_id, r["li"]))
                if self._unanswered(r["chat_id"], minutes)][:max_chats]
        if todo:
            self._recover_task = asyncio.create_task(self._recover_run(todo, minutes))
        return len(todo)

    async def _recover_run(self, todo: list[tuple[int, float]], minutes: float) -> None:
        for cid, li in todo:
            try:
                limit = time.time() + float(self.cfg.get("chat.recoverWaitSec", 120))
                while self.lock(cid).locked() and time.time() < limit:      # a turn is going on there — wait, but not forever
                    await asyncio.sleep(0.3)
                if self.lock(cid).locked():
                    self.db.event("recover_skip", chat=cid, why="lock")
                    continue
                newer = self.db.conn.execute("SELECT 1 FROM messages WHERE chat_id=? AND direction='in' AND ts>? LIMIT 1", (cid, li)).fetchone()
                if newer:                                                   # something newer came (the usual path / catch-up leads)
                    self.db.event("recover_skip", chat=cid, why="newer")
                    continue
                batch = self._unanswered(cid, minutes)      # за время ожидания пришло новое или ответили — пропуск
                if not batch:
                    continue
                self.db.set(f"recover:tries:{cid}", f"{batch[-1].msg_id if batch[-1].msg_id is not None else int(batch[-1].ts)}")
                self.last_inbound[cid] = batch[-1]
                self._pending.setdefault(cid, []).extend(batch)
                t = self._timers.pop(cid, None)
                if t and not t.done():
                    t.cancel()
                self.db.event("recovered", chat=cid, n=len(batch))
                await self._flush_later(cid)
            except Exception:
                log.exception("recover %s", cid)
            await asyncio.sleep(float(self.cfg.get("chat.recoverPauseSec", 3)))

    async def on_joined(self, chat_id: int, title: str, kind: str, history: list[Incoming], old: bool = False,
                        added_by: int | None = None) -> None:
        """Персону добавили в чат / зашла по ссылке: запомнить, что там было, и дать навыкам осмотреться (хук joined).
        old=True — персона там давно, просто ещё не смотрела (первый запуск на аккаунте, где эти чаты уже были).
        added_by — кто добавил (если канал знает): не владелец и не доверенный — чат не осматривается, хуки не зовутся
        (чужая группа не должна становиться источником мемов и текстом в ходе владельца)."""
        if added_by is not None and self.cfg.tier(added_by) not in ("owner", "trusted"):
            self.db.event("joined_ignored", chat=chat_id, by=added_by)
            log.info("добавили в «%s» (%s) — добавил не владелец и не доверенный, не осматриваю", title, chat_id)
            return
        if self.cfg.learn_name(chat_id, title):
            self.db.set("names", self.cfg.names)
        have = {r[0] for r in self.db.conn.execute("SELECT tg_id FROM messages WHERE chat_id=? AND tg_id IS NOT NULL", (chat_id,))}
        for m in history:
            if m.msg_id not in have and (m.text or m.media):
                if m.sender_id and m.sender_name and self.cfg.learn_name(m.sender_id, m.sender_name):
                    self.db.set("names", self.cfg.names)
                self.db.add_message(chat_id, "in", m.text or (f"[{m.media[0].kind}]" if m.media else ""), tg_id=m.msg_id,
                                    sender_id=m.sender_id, ts=m.ts)
        self.db.event("joined", chat=chat_id, title=title, type=kind, n=len(history))
        ctx = Ctx(self, chat_id, self.tier_of(chat_id) or "guest", None, [])
        info = {"chat": chat_id, "title": title, "kind": kind, "history": history, "old": old}
        for h in self.reg.hooks_for("joined"):
            await _hook(ctx, h, info)

    async def on_control(self, user_id: int, update: dict) -> bool:
        """Кнопки меню, команды и файлы владельца от канала — навыкам (хук control). True — кто-то забрал."""
        ctx = Ctx(self, user_id, self.cfg.tier(user_id), user_id, [])
        for h in self.reg.hooks_for("control"):
            if await _hook(ctx, h, update):
                return True
        return False

    async def _flush_later(self, chat_id: int) -> None:
        """Как человек: ждём, пока собеседник допишет (тишина 3–4 с после «печатает», не дольше 2 мин)."""
        try:
            # чат-бот не видит «печатает» — ждём дольше, чтобы склеить несколько сообщений собеседника подряд
            blind = getattr(self.channel, "name", "") == "bot"
            wait = max(self.debounce, float(self.cfg.get("chat.blindDebounceSec", 4))) if blind and self.debounce else self.debounce
            if self.debounce and self.burst(chat_id):
                wait = max(wait, random.uniform(*self.burst_debounce))
            await asyncio.sleep(wait)
            start, need = time.time(), random.uniform(*self.quiet_after_typing)
            tail = ((self._pending.get(chat_id) or [None])[-1])
            tail = (tail.text or "").strip() if tail else ""
            if UNFINISHED.search(tail):
                need *= 1.6                                       # «короче,» «и» — собеседник ещё пишет мысль
            elif tail.endswith("?"):
                need *= 0.6                                       # законченный вопрос — ответить быстрее
            last_typing = 0.0
            while time.time() - start < 120:
                if await self.channel.is_typing(chat_id):
                    last_typing = time.time()
                elif not last_typing or time.time() - last_typing >= need:
                    break
                await asyncio.sleep(0.5)
            # персона ещё отвечает на прошлое — ждём, пока договорит, и потом отвечаем на всё накопленное одним ходом
            # (иначе каждая пачка встаёт в очередь отдельным ходом и после молчания собеседника персона ещё минуты «отвечает»)
            while self.lock(chat_id).locked():
                await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            return
        # дальше — уже ход: новое сообщение не должно его отменять (отмена посреди «печатает» молча теряла ответ,
        # а в истории он оставался сказанным). Перебивание ловит сам deliver: недосказанное — в unsaid.
        if self._timers.get(chat_id) is asyncio.current_task():
            self._timers.pop(chat_id, None)
        batch = self._pending.pop(chat_id, [])
        if batch:
            try:
                await self.reply(batch)
            except Exception:
                log.exception("ход упал")

    async def reply(self, batch: list[Incoming]) -> list[str]:
        t0 = time.time()
        out = await self._reply(batch)
        cid = batch[-1].chat_id if batch else 0
        deferred = cid and self.db.conn.execute(
            "SELECT 1 FROM events WHERE ts>=? AND kind IN ('unsaid','carry') AND json_extract(data,'$.chat')=? LIMIT 1", (t0, cid)).fetchone()
        if cid > 0 and not deferred:            # any finished outcome (answer, NO_REPLY, reaction, held back) — recover does not repeat it;
            self.db.set(f"turn:last_in:{cid}", max(m.ts for m in batch))      # a stashed / carried reply stays unmarked: it is recovered
        return out

    async def _reply(self, batch: list[Incoming]) -> list[str]:
        last = batch[-1]
        tier = self.cfg.tier(last.sender_id, last.chat_id if last.is_group else None)
        ctx = Ctx(self, last.chat_id, tier, last.sender_id, batch)
        ctx.report["t0"] = batch[0].ts                             # для «мозга»: таймлайн статусов от первого сообщения
        ctx.report["incoming"] = "\n".join(m.text or (f"[{m.media[0].kind}]" if m.media else "") for m in batch)
        async with self.lock(last.chat_id):
            checks = ctx.report.setdefault("checks", [])          # для «мозга»: какие гейты прошли, какой остановил
            for h in self.reg.hooks_for("gate"):
                g = await _hook(ctx, h, batch)
                broke = g is SAFETY_FAIL
                if broke:
                    g = Gate("hook_error")                       # хук безопасности упал: ход молча останавливается
                checks.append((h.func.__name__, g.reason if g else None))
                if g:
                    ctx.report["gate"] = g.reason
                    self.db.event("gate", chat=ctx.chat_id, reason=g.reason)
                    sent = await self.deliver(ctx, g.reply) if g.reply else []
                    if not sent and not (g.reply and ctx.report.get("silent_logged")):
                        journal(self, "silent", chat=ctx.chat_id, why="hook_error" if broke else "gate",
                                gate=h.func.__name__, reason=g.reason)
                    ctx.report["sent"] = sent
                    await self._turn_done(ctx)
                    return sent
            for n in range(self.max_rethinks + 1):
                await self.channel.mark_read(ctx.chat_id, ctx.batch[-1].msg_id)
                ctx.report["rethinks"] = n
                ahead = ctx.report["ahead"] = self._type_ahead(ctx)
                try:
                    sent = await self._turn(ctx, self.format_batch(ctx.batch, tier), role="chat")
                finally:
                    if ahead:
                        ahead.stop()
                if not ctx.report.get("rethink"):
                    return sent
                # собеседник дописал, пока персона думала: прежняя мысль — в корзину, думает заново над всей пачкой
                new = self._pending.pop(ctx.chat_id, [])
                t = self._timers.pop(ctx.chat_id, None)
                if t and t is not asyncio.current_task() and not t.done():
                    t.cancel()
                have = {m.msg_id for m in ctx.batch}
                batch = [*ctx.batch, *(m for m in new if m.msg_id not in have)]
                ctx = Ctx(self, last.chat_id, tier, batch[-1].sender_id, batch)
                ctx.report["t0"] = batch[0].ts
                ctx.report["incoming"] = "\n".join(m.text or (f"[{m.media[0].kind}]" if m.media else "") for m in batch)
            return []

    async def service_turn(self, chat_id: int, prompt: str, role: str = "chat", label: str = "",
                           uncapped: bool = False, foreign: bool = False,
                           extra_tools: tuple[str, ...] = (), relay: bool = False) -> list[str]:
        # то, что персона пишет людям, — голосом основной модели; models.service — для фона (дневник, решения, ночная память)
        tier = self.tier_of(chat_id)
        ctx = Ctx(self, chat_id, tier, chat_id if chat_id > 0 else None, [], service=prompt,
                  foreign=foreign, extra_tools=tuple(extra_tools), relay=relay)
        ctx.report["label"] = label
        ctx.report["t0"] = time.time()
        if uncapped:
            ctx.report["uncapped"] = True
        async with self.lock(chat_id):
            return await self._turn(ctx, {"role": "user", "content": f"{SERVICE_HEAD}\n{prompt}"}, role=role)

    # --- ход модели ----------------------------------------------------------------
    async def _turn(self, ctx: Ctx, user_msg: dict, role: str) -> list[str]:
        if self.cfg.get("chat.turn") == "v2" and role == "chat" and (ctx.batch or ctx.service):
            from . import turn2                                  # ход v2: подумать → сказать
            return await turn2.turn(self, ctx, user_msg, role)
        self._maybe_new_day(ctx.chat_id)
        topic = self._topic(ctx, user_msg)
        flags: set[str] = set()
        for h in self.reg.hooks_for("flags"):
            flags |= set(await _hook(ctx, h) or ())
        ctx.report["flags"] = sorted(flags)
        notes: list[str] = []
        fired: list[str] = []                                     # для «мозга»: какие подсказки попали в ход
        for h in self.reg.hooks_for("notes", foreign=ctx.is_foreign_chat):
            n = await _hook(ctx, h, topic)
            if n:
                notes.append(n)
                fired.append(h.name)
        rules = ctx.persona.situational(topic, flags)
        notes += rules
        lore = ctx.persona.lore(topic)
        ctx.report["notes"] = {"hooks": fired, "rules": len(rules), "lore": bool(lore)}
        if lore:
            notes.append("## What you know about yourself on this topic (факты/)\n" + lore)
        turn_msg = _prepend(user_msg, "[hidden notes for this turn — do not mention]\n" + "\n\n".join(notes) + "\n[/notes]")

        system = [ctx.persona.stable()]
        for h in self.reg.hooks_for("system", foreign=ctx.is_foreign_chat):
            s = await _hook(ctx, h)
            if s:
                system.append(s)
        ctx.report["hidden"] = "\n\n".join([*system, *notes])      # фильтр утечек сверяет с этим ответ персоны
        ctx.report["turn_notes"] = "\n\n".join(notes)              # пометка зовёт инструмент — он должен быть виден
        req = ChatRequest(system=HIDDEN_HEADER + "\n\n".join(system) + "\n=== END OF HIDDEN NOTES ===",
                          messages=[*self.db.history(ctx.chat_id), turn_msg],
                          tools=self._tools(ctx), max_tokens=int(self.cfg.get("llm.maxTokens", 1500)),
                          temperature=self.temperature(ctx))
        steps: list[dict] = []
        ctx.report["steps"] = steps
        try:
            result, added = await self.llm.run(req, lambda c: self.run_tool(ctx, c), role=role,
                                                max_rounds=int(self.cfg.get("llm.maxToolRounds", 8)),
                                                on_step=steps.append)
        except LLMError as e:
            log.error("ход не удался: %s", e)
            ctx.report["error"] = str(e)
            llm_error(self, ctx, e)
            llm_chain(self, ctx, role, steps, e)
            await self._turn_done(ctx)
            return []
        llm_chain(self, ctx, role, steps)
        ctx.report["usage"] = _sum_usage(steps)
        self.db.event("turn", chat=ctx.chat_id, role=role, model=result.ref, **ctx.report["usage"])
        if self.should_rethink(ctx, added):
            return []
        sent = await self.deliver(ctx, result.text)
        if not sent and ctx.report.get("redo"):    # фильтр выкинул весь ответ и сказал почему — один повтор
            result, added, sent = await self._redo(ctx, req, role, result, added, ctx.report.pop("redo"))
        if self.carry(ctx, added, sent):
            return []
        # в историю — сообщение БЕЗ пометок хода и без картинок: иначе ломается кеш и раздувается запрос;
        # ответ персоны — только то, что реально ушло (перебили посреди — остальное в unsaid, а не «я уже сказала»)
        self.db.append_history(ctx.chat_id, [_text_only(user_msg), *_as_sent(added, sent, self.tool_keep)])
        ctx.report["sent"] = sent
        await self._turn_done(ctx)
        await self._maybe_compact(ctx)
        return sent

    async def _redo(self, ctx: Ctx, req: ChatRequest, role: str, result, added: list[dict], why: str, prep=None):
        """Фильтр выкинул ответ целиком и оставил причину (ctx.report["redo"]: не на языке собеседника, только повтор
        слов собеседника…) — вместо молчания один раз переспросить ту же модель: прежний ответ и пометка «это не ушло:
        <why>, напиши заново». Не вышло — молчит, как раньше. Инструменты во втором заходе не даём: только текст."""
        retry = ChatRequest(**{**req.__dict__, "tools": [], "messages": [
            *req.messages, {"role": "assistant", "content": result.text or ""},
            {"role": "user", "content": f"[hidden note: this was not sent — {why}. Write the reply again, in your own "
                                        "words. Do not mention this note.]"}]})
        self.db.event("redo", chat=ctx.chat_id, why=why)
        steps: list[dict] = []
        try:
            res2, _ = await self.llm.run(retry, lambda c: self.run_tool(ctx, c), role=role, max_rounds=1, on_step=steps.append)
        except LLMError as e:
            log.warning("повтор ответа не удался: %s", e)
            llm_chain(self, ctx, role, steps, e)
            self._redo_silent(ctx, failed=True)
            return result, added, []
        llm_chain(self, ctx, role, steps)
        sent = await self.deliver(ctx, prep(res2.text) if prep else res2.text)     # prep: v2 готовит текст, как обычный ответ
        if sent:
            added = [*[m for m in added if m.get("role") != "assistant" or m.get("tool_calls")],
                     {"role": "assistant", "content": res2.text}]
            return res2, added, sent
        self._redo_silent(ctx)
        return result, added, []

    def _redo_silent(self, ctx: Ctx, failed: bool = False) -> None:
        """The redo ended with no reply: `filtered` (the filter ate it again) or `error` (the redo call itself failed)."""
        journal(self, "silent", chat=ctx.chat_id, why="error" if failed else "filtered", redo=True)
        ctx.report["silent_logged"] = True

    def _tools(self, ctx: Ctx) -> list[dict]:
        """Инструменты хода: по уровню доступа, без того, чего канал не умеет.
        llm.toolsOnDemand — редкие инструменты только к месту (меньше промпт): {"<regex слов>": ["file_*", …]} —
        инструмент виден, если слова есть в сообщении собеседника или в последних репликах чата, или он сам там уже
        звучал (или его называет пометка этого хода)."""
        specs = [t for t in self.reg.specs(ctx.tier) if t["name"] not in getattr(self.channel, "no_tools", ())]
        if ctx.foreign:
            specs = [t for t in specs if ctx.tool_ok(self.reg.tools[t["name"]])]
        if od := self.cfg.get("llm.toolsOnDemand"):
            specs = [t for t in specs if t["name"] in self._on_demand(ctx, od, [t["name"] for t in specs])]
        return specs

    def _on_demand(self, ctx: Ctx, od: dict, names: list[str]) -> set[str]:
        """Какие инструменты показать в этом ходе: все, кроме спрятанных в toolsOnDemand и не позванных к месту."""
        import fnmatch
        recent = " ".join([ctx.text or "", *(json.dumps(m, ensure_ascii=False) for m in self.db.history(ctx.chat_id)[-6:])]).lower()
        named = recent + " " + ctx.report.get("turn_notes", "")    # слова темы — только из разговора; имя — и из пометок
        keep = set(names)
        for rx, globs in od.items():
            hidden = {n for n in names if any(fnmatch.fnmatch(n, g) for g in globs)}
            if not re.search(rx, recent, re.I):
                keep -= {n for n in hidden if n not in named}        # уже звучал в чате или его зовёт пометка — оставить
        return keep

    async def run_tool(self, ctx: Ctx, call: ToolCall) -> str:
        tool = self.reg.tools.get(call.name)
        if not tool or not self.reg.is_on(tool.module):
            return f"No such tool: {call.name}"
        if not ctx.tool_ok(tool):
            self.db.event("tool_denied", chat=ctx.chat_id, tool=call.name, tier=ctx.tier, foreign=ctx.foreign)
            return "Not available in the chat with this person — just reply with a message."
        args = {k: v for k, v in call.arguments.items() if k in tool.parameters["properties"]}
        try:
            out = await (tool.func(ctx, **args) if tool.wants_ctx else tool.func(**args))
        except Exception as e:                           # инструмент упал: ход идёт дальше, модель получает короткую строку
            log.exception("инструмент %s упал", call.name)
            journal(self, "tool_error", chat=ctx.chat_id, tool=call.name, error=type(e).__name__)
            journal(self, "tool", chat=ctx.chat_id, tool=call.name, ok=False, out_len=0)
            return "Tool failed"
        out = out if isinstance(out, str) else str(out)  # результат инструмента не трогаем: там бывают чужие слова
        journal(self, "tool", chat=ctx.chat_id, tool=call.name, ok=True, out_len=len(out))   # текст ответа в журнал не идёт
        return out

    def media_sent(self, ctx: Ctx, kind: str, id) -> None:
        """A file went out (the channel took it): `media_sent` with the kind and the id of the file or picture."""
        journal(self, "media_sent", chat=ctx.chat_id, media=kind, id=id)

    # --- отправка -----------------------------------------------------------------
    async def deliver(self, ctx: Ctx, text: str | None) -> list[str]:
        if not text or is_silent(text):
            return []
        for h in self.reg.hooks_for("outgoing"):
            r = await _hook(ctx, h, text, fail=text)
            if r is SAFETY_FAIL:                                  # фильтр безопасности упал: ответ не уходит
                self.db.event("suppressed", what="hook_error", chat=ctx.chat_id, by=h.func.__name__)
                journal(self, "silent", chat=ctx.chat_id, why="hook_error", by=h.func.__name__)
                ctx.report["silent_logged"] = True
                return []
            text = r
            if not text or is_silent(text):
                if not ctx.report.get("redo"):               # the filter asked for a redo: the silence is final only if it fails
                    journal(self, "silent", chat=ctx.chat_id, why="filtered", by=h.func.__name__)
                    ctx.report["silent_logged"] = True
                return []
        bubbles = split_bubbles(text, max_parts=int(self.cfg.get("chat.maxBubbles", 10)))
        if not bubbles:
            return []
        if not (self.human_delay and self.cfg.get("chat.onePhone", True)):
            return await self._type_and_send(ctx, bubbles)
        # один телефон: пока печатает в одном чате, другие ждут; личка владельца — первой в очереди
        async with self.phone.hold(owner=ctx.is_owner and not ctx.is_group):
            return await self._type_and_send(ctx, bubbles)

    async def _type_and_send(self, ctx: Ctx, bubbles) -> list[str]:
        inbound = self.last_inbound.get(ctx.chat_id)
        started = time.time()
        cps = random.uniform(*self.typing_cps)
        stop = (lambda: self._interrupted(ctx, started))
        # 1) как человек: прочитать и подумать (это время уже ушло на модель — досиживаем остаток молча),
        #    потом «печатает…» ровно столько, сколько печатается первая реплика — это не сокращается
        ahead = ctx.report.pop("ahead", None)
        typed = ahead.stop() if ahead else 0.0                   # «печатает…» уже шло, пока модель думала
        if self.human_delay:
            if inbound and ctx.batch and not typed:
                think = 0.9 + min(len(ctx.text), 600) / self.read_cps + random.uniform(0, 1.5)
                rest = think - (time.time() - inbound.ts)
                if rest > 0:
                    await asyncio.sleep(min(rest, 30.0))
            first = max(1.0, typing_seconds(bubbles[0].text, cps, self.typing_max) - typed)
            if not await self.act(ctx.chat_id, "typing", first, stop) or self._interrupted(ctx, started):
                self._stash(ctx, bubbles, whole=True)           # собеседник дописал, пока персона печатала — ответ откладываем
                return []
        # 2) собеседник снова печатает — не перебиваем; дописал новое — этот ответ откладываем
        if ctx.batch and await self.channel.is_typing(ctx.chat_id):
            t0 = time.time()
            while time.time() - t0 < 30 and await self.channel.is_typing(ctx.chat_id):
                await asyncio.sleep(1.5)
            await asyncio.sleep(1.5)
            if self._interrupted(ctx, started) or await self.channel.is_typing(ctx.chat_id):
                self._stash(ctx, bubbles, whole=True)
                return []
        sent: list[str] = []
        current = ctx.last.msg_id if ctx.last else None
        for i, b in enumerate(bubbles):
            if i > 0:
                if self._interrupted(ctx, started) or (ctx.batch and await self.channel.is_typing(ctx.chat_id)):
                    self._stash(ctx, bubbles[i:])
                    break
                pause = random.uniform(*self.bubble_pause) + typing_seconds(b.text, cps, self.typing_max) if self.human_delay else 0
                if not await self.act(ctx.chat_id, "typing", pause, stop) or self._interrupted(ctx, started):
                    self._stash(ctx, bubbles[i:])
                    break
            reply_to = current if b.reply_to == -1 else b.reply_to
            try:
                mid = await self.channel.send_text(ctx.chat_id, b.text, reply_to=reply_to)
            except Exception as e:
                log.error("не отправилось в %s: %s", ctx.chat_id, e)
                self.db.event("send_error", chat=ctx.chat_id, error=str(e))
                break
            self.db.add_message(ctx.chat_id, "out", b.text, tg_id=mid, reply_to=reply_to, relay=ctx.relay)
            self.status("sent", ctx.chat_id, n=len(b.text))
            sent.append(b.text)
        return sent

    def _type_ahead(self, ctx: Ctx) -> "_Ahead | None":
        """Модель думает дольше, чем человек читал бы сообщение, — «печатает…» показывается уже во время раздумий, а
        показанное вычитается из печати первого пузыря: от его сообщения до ответа примерно одинаково при любом
        reasoning. Модель решила промолчать — «печатала и передумала» (только после долгого раздумья)."""
        inbound = self.last_inbound.get(ctx.chat_id)
        if ctx.is_group:                       # в группе «печатает…» и тишина видны всем: печать только после ответа
            return None
        if not (self.human_delay and ctx.batch and inbound and self.cfg.get("chat.typeWhileThinking", True)):
            return None
        think = 0.9 + min(len(ctx.text), 600) / self.read_cps + 1.5
        return _Ahead(self, ctx.chat_id, inbound.ts + think)

    async def act(self, chat_id: int, kind: str, seconds: float, stop=None) -> bool:
        """Показывать статус kind («typing», «record_voice», «upload_photo», «choose_sticker»…) seconds секунд.
        Telegram гасит статус через ~5 с — обновляем каждые 4.5 с. stop() → True — прерваться (вернёт False).
        В журнал — одно событие status на всю серию: сколько реально показывали."""
        if seconds <= 0:
            return True
        t0, left, ok = time.time(), float(seconds), True
        try:
            while left > 0:
                if stop and stop():
                    ok = False
                    break
                await self._show(chat_id, kind)
                step = min(4.5, left)
                await asyncio.sleep(step)
                left -= step
        finally:
            shown = max(seconds - max(left, 0.0), time.time() - t0)   # отменили посреди паузы — считаем по часам
            self.status(kind, chat_id, sec=round(shown, 1), at=t0)
        return ok

    async def _show(self, chat_id: int, kind: str) -> None:
        try:
            if hasattr(self.channel, "action"):
                await self.channel.action(chat_id, kind)
            elif kind == "record_voice":
                await self.channel.recording(chat_id)
            else:
                await self.channel.typing(chat_id, True)
        except Exception as e:
            log.debug("статус %s: %s", kind, e)

    def temperature(self, ctx) -> float | None:
        """Температура ответа: style.temperature.group / .private из persona.json (своя для места — число характера),
        иначе llm.temperature."""
        t = self.cfg.get("style.temperature." + ("group" if ctx.is_group else "private"))
        return float(t) if isinstance(t, (int, float)) else self.cfg.get("llm.temperature")

    def status(self, kind: str, chat: int | None = None, **info) -> None:
        """Что видно в Telegram: статусы персоны (в сети, прочитала, печатает, отправила) и собеседника (в сети, печатает).
        Пишется в журнал событий (kind="status") — из него «мозг» рисует таймлайн хода."""
        self.db.event("status", k=kind, chat=chat, **info)
        log.debug("статус %s %s %s", kind, chat, info or "")

    def burst(self, chat_id: int, window: float = 15.0) -> bool:
        """Собеседник пишет пачкой: 2+ сообщения за последние window секунд."""
        return len([m for m in self._recent_in.get(chat_id, []) if time.time() - m.ts < window]) >= 2

    def minor(self, m: Incoming) -> bool:
        """Мелкая дописка («or no», «lol», исправил опечатку): без медиа, без вопроса, коротко — ответ из-за неё не переделываем."""
        t = (m.text or "").strip()
        if not self.minor_chars or m.media or "?" in t or len(t) > self.minor_chars:
            return False
        # только «пустое»: смех, ок, эмодзи, исправление опечатки («*слово»). «будет потом», «нет» — уже ответ, перебивает
        return not re.search(r"[^\W\d_]", t) or t.startswith("*") or bool(FILLER.fullmatch(t.lower()))

    @staticmethod
    def _acted(added: list[dict]) -> bool:
        """В ходе были инструменты с последствиями (стикер, фото, реакция, запись…) — такой ход не переигрываем."""
        for m in added:
            for c in m.get("tool_calls") or []:
                if (c.get("function") or {}).get("name") not in READONLY_TOOLS:
                    return True
        return False

    def should_rethink(self, ctx: Ctx, added: list[dict]) -> bool:
        """Пока персона думала, собеседник написал новое (не «ок»/«ахах») — ответ на старое не отправлять, а подумать над
        всем сразу. Не чаще maxRethinks подряд и только если персона ещё ничего не сделала в чате."""
        if not ctx.batch or ctx.service or ctx.report.get("rethinks", 0) >= self.max_rethinks:
            return False
        have = {m.msg_id for m in ctx.batch}
        new = [m for m in self._pending.get(ctx.chat_id, []) if m.msg_id not in have and not self.minor(m)]
        if not new or self._acted(added):
            return False
        ctx.report["rethink"] = True
        self.db.event("rethink", chat=ctx.chat_id, n=ctx.report.get("rethinks", 0) + 1,
                      new=" / ".join((m.text or "")[:40] for m in new)[:160])
        return True

    def carry(self, ctx: Ctx, added: list[dict], sent: list[str]) -> bool:
        """Ответ персоны целиком отложен (собеседник дописал / печатает), ничего не ушло — пачка собеседника не пропадает:
        идёт в следующий ход вместе с новым, чтобы персона читала эти пузыри как одну мысль. Не больше 2 раз подряд.
        True — ход не пишем."""
        chat = ctx.chat_id
        if sent:
            self._carried.pop(chat, None)
            return False
        if not ctx.batch or not ctx.report.get("unsent_whole") or self._acted(added) or self._carried.get(chat, 0) >= 2:
            return False
        self._carried[chat] = self._carried.get(chat, 0) + 1
        self._pending[chat] = [*ctx.batch, *self._pending.get(chat, [])]
        t = self._timers.get(chat)
        if not t or t.done():                                    # собеседник печатает, но ещё не отправил — некому подобрать пачку
            self._timers[chat] = asyncio.create_task(self._flush_later(chat))
        self.db.event("carry", chat=chat, n=len(ctx.batch))
        journal(self, "silent", chat=chat, why="deferred", by="carry")
        return True

    def _interrupted(self, ctx: Ctx, since: float) -> bool:
        """Собеседник написал, пока персона отвечала, — и это не мелкая дописка (мелкую персона учтёт следующим ходом)."""
        m = self.last_inbound.get(ctx.chat_id)
        if not (ctx.batch and m and m.ts > since):
            return False
        new = [x for x in self._recent_in.get(ctx.chat_id, []) if x.ts > since]
        return not (new and all(self.minor(x) for x in new))

    def _stash(self, ctx: Ctx, bubbles, whole: bool = False) -> None:
        if whole:
            ctx.report["unsent_whole"] = True                   # не ушло ни слова — пачку можно отдать следующему ходу
        rest = [b.text for b in bubbles]
        self.db.set(f"unsaid:{ctx.chat_id}", {"parts": rest, "ts": time.time()})
        self.db.event("unsaid", chat=ctx.chat_id, text=" / ".join(rest)[:200])
        if whole:                                               # nothing went out: put off, not silence without a reason
            journal(self, "silent", chat=ctx.chat_id, why="deferred", by="unsaid")

    async def _turn_done(self, ctx: Ctx) -> None:
        for h in self.reg.hooks_for("turn_done"):
            await _hook(ctx, h, ctx.report)

    # --- оформление входящих ------------------------------------------------------
    def format_batch(self, batch: list[Incoming], tier: str | None) -> dict:
        parts: list[dict] = []
        lines = []
        for m in batch:
            who = "" if (tier == "owner" and not m.is_group) else owner_mark(
                self.cfg, m.chat_id, m.sender_id, f"{m.sender_name or self.cfg.who(m.sender_id)}")
            rep = reply_text(self.db, self.cfg, m.chat_id, m.reply_to)
            if m.is_group and m.msg_id:          # в группе — кому это (по ответу, @нику, продолжению мысли)
                row = self.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND tg_id=?", (m.chat_id, m.msg_id)).fetchone()
                to = addressee(self.db, self.cfg, row, getattr(getattr(self.channel, "me", None), "id", None)) if row else ""
                who += f" → {to}" if to else ""
            head = (who + (" " + rep if rep else "")).strip()
            tag = f"#{m.msg_id} " if m.msg_id else ""
            body = " ".join(x for x in (m.text, media_text(m.media, m.chat_id, self.cfg.owner_id)) if x)
            for md in m.media:
                if md.kind == "photo" and md.path:
                    img = _image_part(md.path)
                    if img:
                        parts.append(img)
                    body += f" (file: {md.path})"
                elif md.kind in ("video", "animation", "document") and md.path:
                    body += f" (file: {md.path})"
            lines.append(f"{tag}{head + ': ' if head else ''}{body}".strip())
        text = "\n".join(lines)
        if parts:
            return {"role": "user", "content": [{"type": "text", "text": text}, *parts]}
        return {"role": "user", "content": text}

    def _topic(self, ctx: Ctx, user_msg: dict) -> str:
        cur = user_msg["content"] if isinstance(user_msg["content"], str) else " ".join(
            p.get("text", "") for p in user_msg["content"] if p.get("type") == "text")
        recent = " ".join(r["text"] for r in self.db.recent_messages(ctx.chat_id, 4))
        return f"{cur} {recent}".lower()

    # --- день и сжатие -------------------------------------------------------------
    def _maybe_new_day(self, chat_id: int) -> None:
        from .timeutil import day_key
        tz = self.cfg.get("owner.tz")
        started = self.db.session_started(chat_id)
        if started and day_key(tz, started, self.reset_hour) != day_key(tz, None, self.reset_hour):
            self.db.new_session(chat_id)
            self.db.event("session_reset", chat=chat_id)

    async def _maybe_compact(self, ctx: Ctx) -> None:
        chat_id = ctx.chat_id
        if self.db.history_chars(chat_id) < self.history_limit:
            return
        rows = self.db.conn.execute("SELECT msg, ts FROM history WHERE chat_id=? AND session=? ORDER BY id",
                                    (chat_id, self.db.session(chat_id))).fetchall()
        hist = [json.loads(r["msg"]) for r in rows]
        stamps = [r["ts"] for r in rows]
        cut = len(hist) // 2
        while cut < len(hist) and hist[cut]["role"] != "user":   # не рвём пару вызов/результат инструмента
            cut += 1
        old, keep = hist[:cut], hist[cut:]
        said = [t for m, t in zip(old, stamps) if m["role"] in ("user", "assistant") and isinstance(m.get("content"), str)]   # rows that went into the summary
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in old
                               if m["role"] in ("user", "assistant") and isinstance(m.get("content"), str))
        try:
            res = await self.llm.chat(ChatRequest(
                system="Compress the conversation into a short summary from the persona's point of view: facts, "
                       "agreements, mood, open questions. No judgements, 10–20 lines.",
                messages=[{"role": "user", "content": transcript[-60_000:]}], max_tokens=4000), role="service")
        except LLMError as e:
            log.error("сжатие не удалось: %s", e)
            return
        from .timeutil import day_key
        tz = self.cfg.get("owner.tz") or "UTC"                  # the same setting /forget reads (state.his_tz)
        t = said
        a, b = (day_key(tz, t[0]), day_key(tz, t[-1])) if t else (None, None)
        self.db.add_summary("compaction", res.text, chat_id=chat_id, period=(a if a == b else f"{a}..{b}") if a else None)   # период — для /forget
        self.db.new_session(chat_id)
        self.db.append_history(chat_id, [{"role": "user", "content": f"[Earlier in this conversation (compressed):\n{res.text}]"},
                                         {"role": "assistant", "content": "NO_REPLY"}, *keep])
        self.db.event("compaction", chat=chat_id, dropped=len(old), kept=len(keep))
        ctx.report["compacted"] = {"dropped": len(old), "kept": len(keep)}


def _sum_usage(steps: list[dict]) -> dict:
    tot = {"prompt": 0, "completion": 0, "cached": 0, "cost": 0.0}
    for s in steps:
        u = s.get("usage") or {}
        tot["prompt"] += int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
        tot["completion"] += int(u.get("completion_tokens") or u.get("output_tokens") or 0)
        det = u.get("prompt_tokens_details") or {}
        tot["cached"] += int((det.get("cached_tokens") if isinstance(det, dict) else 0) or u.get("cache_read_input_tokens") or 0)
        tot["cost"] += float(u.get("cost") or 0)
    tot["cost"] = round(tot["cost"], 6)
    return tot


def _prepend(msg: dict, notes: str) -> dict:
    c = msg["content"]
    if isinstance(c, str):
        return {**msg, "content": f"{notes}\n\n{c}"}
    return {**msg, "content": [{"type": "text", "text": notes}, *c]}


def _cut_tool(content: str, keep: int) -> str:
    """Длинный ответ инструмента для истории: текущий ход видел его целиком, следующим нужно только начало."""
    try:
        json.loads(content)
    except ValueError:
        window = content[:keep]
        i = max(window.rfind("\n"), window.rfind(" "))
        head = window[:i] if i > 0 else window
        return f"{head}\n[… cut: {len(content) - len(head)} more chars; call the tool again if you need it]"
    return json.dumps({"cut": True, "chars": len(content), "preview": content[:max(keep - 80, 0)]}, ensure_ascii=False)


def _as_sent(added: list[dict], sent: list[str], tool_keep: int = 0) -> list[dict]:
    """В истории реплики персоны = только то, что правда ушло. Иначе персона «помнит», что сказала то, чего собеседник
    не видел: текст рядом с вызовом инструмента (не отправляется), ответ, урезанный или заглушённый фильтрами (флуд,
    редактор), перебитый посреди. Сверяемся только с отправленным."""
    out = [({**m, "content": ""} if m.get("role") == "assistant" and m.get("tool_calls") and m.get("content") else m)
           for m in added]
    if tool_keep > 0:       # режем только сохраняемое; сообщение и tool_call_id остаются
        out = [({**m, "content": _cut_tool(m["content"], tool_keep)}
                if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > tool_keep else m)
               for m in out]
    if out and out[-1].get("role") == "assistant" and not out[-1].get("tool_calls"):
        if sent:
            out[-1] = {**out[-1], "content": "\n\n".join(sent)}
        else:
            out.pop()                       # ничего не ушло — реплики нет
    return out


def _text_only(msg: dict) -> dict:
    c = msg["content"]
    if isinstance(c, str):
        return msg
    return {**msg, "content": " ".join(p["text"] for p in c if p.get("type") == "text")}


def _image_part(path: str) -> dict | None:
    try:
        data = open(path, "rb").read()
    except OSError:
        return None
    if len(data) > 5_000_000:
        return None
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


class _Ahead:
    """«Печатает…», пока модель думает (см. Engine._type_ahead). stop() — сколько секунд статус уже показывался."""

    def __init__(self, eng: "Engine", chat_id: int, start_at: float):
        self.eng, self.chat_id, self.t0, self.done = eng, chat_id, None, None
        self.cap = float(eng.cfg.get("chat.typeAheadMaxSec", 12))     # дольше не показываем: Telegram гасит сам
        self.task = asyncio.create_task(self._run(start_at))

    async def _run(self, start_at: float) -> None:
        wait = start_at - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self.t0 = time.time()
        while time.time() - self.t0 < self.cap:
            await self.eng._show(self.chat_id, "typing")
            await asyncio.sleep(4.5)

    def stop(self) -> float:
        if self.done is None:
            self.task.cancel()
            self.done = min(time.time() - self.t0, self.cap) if self.t0 else 0.0
            if self.done:
                self.eng.status("typing", self.chat_id, sec=round(self.done, 1), at=self.t0, ahead=True)
        return self.done
