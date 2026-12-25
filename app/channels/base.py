"""Интерфейс канала. Telegram-юзербот, Telegram-бот, консоль для тестов — одинаково для движка."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Protocol


# виды вложений, которые создают каналы (тест сверяет каналы с этим списком); по ним же timeline узнаёт «[photo]»
MEDIA_KINDS = ("photo", "video", "voice", "video_note", "sticker", "document", "audio", "animation")


@dataclass
class Media:
    kind: str                 # один из MEDIA_KINDS
    path: str | None = None   # локальный файл (уже скачан)
    mime: str | None = None
    caption: str | None = None
    meta: dict = field(default_factory=dict)   # например emoji/pack у стикера, расшифровка голосового


@dataclass
class Incoming:
    chat_id: int
    sender_id: int
    text: str
    msg_id: int | None = None
    ts: float = field(default_factory=time.time)
    media: list[Media] = field(default_factory=list)
    reply_to: int | None = None
    sender_name: str = ""
    is_group: bool = False
    mentioned: bool = False   # в группе: обратились по имени или ответили на сообщение персоны
    chat_name: str = ""       # название группы
    is_channel: bool = False  # пост в канале-рассылке: только читает


OnMessage = Callable[[Incoming], Awaitable[None]]
# персону добавили в чат / зашла по ссылке: (chat_id, название, "группа"|"канал", последние сообщения)


class Channel(Protocol):
    name: str

    async def start(self, on_message: OnMessage) -> None: ...
    async def stop(self) -> None: ...
    async def send_text(self, chat_id: int, text: str, reply_to: int | None = None) -> int | None: ...
    async def typing(self, chat_id: int, on: bool = True) -> None: ...
    async def react(self, chat_id: int, msg_id: int, emoji: str) -> bool: ...
    async def send_file(self, chat_id: int, path: str, kind: str = "photo", caption: str | None = None,
                        reply_to: int | None = None, what: str = "photo") -> int | None:
        """what="meme" — a meme of the collection. Anything else goes to the owner's private chat only
        (PermissionError), so a forgotten what closes, not opens."""
        ...
    async def mark_read(self, chat_id: int, msg_id: int | None = None) -> None: ...
    async def is_typing(self, chat_id: int) -> bool: ...
    def typing_since(self, chat_id: int) -> float | None: ...     # начало текущей серии «печатает» (или None)
    def online_since(self, user_id: int) -> float | None: ...     # с какого момента «в сети» (или None)
    async def send_sticker(self, chat_id: int, pack: str, index: int, reply_to: int | None = None) -> int | None: ...
    async def sticker_set(self, name: str) -> dict: ...           # {"title", "stickers": [{"emoji"}]}
    async def sticker_image(self, pack: str, index: int) -> tuple[bytes, str] | None: ...  # (данные, mime) для описания
    async def fetch_media(self, chat_id: int, msg_id: int, max_mb: float = 20) -> tuple[str | None, str | None]: ...
    async def join(self, link: str) -> tuple[int, str] | None: ...   # зайти по ссылке-приглашению / @username канала
    async def forward(self, chat_id: int, msg_id: int, from_chat: int | None = None,
                      what: str = "photo") -> int | None: ...   # what — as in send_file

    async def contacts(self) -> list[tuple[int, str]]: ...

    async def block(self, user_id: int, on: bool = True) -> None: ...

    async def gif_search(self, query: str, limit: int = 4) -> list[bytes | None]:
        """Поиск гифок (Telegram @gif): превью-кадры первых limit штук (для выбора глазами)."""

    async def gif_send(self, chat_id: int, query: str, index: int, reply_to: int | None = None) -> int | None: ...

    async def sticker_search(self, query: str, limit: int = 3) -> list[str]:
        """Публичные стикерпаки по слову: короткие имена."""
    async def send_voice(self, chat_id: int, ogg: bytes, reply_to: int | None = None) -> int | None: ...
    async def recording(self, chat_id: int) -> None: ...          # «записывает голосовое»
    async def action(self, chat_id: int, kind: str) -> None: ...  # статус: typing / record_voice / upload_photo / choose_sticker…
    async def set_avatar(self, path: str) -> str: ...             # "" — ок, иначе причина отказа
