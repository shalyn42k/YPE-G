"""Канал «чат-бот»: персонаж — обычный Telegram-бот от @BotFather (Bot API, long polling).

Включить: в settings.json  "telegram": {"mode": "bot"}, в .env  BOT_TOKEN=<токен от BotFather>
(имя переменной можно поменять: telegram.tokenEnv).

Что умеет как у юзербота: текст, реплаи, «печатает»/«записывает голосовое», реакции, фото/видео/документы,
голосовые, стикеры (из паков по имени), пересылка, приём фото/голосовых/стикеров/гифок/видео/документов.

Чего у ботов в Telegram нет (инструменты для этого модели не показываются — см. no_tools):
- нельзя увидеть, что человек «печатает» или «в сети» — склейка пачки идёт только по паузе;
- нет поиска гифок @gif и поиска стикерпаков; бот не заходит в чаты по ссылке и не меняет себе аву
  (аву ставят в @BotFather → /setuserpic);
- в группах бот по умолчанию видит только команды, упоминания и ответы на свои сообщения:
  чтобы читал всё — @BotFather → /setprivacy → Disable;
- «заблокировать» — мягкий бан: бот просто перестаёт отвечать этому человеку.

Владелец: /start или /menu в чате с ботом — меню с кнопками (core/debug/panel.py), /new — новая сессия, /restart — новая сессия и чистая память.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections import OrderedDict
from pathlib import Path

from ..config import Config
from ..persona import runtime_dir
from .base import Incoming, Media, OnMessage
from .botapi import Api, BotApiError
from .strangers import note_stranger

log = logging.getLogger("bot")

ALLOWED = ["message", "callback_query", "my_chat_member"]
# инструменты, которые чат-боту недоступны физически (Bot API так не умеет)
NO_TOOLS = {"gif_send", "sticker_find", "avatar_set"}


class BotChannel:
    name = "bot"
    no_tools = NO_TOOLS

    def __init__(self, cfg: Config, state=None, api: Api | None = None):
        self.cfg = cfg
        self.state = state
        env = cfg.get("telegram.tokenEnv") or "BOT_TOKEN"
        token = os.environ.get(env, "")
        if not token and api is None:
            raise SystemExit(f"режим чат-бота: нет токена — положи {env}=<токен от @BotFather> в .env")
        if token and token == os.environ.get("THOUGHTS_BOT_TOKEN"):
            raise SystemExit(f"{env} совпадает с THOUGHTS_BOT_TOKEN: персонажу нужен отдельный бот, «мозг» — свой")
        self.api = api or Api(token, cfg.get("telegram.apiBase"))
        self.me: dict = {}
        self.media_dir = runtime_dir(cfg) / "media" / "inbound"     # у каждой персоны свои (paths.state)
        self._on: OnMessage | None = None
        self.on_joined = None      # ставит движок
        self.on_control = None     # ставит движок: кнопки и команды владельца (меню)
        self._task: asyncio.Task | None = None
        self._strangers: set[int] = set()   # кому уже написали в лог «молчу»
        self._files: OrderedDict[tuple[int, int], dict] = OrderedDict()   # (chat, msg) → вложение, для fetch_media
        self._sets: dict[str, dict] = {}
        self.mention = re.compile(cfg.get("telegram.mentionRegex") or re.escape(cfg.get("persona.name", "")).lower() or "$^", re.I)

    def allowed(self, sender_id: int, chat_id: int) -> bool:
        return self.cfg.tier(sender_id, chat_id if chat_id < 0 else None) is not None

    def _blocked(self) -> set[int]:
        return set((self.state.get("bot:blocked") if self.state is not None else None) or [])

    # --- запуск -------------------------------------------------------------------------
    async def start(self, on_message: OnMessage) -> None:
        self._on = on_message
        self.me = await self.api.call("getMe")
        info = await self.api.call("getWebhookInfo")
        if info.get("url"):   # опрос и вебхук вместе не работают
            await self.api.call("deleteWebhook")
            log.warning("у бота был вебхук %s — сняла, работаю опросом", info["url"])
        await self.api("setMyCommands", commands=[{"command": "new", "description": "Начать разговор заново"}])
        if self.cfg.owner_id:
            await self.api("setMyCommands", scope={"type": "chat", "chat_id": self.cfg.owner_id}, commands=[
                {"command": "menu", "description": "Меню персонажа"},
                {"command": "new", "description": "Новая сессия"}])
        log.info("чат-бот @%s (id %s)", self.me.get("username"), self.me.get("id"))
        self._task = asyncio.create_task(self._poll())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        await self.api.close()

    async def _poll(self) -> None:
        offset = int((self.state.get("bot:offset") if self.state is not None else 0) or 0)
        while True:
            try:
                r = await self.api("getUpdates", offset=offset or None, timeout=30, allowed_updates=ALLOWED)
                if not r.get("ok"):
                    log.warning("getUpdates: %s", r.get("description"))
                    await asyncio.sleep(15 if "Conflict" in str(r.get("description")) else 5)
                    continue
                for u in r.get("result", []):
                    offset = u["update_id"] + 1
                    try:
                        await self.dispatch(u)
                    except Exception:
                        log.exception("обновление %s", u.get("update_id"))
                if self.state is not None and r.get("result"):
                    self.state.set("bot:offset", offset)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("опрос: %s", e)
                await asyncio.sleep(5)

    async def dispatch(self, u: dict) -> None:
        """Одно обновление Bot API (вынесено отдельно — тесты кормят сюда напрямую)."""
        if "callback_query" in u:
            q = u["callback_query"]
            if self.on_control and await self.on_control(q.get("from", {}).get("id", 0), u):
                return
            await self.api("answerCallbackQuery", callback_query_id=q["id"])
            return
        if "my_chat_member" in u:
            mc = u["my_chat_member"]
            chat = mc.get("chat", {})
            if chat.get("type") != "private" and mc.get("new_chat_member", {}).get("status") in ("member", "administrator"):
                if self.on_joined and self.allowed(mc.get("from", {}).get("id", 0), chat["id"]):
                    kind = "канал" if chat.get("type") == "channel" else "группа"
                    await self.on_joined(chat["id"], chat.get("title", ""), kind, [])   # историю бот прочитать не может
            return
        m = u.get("message")
        if not m:
            return
        sender = (m.get("from") or {}).get("id", 0)
        chat = m["chat"]["id"]
        if (m.get("from") or {}).get("is_bot") or sender in self._blocked():
            return
        if not self.allowed(sender, chat):
            if chat > 0:
                note_stranger(self.cfg, self._strangers, sender)
            return
        # владелец в личке: сначала пульт (команды меню, файл для сборщика); не забрал — обычное сообщение
        if sender == self.cfg.owner_id and chat > 0 and self.on_control and await self.on_control(sender, u):
            return
        if self.state is not None:
            key = f"tg:last_in:{chat}"
            if m["message_id"] <= (self.state.get(key) or 0):
                return
            self.state.set(key, m["message_id"])
        inc = await self.to_incoming(m)
        if self._on:
            await self._on(inc)

    # --- входящие ----------------------------------------------------------------------
    def _remember(self, chat: int, mid: int, item: dict) -> None:
        self._files[(chat, mid)] = item
        while len(self._files) > 500:
            self._files.popitem(last=False)

    async def _get(self, chat: int, mid: int, file_id: str, ext: str, max_mb: float = 20) -> str | None:
        try:
            return await self.api.download(file_id, self.media_dir / f"{chat}_{mid}{ext}", max_mb=max_mb)
        except Exception as e:
            log.warning("не скачала медиа %s: %s", mid, e)
            return None

    async def to_incoming(self, m: dict) -> Incoming:
        chat, mid = m["chat"]["id"], m["message_id"]
        private = m["chat"].get("type") == "private"
        media: list[Media] = []
        if st := m.get("sticker"):
            meta = {"emoji": st.get("emoji", ""), "doc_id": st.get("file_unique_id")}
            if st.get("set_name"):
                meta.update(await self._sticker_ref(st))
            thumb = (st.get("thumbnail") or {}).get("file_id")
            fid = st["file_id"] if not (st.get("is_animated") or st.get("is_video")) else thumb
            media.append(Media("sticker", path=await self._get(chat, mid, fid, ".webp") if fid else None, meta=meta))
        elif ph := m.get("photo"):
            media.append(Media("photo", path=await self._get(chat, mid, ph[-1]["file_id"], ".jpg"), mime="image/jpeg"))
        elif v := (m.get("voice") or m.get("video_note")):
            kind = "voice" if m.get("voice") else "video_note"
            media.append(Media(kind, path=await self._get(chat, mid, v["file_id"], ".ogg" if kind == "voice" else ".mp4")))
        elif a := m.get("animation"):
            media.append(Media("animation", path=await self._get(chat, mid, a["file_id"], ".mp4")))
            self._remember(chat, mid, {"file_id": a["file_id"], "ext": ".mp4", "size": a.get("file_size"),
                                       "thumb": (a.get("thumbnail") or {}).get("file_id")})
        elif v := m.get("video"):
            item = {"file_id": v["file_id"], "ext": ".mp4", "size": v.get("file_size"), "thumb": (v.get("thumbnail") or {}).get("file_id")}
            self._remember(chat, mid, item)
            media.append(Media("video", path=await self._get(chat, mid, v["file_id"], ".mp4") if private else None))
        elif d := m.get("document"):
            ext = Path(d.get("file_name") or "").suffix
            self._remember(chat, mid, {"file_id": d["file_id"], "ext": ext, "size": d.get("file_size")})
            media.append(Media("document", path=await self._get(chat, mid, d["file_id"], ext) if private else None,
                               meta={"name": d.get("file_name")}))
        elif au := m.get("audio"):
            media.append(Media("audio", path=await self._get(chat, mid, au["file_id"], ".mp3") if private else None))
        if ph := m.get("photo"):
            self._remember(chat, mid, {"file_id": ph[-1]["file_id"], "ext": ".jpg", "size": ph[-1].get("file_size")})
        fr = m.get("from") or {}
        name = " ".join(x for x in (fr.get("first_name"), fr.get("last_name")) if x)
        text = m.get("text") or m.get("caption") or ""
        rep = m.get("reply_to_message") or {}
        mentioned = False
        if not private:
            low = text.lower()
            uname = (self.me.get("username") or "").lower()
            mentioned = bool(self.mention.search(low) or (uname and f"@{uname}" in low)
                             or (rep.get("from") or {}).get("id") == self.me.get("id"))
            if uname:   # «@имя_бота привет» → «привет»
                text = re.sub(rf"@{re.escape(uname)}\b", "", text, flags=re.I).strip() or text
        return Incoming(chat_id=chat, sender_id=fr.get("id", 0), text=text, msg_id=mid, ts=float(m.get("date") or time.time()),
                        media=media, reply_to=rep.get("message_id"), sender_name=name, is_group=not private,
                        mentioned=mentioned, chat_name=m["chat"].get("title", "") if not private else "",
                        is_channel=m["chat"].get("type") == "channel")

    async def _set(self, name: str) -> dict:
        if name not in self._sets:
            self._sets[name] = await self.api.call("getStickerSet", name=name)
        return self._sets[name]

    async def _sticker_ref(self, st: dict) -> dict:
        try:
            ss = await self._set(st["set_name"])
            idx = next((i for i, s in enumerate(ss["stickers"]) if s.get("file_unique_id") == st.get("file_unique_id")), None)
            return {"pack": ss["name"], "pack_title": ss.get("title", ""), "index": idx}
        except Exception as e:
            log.debug("sticker ref: %s", e)
            return {}

    # --- присутствие: у ботов этого нет -------------------------------------------------------
    async def is_typing(self, chat_id: int) -> bool:
        return False

    def typing_since(self, chat_id: int) -> float | None:
        return None

    def online_since(self, user_id: int) -> float | None:
        return None

    async def mark_read(self, chat_id: int, msg_id: int | None = None) -> None:
        pass   # у ботов нет «прочитано»

    async def typing(self, chat_id: int, on: bool = True) -> None:
        if on:
            await self.api("sendChatAction", chat_id=chat_id, action="typing")

    async def recording(self, chat_id: int) -> None:
        await self.api("sendChatAction", chat_id=chat_id, action="record_voice")

    async def action(self, chat_id: int, kind: str) -> None:
        """Bot API понимает те же имена: typing, record_voice, upload_photo, choose_sticker…"""
        await self.api("sendChatAction", chat_id=chat_id, action=kind)

    # --- отправка ---------------------------------------------------------------------------
    def _check_out(self, chat_id: int) -> None:
        if self.cfg.tier(chat_id if chat_id > 0 else 0, chat_id if chat_id < 0 else None) is None:
            raise PermissionError(f"чат {chat_id} не в вайтлисте")

    @staticmethod
    def _reply(reply_to: int | None) -> dict | None:
        return {"message_id": reply_to, "allow_sending_without_reply": True} if reply_to else None

    def _check_photo(self, chat_id: int, what: str) -> None:
        # the same lock as in telegram.py: not a meme — only into the owner's private chat
        if what != "meme" and chat_id != self.cfg.owner_id:
            raise PermissionError("фото — только в личку владельца")

    async def send_text(self, chat_id: int, text: str, reply_to: int | None = None) -> int | None:
        self._check_out(chat_id)
        r = await self.api.call("sendMessage", chat_id=chat_id, text=text, reply_parameters=self._reply(reply_to),
                                link_preview_options={"is_disabled": True})
        return r["message_id"]

    async def react(self, chat_id: int, msg_id: int, emoji: str) -> bool:
        self._check_out(chat_id)
        r = await self.api("setMessageReaction", chat_id=chat_id, message_id=msg_id,
                           reaction=[{"type": "emoji", "emoji": emoji}])
        if not r.get("ok"):
            log.info("реакция %s не встала: %s", emoji, r.get("description"))
        return bool(r.get("ok"))

    async def send_file(self, chat_id: int, path: str, kind: str = "photo", caption: str | None = None,
                        reply_to: int | None = None, what: str = "photo") -> int | None:
        self._check_out(chat_id)
        self._check_photo(chat_id, what)
        if kind == "document" and self.cfg.tier(chat_id if chat_id > 0 else 0, chat_id if chat_id < 0 else None) != "owner":
            raise PermissionError("документы — только владельцу")
        low = path.lower()
        if kind == "photo" and low.endswith((".mp4", ".mov", ".webm")):
            kind = "video"
        if kind == "photo" and low.endswith(".gif"):
            kind = "animation"
        method, field = {"photo": ("sendPhoto", "photo"), "video": ("sendVideo", "video"), "voice": ("sendVoice", "voice"),
                         "video_note": ("sendVideoNote", "video_note"), "animation": ("sendAnimation", "animation"),
                         "audio": ("sendAudio", "audio")}.get(kind, ("sendDocument", "document"))
        r = await self.api.upload(method, field, path, chat_id=chat_id, caption=caption, reply_parameters=self._reply(reply_to))
        return r["message_id"]

    async def send_voice(self, chat_id: int, ogg: bytes, reply_to: int | None = None) -> int | None:
        self._check_out(chat_id)
        r = await self.api.upload("sendVoice", "voice", ogg, filename="voice.ogg", chat_id=chat_id,
                                  reply_parameters=self._reply(reply_to))
        return r["message_id"]

    async def forward(self, chat_id: int, msg_id: int, from_chat: int | None = None,
                      what: str = "photo") -> int | None:
        self._check_out(chat_id)
        self._check_photo(chat_id, what)
        r = await self.api("forwardMessage", chat_id=chat_id, from_chat_id=from_chat or chat_id, message_id=msg_id)
        return (r.get("result") or {}).get("message_id") if r.get("ok") else None

    # --- стикеры --------------------------------------------------------------------------------
    async def sticker_set(self, name: str) -> dict:
        ss = await self._set(name)
        mime = lambda s: "application/x-tgsticker" if s.get("is_animated") else "video/webm" if s.get("is_video") else "image/webp"
        return {"title": ss.get("title", name), "name": ss["name"],
                "stickers": [{"emoji": s.get("emoji", ""), "mime": mime(s)} for s in ss["stickers"]]}

    async def sticker_image(self, pack: str, index: int):
        s = (await self._set(pack))["stickers"][index]
        fid = s["file_id"] if not (s.get("is_animated") or s.get("is_video")) else (s.get("thumbnail") or {}).get("file_id")
        if not fid:
            return None
        return await self.api.download(fid), "image/webp"

    async def send_sticker(self, chat_id: int, pack: str, index: int, reply_to: int | None = None) -> int | None:
        self._check_out(chat_id)
        s = (await self._set(pack))["stickers"][index]
        r = await self.api.call("sendSticker", chat_id=chat_id, sticker=s["file_id"], reply_parameters=self._reply(reply_to))
        return r["message_id"]

    async def sticker_search(self, query: str, limit: int = 3) -> list[str]:
        return []   # в Bot API нет поиска паков

    # --- чего у ботов нет ---------------------------------------------------------------------
    async def gif_search(self, query: str, limit: int = 4) -> list[bytes | None]:
        return []

    async def gif_send(self, chat_id: int, query: str, index: int, reply_to: int | None = None) -> int | None:
        return None

    async def join(self, link: str) -> tuple[int, str] | None:
        return None

    async def contacts(self) -> list[tuple[int, str]]:
        return []

    async def set_avatar(self, path: str) -> str:
        return "у чат-бота аву меняют в @BotFather → /setuserpic"

    async def block(self, user_id: int, on: bool = True) -> None:
        if self.state is None:
            return
        b = self._blocked()
        (b.add if on else b.discard)(user_id)
        self.state.set("bot:blocked", sorted(b))

    async def fetch_media(self, chat_id: int, msg_id: int, max_mb: float = 20) -> tuple[str | None, str | None]:
        """Только для сообщений, которые бот сам видел (Bot API не даёт читать историю). Лимит Bot API — 20 МБ."""
        item = self._files.get((chat_id, msg_id))
        if not item or (item.get("size") and item["size"] > min(max_mb, 20) * 1024 * 1024):
            return None, None
        base = self.media_dir / f"{chat_id}_{msg_id}"
        try:
            path = await self.api.download(item["file_id"], f"{base}{item['ext']}", max_mb=min(max_mb, 20))
            thumb = await self.api.download(item["thumb"], f"{base}_thumb.jpg") if item.get("thumb") else None
            return path, thumb
        except (BotApiError, OSError) as e:
            log.warning("не скачала %s/%s: %s", chat_id, msg_id, e)
            return None, None
