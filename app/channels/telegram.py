"""Telegram-юзербот на Telethon — напрямую, без эмуляции Bot API.

Секреты: TG_API_ID, TG_API_HASH в .env; сессия — StringSession в файле telegram.session
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
from pathlib import Path

from telethon import TelegramClient, events, functions, types
from telethon.sessions import StringSession

from ..config import Config
from ..persona import runtime_dir
from .base import Incoming, Media, OnMessage
from .strangers import note_stranger

log = logging.getLogger("telegram")

TYPING_TTL = 6.0   # Telegram шлёт «печатает» примерно раз в 5 с


class TelethonChannel:
    name = "telegram"

    def __init__(self, cfg: Config, state=None):
        self.cfg = cfg
        self.state = state            # db: get/set — для догонялки после рестарта
        self.client: TelegramClient | None = None
        self.me = None
        self.media_dir = runtime_dir(cfg) / "media" / "inbound"     # у каждой персоны свои (paths.state)
        self.typing_at: dict[int, float] = {}
        self.online_at: dict[int, float] = {}    # с какого момента человек «в сети» (нет ключа — не в сети/неизвестно)
        self.typing_start: dict[int, float] = {}
        self._strangers: set[int] = set()   # кому уже написали в лог «молчу»
        self._sets: dict = {}          # кеш стикерпаков: имя → результат GetStickerSet
        self.last_activity = 0.0
        self.mention = re.compile(cfg.get("telegram.mentionRegex") or re.escape(cfg.get("persona.name", "")).lower() or "$^",
                                  re.I)
        self._on: OnMessage | None = None
        self.on_joined = None            # (чат, название, вид, история) — ставит движок
        self.on_status = None            # (вид, chat_id, **подробности) — ставит движок: журнал статусов для «мозга»
        self._read_upto: dict[int, int] = {}
        self._bg: list[asyncio.Task] = []

    def allowed(self, sender_id: int, chat_id: int) -> bool:
        return self.cfg.tier(sender_id, chat_id if chat_id < 0 else None) is not None

    # --- запуск -------------------------------------------------------------------
    async def start(self, on_message: OnMessage) -> None:
        self._on = on_message
        sess_path = Path(self.cfg.get("telegram.session"))
        if not sess_path.exists():
            raise SystemExit(f"нет сессии {sess_path}: сначала вход (tools/tg_login.py)")
        self.client = TelegramClient(StringSession(sess_path.read_text().strip()),
                                     int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"],
                                     device_model=self.cfg.get("telegram.device", "Desktop"),
                                     system_version="Linux", app_version="1.0", lang_code="ru", system_lang_code="ru")
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise SystemExit("сессия Telegram не авторизована — повтори вход")
        self.me = await self.client.get_me()
        dialogs = await self.client.get_dialogs(limit=200)   # заодно прогреть кеш сущностей
        try:
            owner = await self.client.get_entity(self.cfg.owner_id)
            if isinstance(owner.status, types.UserStatusOnline):
                self.online_at[self.cfg.owner_id] = time.time()
        except Exception:
            pass
        log.info("вошла как %s (id %s)", self.me.first_name, self.me.id)

        self.client.add_event_handler(self._on_new, events.NewMessage(incoming=True))
        self.client.add_event_handler(self._on_user_update, events.UserUpdate())
        self.client.add_event_handler(self._on_action, events.ChatAction())
        self.client.add_event_handler(self._on_reaction, events.Raw((types.UpdateEditMessage, types.UpdateMessageReactions)))
        self._bg.append(asyncio.create_task(self._look_new(dialogs)))
        self._bg.append(asyncio.create_task(self._offline_loop()))
        self._bg.append(asyncio.create_task(self._catch_up()))

    async def stop(self) -> None:
        for t in self._bg:
            t.cancel()
        if self.client:
            try:
                await self.client(functions.account.UpdateStatusRequest(offline=True))
            except Exception:
                pass
            await self.client.disconnect()

    # --- входящие ------------------------------------------------------------------
    def _st(self, kind: str, chat: int | None = None, **info) -> None:
        if self.on_status:
            try:
                self.on_status(kind, chat, **info)
            except Exception as e:
                log.debug("статус: %s", e)

    async def _on_user_update(self, ev) -> None:
        uid = ev.user_id
        mine = self.allowed(uid, uid)              # в журнал — только те, с кем персоне можно говорить
        if ev.status is not None:
            if isinstance(ev.status, types.UserStatusOnline):
                if uid not in self.online_at and mine:
                    self._st("his_online", uid)
                self.online_at.setdefault(uid, time.time())
            else:
                if uid in self.online_at and mine:
                    self._st("his_offline", uid)
                self.online_at.pop(uid, None)
        if ev.typing and not ev.cancel:
            now = time.time()
            if now - self.typing_at.get(uid, 0) > 15:   # новая серия
                self.typing_start[uid] = now
                if mine:
                    self._st("his_typing", uid)
            self.typing_start.setdefault(uid, now)
            self.typing_at[uid] = now
        elif ev.cancel:
            self.typing_at[uid] = 0.0
            self.typing_start.pop(uid, None)

    async def _on_new(self, ev) -> None:
        m = ev.message
        if not self.allowed(m.sender_id or 0, m.chat_id):
            if m.is_private:
                note_stranger(self.cfg, self._strangers, m.sender_id or 0)
            return   # чужие: ничего не скачиваем и не передаём дальше
        try:
            if getattr(await m.get_sender(), "bot", False):
                return   # боты — не собеседники
        except Exception:
            pass
        self.typing_start.pop(m.sender_id, None)
        if m.sender_id:
            self.online_at.setdefault(m.sender_id, time.time())   # пишет — значит в сети
        self.typing_at[m.sender_id] = 0.0
        await self._push(m)

    async def _push(self, m) -> None:
        if self.state is not None:
            key = f"tg:last_in:{m.chat_id}"
            if m.id <= (self.state.get(key) or 0):
                return   # уже обработано (догонялка + живое событие)
            self.state.set(key, m.id)
        incoming = await self.to_incoming(m)
        if self._on:
            await self._on(incoming)

    async def to_incoming(self, m) -> Incoming:
        media: list[Media] = []
        if m.sticker:
            emo = next((a.alt for a in m.sticker.attributes if isinstance(a, types.DocumentAttributeSticker)), "")
            meta = {"emoji": emo, "doc_id": m.sticker.id, **(await self._sticker_ref(m.sticker))}
            media.append(Media("sticker", path=await self._download(m, ".webp", thumb=True), meta=meta))
        elif m.photo:
            media.append(Media("photo", path=await self._download(m, ".jpg"), mime="image/jpeg"))
        elif m.voice or m.video_note:
            media.append(Media("voice" if m.voice else "video_note", path=await self._download(m, ".ogg" if m.voice else ".mp4")))
        elif m.gif:              # гифки маленькие — качаем везде (их надо «увидеть»)
            media.append(Media("animation", path=await self._download(m, ".mp4")))
        elif m.video:            # в группах тяжёлое не качаем сразу — зрение докачает, если надо
            media.append(Media("video", path=await self._download(m, ".mp4") if m.is_private else None))
        elif m.document:
            media.append(Media("document", path=await self._download(m, "") if m.is_private else None,
                               meta={"name": m.file.name}))
        sender_name = ""
        try:
            s = await m.get_sender()
            sender_name = " ".join(x for x in (getattr(s, "first_name", None), getattr(s, "last_name", None)) if x)
        except Exception:
            pass
        mentioned = False
        chat_name = ""
        reply_to = getattr(m.reply_to, "reply_to_msg_id", None) if m.reply_to else None
        if not m.is_private:
            try:
                chat_name = getattr(await m.get_chat(), "title", "") or ""
            except Exception:
                pass
            mentioned = bool(self.mention.search((m.message or "").lower()))
            if reply_to and not mentioned:
                try:
                    r = await self.client.get_messages(m.chat_id, ids=reply_to)
                    mentioned = bool(r and r.out)
                except Exception:
                    pass
        return Incoming(chat_id=m.chat_id, sender_id=m.sender_id or 0, text=m.message or "", msg_id=m.id,
                        ts=m.date.timestamp(), media=media, reply_to=reply_to, sender_name=sender_name,
                        is_group=not m.is_private, mentioned=mentioned, chat_name=chat_name,
                        is_channel=bool(m.is_channel and not m.is_group))

    # --- новые чаты: добавили / зашла по ссылке / уже была, но ещё не смотрела ---------
    def _known(self) -> set[int]:
        known = self.state.get("tg:known_chats") if self.state is not None else None
        if known is None and self.state is not None:   # первый запуск: «известны» те, откуда уже что-то приходило
            known = [int(r[0].rsplit(":", 1)[1]) for r in self.state.conn.execute(
                "SELECT key FROM state WHERE key LIKE 'tg:last_in:-%'").fetchall()]
            self.state.set("tg:known_chats", known)
        return set(known or [])

    async def _look_new(self, dialogs) -> None:
        """При старте: группы и каналы, где персона есть, но ещё не осматривалась (не больше 3 за раз, живые за 30 дней)."""
        await asyncio.sleep(5)
        known, n = self._known(), 0
        for d in dialogs:
            if d.is_user or d.id in known or not d.date or time.time() - d.date.timestamp() > 30 * 86400:
                continue
            await self._joined(d.id, old=True)     # персона там давно (аккаунт был там до неё) — не «меня добавили»
            n += 1
            if n >= 3:
                break

    async def _on_reaction(self, u) -> None:
        """Владелец поставил реакцию на сообщение персоны в личке — в журнал статусов (k="his_reaction"); core/chat/feedback.py
        считает её частью его ответа (смеющаяся реакция — смех). Только личка с владельцем: чужие реакции и группы не трогаем, ничего не отправляем."""
        try:
            owner = self.cfg.owner_id
            if isinstance(u, types.UpdateEditMessage):
                m = u.message
                if not getattr(m, "out", False) or getattr(m.peer_id, "user_id", None) != owner or not m.reactions:
                    return
                msg_id, rs = m.id, m.reactions
            else:
                if getattr(u.peer, "user_id", None) != owner:
                    return
                msg_id, rs = u.msg_id, u.reactions
            emojis = [r.reaction.emoticon for r in (rs.recent_reactions or [])
                      if getattr(r.peer_id, "user_id", None) == owner and not r.my and hasattr(r.reaction, "emoticon")]
            if not emojis and not rs.recent_reactions:   # список реакторов скрыт — берём те, что ставила не персона
                emojis = [r.reaction.emoticon for r in (rs.results or [])
                          if r.chosen_order is None and hasattr(r.reaction, "emoticon")]
            for e in emojis:
                self._st("his_reaction", owner, msg=msg_id, emoji=e)
        except Exception as e:
            log.debug("реакция: %s", e)

    async def _on_action(self, ev) -> None:
        if (ev.user_added or ev.user_joined) and self.me and self.me.id in (ev.user_ids or [ev.user_id]):
            # who added the account: the engine reacts only to the owner / trusted (or a join it made itself)
            # (added, but the adder is unknown → 0: treated as a stranger, not as a join of its own)
            by = (getattr(getattr(ev, "action_message", None), "sender_id", None) or 0) if ev.user_added else None
            await self._joined(ev.chat_id, added_by=by if by != self.me.id else None)

    async def _joined(self, chat_id: int, old: bool = False, added_by: int | None = None) -> None:
        if self.state is not None:
            self.state.set("tg:known_chats", sorted(self._known() | {chat_id}))
        try:
            ent = await self.client.get_entity(chat_id)
            title = getattr(ent, "title", "") or str(chat_id)
            kind = "канал" if getattr(ent, "broadcast", False) else "группа"
            msgs = [m for m in await self.client.get_messages(chat_id, limit=50) if not m.action]
        except Exception as e:
            log.warning("не смогла осмотреть %s: %s", chat_id, e)
            return
        history = [await self.to_incoming(m) for m in reversed(msgs)]
        for i in history:
            i.chat_name = i.chat_name or title
        if msgs and self.state is not None:
            self.state.set(f"tg:last_in:{chat_id}", max(m.id for m in msgs))
        log.info("осматриваю %s «%s»: %d сообщений", kind, title, len(history))
        if self.on_joined:
            await self.on_joined(chat_id, title, kind, history, old=old, added_by=added_by)

    async def join(self, link: str) -> tuple[int, str] | None:
        """Зайти по приглашению (t.me/+…, t.me/joinchat/…) или в публичный канал/группу (t.me/имя)."""
        from telethon import errors, utils
        chat = None
        m = re.search(r"(?:t\.me|telegram\.me)/(?:\+|joinchat/)([\w-]+)", link)
        try:
            if m:
                try:
                    upd = await self.client(functions.messages.ImportChatInviteRequest(m.group(1)))
                    chat = upd.chats[0]
                except errors.UserAlreadyParticipantError:
                    chat = (await self.client(functions.messages.CheckChatInviteRequest(m.group(1)))).chat
            else:
                m = re.search(r"(?:t\.me|telegram\.me)/([A-Za-z]\w{3,})/?(?:\s|$)", link + " ")
                if not m:
                    return None
                ent = await self.client.get_entity(m.group(1))
                if not isinstance(ent, types.Channel):
                    return None   # это человек или бот, не чат
                await self.client(functions.channels.JoinChannelRequest(ent))
                chat = ent
        except Exception as e:
            log.info("не зашла по %s: %s", link, e)
            return None
        cid = utils.get_peer_id(chat)
        await self._joined(cid)
        return cid, getattr(chat, "title", "") or str(cid)

    async def _download(self, m, ext: str, thumb: bool = False) -> str | None:
        try:
            self.media_dir.mkdir(parents=True, exist_ok=True)
            target = str(self.media_dir / f"{m.chat_id}_{m.id}{ext}")
            if thumb and m.document and m.document.thumbs:
                return await self.client.download_media(m, file=target, thumb=-1)
            return await self.client.download_media(m, file=target)
        except Exception as e:
            log.warning("не скачала медиа %s: %s", m.id, e)
            return None

    async def _catch_up(self) -> None:
        """Страховка: при старте и раз в 30 с забираем то, что не пришло событием
        (движок лежал или поток обновлений Telegram отвалился). Разрешённые личные чаты и группы, не старше 3 ч.
        Группы тоже: у больших групп Telegram иногда перестаёт присылать события (бывало, большая группа молчала полдня)."""
        if self.state is None:
            return
        self._catch_err: dict[int, str] = {}
        while True:
            ids = [int(r[0].rsplit(":", 1)[1]) for r in self.state.conn.execute(
                "SELECT key FROM state WHERE key LIKE 'tg:last_in:%'").fetchall()]
            ids = [i for i in ids if self.allowed(i if i > 0 else 0, i if i < 0 else None)]
            for cid in ids:
                last = self.state.get(f"tg:last_in:{cid}") or 0
                if not last:
                    continue
                try:
                    msgs = await self.client.get_messages(cid, min_id=last, limit=30)
                except Exception as e:
                    if self._catch_err.get(cid) != str(e):   # одна и та же ошибка — в лог один раз
                        log.warning("догонялка %s: %s", cid, e)
                        self._catch_err[cid] = str(e)
                    continue
                self._catch_err.pop(cid, None)
                for m in reversed([x for x in msgs if not x.out and not x.action]):
                    if time.time() - m.date.timestamp() > 3 * 3600:
                        self.state.set(f"tg:last_in:{cid}", m.id)
                        continue
                    if cid < 0 and not self.allowed(m.sender_id or 0, cid):
                        continue
                    try:
                        if getattr(await m.get_sender(), "bot", False):
                            self.state.set(f"tg:last_in:{cid}", m.id)
                            continue
                    except Exception:
                        pass
                    log.info("догоняю пропущенное %s в %s", m.id, cid)
                    await self._push(m)
            await asyncio.sleep(30)

    # --- присутствие -----------------------------------------------------------------
    async def _online(self) -> None:
        if not self.last_activity:
            self._st("online")
        self.last_activity = time.time()
        try:
            await self.client(functions.account.UpdateStatusRequest(offline=False))
        except Exception as e:
            log.debug("online: %s", e)

    async def online(self) -> None:
        """Отметиться «в сети» (как любое действие персоны); через 1–3 мин без действий — снова не в сети."""
        await self._online()

    async def _offline_loop(self) -> None:
        while True:
            await asyncio.sleep(20)
            if self.last_activity and time.time() - self.last_activity > random.uniform(60, 180):
                self.last_activity = 0.0
                self._st("offline")
                try:
                    await self.client(functions.account.UpdateStatusRequest(offline=True))
                except Exception:
                    pass

    async def is_typing(self, chat_id: int) -> bool:
        return chat_id > 0 and time.time() - self.typing_at.get(chat_id, 0) < TYPING_TTL

    def online_since(self, user_id: int) -> float | None:
        """С какого момента собеседник «в сети» (None — не в сети или статус скрыт)."""
        return self.online_at.get(user_id)

    def typing_since(self, chat_id: int) -> float | None:
        if chat_id > 0 and time.time() - self.typing_at.get(chat_id, 0) < TYPING_TTL:
            return self.typing_start.get(chat_id)
        return None

    async def mark_read(self, chat_id: int, msg_id: int | None = None) -> None:
        if msg_id and msg_id <= self._read_upto.get(chat_id, 0):
            return                                     # уже прочитано (presence раньше ответа) — второй раз не «заходим»
        await self._online()
        try:
            await self.client.send_read_acknowledge(chat_id, max_id=msg_id or 0)
            if msg_id:
                self._read_upto[chat_id] = msg_id
            self._st("read", chat_id, msg=msg_id)
        except Exception as e:
            log.debug("read: %s", e)

    ACTIONS = {"typing": types.SendMessageTypingAction,
               "record_voice": types.SendMessageRecordAudioAction,
               "upload_voice": lambda: types.SendMessageUploadAudioAction(progress=0),
               "upload_photo": lambda: types.SendMessageUploadPhotoAction(progress=0),
               "upload_video": lambda: types.SendMessageUploadVideoAction(progress=0),
               "record_video_note": types.SendMessageRecordRoundAction,
               "choose_sticker": types.SendMessageChooseStickerAction}

    async def action(self, chat_id: int, kind: str) -> None:
        """Статус в чате («печатает…», «записывает голосовое…», «отправляет фото…», «выбирает стикер…»)."""
        try:
            await self.client(functions.messages.SetTypingRequest(chat_id, self.ACTIONS.get(kind, self.ACTIONS["typing"])()))
        except Exception as e:
            log.debug("action %s: %s", kind, e)

    async def typing(self, chat_id: int, on: bool = True) -> None:
        try:
            action = types.SendMessageTypingAction() if on else types.SendMessageCancelAction()
            await self.client(functions.messages.SetTypingRequest(chat_id, action))
        except Exception as e:
            log.debug("typing: %s", e)

    # --- отправка ----------------------------------------------------------------------
    def _check_out(self, chat_id: int) -> None:
        # вайтлист и на выход: писать можно только в разрешённые чаты
        if self.cfg.tier(chat_id if chat_id > 0 else 0, chat_id if chat_id < 0 else None) is None:
            raise PermissionError(f"чат {chat_id} не в вайтлисте")

    def _check_photo(self, chat_id: int, what: str) -> None:
        # the persona's photos and whatever is not named a meme — only into the owner's private chat (groups are not it)
        if what != "meme" and chat_id != self.cfg.owner_id:
            raise PermissionError("фото — только в личку владельца")

    async def send_text(self, chat_id: int, text: str, reply_to: int | None = None) -> int | None:
        self._check_out(chat_id)
        await self._online()
        m = await self.client.send_message(chat_id, text, reply_to=reply_to, link_preview=False)
        return m.id

    async def react(self, chat_id: int, msg_id: int, emoji: str) -> bool:
        self._check_out(chat_id)
        try:
            await self.client(functions.messages.SendReactionRequest(
                peer=chat_id, msg_id=msg_id, reaction=[types.ReactionEmoji(emoticon=emoji)]))
            return True
        except Exception as e:
            log.info("реакция %s не встала: %s", emoji, e)
            return False

    async def send_file(self, chat_id: int, path: str, kind: str = "photo", caption: str | None = None,
                        reply_to: int | None = None, what: str = "photo") -> int | None:
        self._check_out(chat_id)
        self._check_photo(chat_id, what)
        if kind == "document" and self.cfg.tier(chat_id if chat_id > 0 else 0, chat_id if chat_id < 0 else None) != "owner":
            raise PermissionError("документы — только владельцу")   # что именно можно слать — решают инструменты
        await self._online()
        m = await self.client.send_file(chat_id, path, caption=caption, reply_to=reply_to,
                                        voice_note=kind == "voice", video_note=kind == "video_note")
        return m.id

    # --- стикеры (MTProto, без Bot API) ---------------------------------------------------
    async def _get_set(self, short_name: str | None = None, set_id=None):
        key = short_name or f"id:{set_id.id}"
        if key not in self._sets:
            inp = types.InputStickerSetShortName(short_name) if short_name else set_id
            self._sets[key] = await self.client(functions.messages.GetStickerSetRequest(stickerset=inp, hash=0))
            self._sets[self._sets[key].set.short_name] = self._sets[key]
        return self._sets[key]

    async def _sticker_ref(self, doc) -> dict:
        """Из какого пака и какой по счёту стикер (чтобы ответить из того же пака / добавить пак)."""
        try:
            attr = next(a for a in doc.attributes if isinstance(a, types.DocumentAttributeSticker))
            if isinstance(attr.stickerset, types.InputStickerSetEmpty):
                return {}
            ss = await self._get_set(set_id=attr.stickerset)
            idx = next((i for i, d in enumerate(ss.documents) if d.id == doc.id), None)
            return {"pack": ss.set.short_name, "pack_title": ss.set.title, "index": idx}
        except Exception as e:
            log.debug("sticker ref: %s", e)
            return {}

    async def sticker_set(self, name: str) -> dict:
        ss = await self._get_set(name)
        emoji = {}
        for pack in ss.packs:
            for d in pack.documents:
                emoji.setdefault(d, pack.emoticon)
        return {"title": ss.set.title, "name": ss.set.short_name,
                "stickers": [{"emoji": emoji.get(d.id, ""), "mime": d.mime_type} for d in ss.documents]}

    async def fetch_media(self, chat_id: int, msg_id: int, max_mb: float = 20) -> tuple[str | None, str | None]:
        """Скачать вложение сообщения (для коллекции): (файл, кадр-превью у видео). Больше max_mb — не качаем."""
        try:
            m = await self.client.get_messages(chat_id, ids=msg_id)
            if not m or not m.media:
                return None, None
            if m.file and m.file.size and m.file.size > max_mb * 1024 * 1024:
                return None, None
            self.media_dir.mkdir(parents=True, exist_ok=True)
            base = str(self.media_dir / f"{chat_id}_{msg_id}")
            path = await self.client.download_media(m, file=base + (m.file.ext or ""))
            thumb = None
            if (m.video or m.gif) and m.document and m.document.thumbs:
                thumb = await self.client.download_media(m, file=base + "_thumb.jpg", thumb=-1)
            return path, thumb
        except Exception as e:
            log.warning("не скачала %s/%s: %s", chat_id, msg_id, e)
            return None, None

    async def sticker_image(self, pack: str, index: int):
        ss = await self._get_set(pack)
        doc = ss.documents[index]
        if doc.mime_type == "image/webp":
            data = await self.client.download_media(doc, file=bytes)
            return data, "image/webp"
        if doc.thumbs:   # анимированный/видео — берём превью
            data = await self.client.download_media(doc, file=bytes, thumb=-1)
            return data, "image/webp"
        return None

    async def send_sticker(self, chat_id: int, pack: str, index: int, reply_to: int | None = None) -> int | None:
        self._check_out(chat_id)
        await self._online()
        ss = await self._get_set(pack)
        m = await self.client.send_file(chat_id, ss.documents[index], reply_to=reply_to)
        return m.id

    # --- прочее ------------------------------------------------------------------------------
    async def forward(self, chat_id: int, msg_id: int, from_chat: int | None = None,
                      what: str = "photo") -> int | None:
        self._check_out(chat_id)
        self._check_photo(chat_id, what)
        await self._online()
        m = await self.client.forward_messages(chat_id, msg_id, from_chat or chat_id)
        return m.id if m else None

    async def _gifs(self, query: str):
        key = query.strip().lower()
        cache = getattr(self, "_gif_cache", {})
        if key not in cache or time.time() - cache[key][0] > 600:
            cache[key] = (time.time(), await self.client.inline_query("gif", query))
            self._gif_cache = cache
        return cache[key][1]

    async def gif_search(self, query: str, limit: int = 4) -> list[bytes | None]:
        out = []
        for r in list(await self._gifs(query))[:limit]:
            doc = r.document
            try:
                out.append(await self.client.download_media(doc, file=bytes, thumb=-1) if doc and doc.thumbs else None)
            except Exception:
                out.append(None)
        return out

    async def gif_send(self, chat_id: int, query: str, index: int, reply_to: int | None = None) -> int | None:
        self._check_out(chat_id)
        await self._online()
        res = list(await self._gifs(query))
        if not res:
            return None
        m = await res[min(index, len(res) - 1)].click(chat_id, reply_to=reply_to, hide_via=True)
        return m.id if m else None

    async def sticker_search(self, query: str, limit: int = 3) -> list[str]:
        res = await self.client(functions.messages.SearchStickerSetsRequest(q=query, hash=0))
        return [s.set.short_name for s in getattr(res, "sets", [])[:limit]]

    async def block(self, user_id: int, on: bool = True) -> None:
        from telethon.tl.functions.contacts import BlockRequest, UnblockRequest
        ent = await self.client.get_input_entity(user_id)
        await self.client((BlockRequest if on else UnblockRequest)(id=ent))

    async def warm_user(self, user_id: int, groups: list[int]) -> bool:
        """Чтобы написать в личку человеку из группы, Telegram нужен access_hash этого человека — берём из участников группы."""
        try:
            await self.client.get_input_entity(user_id)
            return True
        except (ValueError, TypeError):
            pass
        for g in groups:
            try:
                await self.client.get_participants(g, limit=1000)
                await self.client.get_input_entity(user_id)
                return True
            except Exception as e:
                log.debug("warm_user %s через %s: %s", user_id, g, e)
        return False

    async def contacts(self) -> list[tuple[int, str]]:
        """Контакты персоны в Telegram (без ботов и удалённых)."""
        from telethon.tl.functions.contacts import GetContactsRequest
        res = await self.client(GetContactsRequest(hash=0))
        out = []
        for u in getattr(res, "users", []) or []:
            if u.bot or u.deleted or u.is_self:
                continue
            out.append((u.id, " ".join(x for x in (u.first_name, u.last_name) if x) or (u.username or str(u.id))))
        return out

    async def recording(self, chat_id: int) -> None:
        try:
            await self.client(functions.messages.SetTypingRequest(chat_id, types.SendMessageRecordAudioAction()))
        except Exception:
            pass

    async def send_voice(self, chat_id: int, ogg: bytes, reply_to: int | None = None) -> int | None:
        import io
        self._check_out(chat_id)
        await self._online()
        f = io.BytesIO(ogg)
        f.name = "voice.ogg"
        m = await self.client.send_file(chat_id, f, voice_note=True, reply_to=reply_to)
        return m.id

    async def set_avatar(self, path: str) -> str:
        """Сначала приватность: аву видит ТОЛЬКО владелец — проверяем каждый раз; иначе отказ."""
        owner = await self.client.get_input_entity(self.cfg.owner_id)
        await self.client(functions.account.SetPrivacyRequest(key=types.InputPrivacyKeyProfilePhoto(), rules=[
            types.InputPrivacyValueAllowUsers(users=[owner]), types.InputPrivacyValueDisallowAll()]))
        pr = await self.client(functions.account.GetPrivacyRequest(key=types.InputPrivacyKeyProfilePhoto()))
        kinds = {type(r).__name__ for r in pr.rules}
        if {"PrivacyValueAllowAll", "PrivacyValueAllowContacts"} & kinds or "PrivacyValueDisallowAll" not in kinds:
            return "приватность авы не ограничилась — отказ"
        up = await self.client.upload_file(path)
        await self.client(functions.photos.UploadProfilePhotoRequest(file=up))
        return ""
