"""Консольный канал для проверки без Telegram.

    docker compose run --rm ypeg python -m app.main --console

Пишешь строку — это сообщение от владельца. Команды:
  /as <id> текст   — написать от другого человека (проверка гостей и вайтлиста)
  /group <id> текст — сообщение в группе
  /quit
"""
from __future__ import annotations

import asyncio
import itertools
import os
import sys
import time

from .base import Incoming, OnMessage


class ConsoleChannel:
    name = "console"

    def __init__(self, owner_id: int, out=None):
        self.owner_id = owner_id
        self.out = out or sys.stdout
        self._ids = itertools.count(1)
        self._task: asyncio.Task | None = None
        self.sent: list[tuple[int, str]] = []   # для тестов
        self.files: list[tuple[int, str, str]] = []
        self.on_status = None                    # ставит движок: «прочитала» — в журнал, как в Telegram

    def _print(self, s: str) -> None:
        print(s, file=self.out, flush=True)

    async def start(self, on_message: OnMessage) -> None:
        self._task = asyncio.create_task(self._loop(on_message))

    async def _loop(self, on_message: OnMessage) -> None:
        loop = asyncio.get_running_loop()
        self._print("консоль: пиши сообщения, /as <id> текст, /group <id> текст, /quit")
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line or line.strip() == "/quit":
                if not line:   # конец ввода из пайпа — дать ходам доиграть
                    await asyncio.sleep(float(os.environ.get("CONSOLE_GRACE", "25")))
                self._print("пока")
                loop.stop()
                return
            line = line.rstrip("\n")
            if not line.strip():
                continue
            chat, sender, group = self.owner_id, self.owner_id, False
            if line.startswith("/as "):
                _, uid, line = (line.split(" ", 2) + [""])[:3]
                chat = sender = int(uid)
            elif line.startswith("/group "):
                _, gid, line = (line.split(" ", 2) + [""])[:3]
                chat, group = int(gid), True
            await on_message(Incoming(chat_id=chat, sender_id=sender, text=line, msg_id=next(self._ids),
                                      ts=time.time(), is_group=group, sender_name=str(sender)))

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def send_text(self, chat_id: int, text: str, reply_to: int | None = None) -> int | None:
        mid = next(self._ids)
        self.sent.append((chat_id, text))
        quote = f" ↩{reply_to}" if reply_to else ""
        self._print(f"  [{chat_id}]{quote} 💬 {text}")
        return mid

    async def typing(self, chat_id: int, on: bool = True) -> None:
        pass

    async def react(self, chat_id: int, msg_id: int, emoji: str) -> bool:
        self._print(f"  [{chat_id}] реакция {emoji} на #{msg_id}")
        return True

    def _check_photo(self, chat_id: int, what: str) -> None:
        # the same lock as in telegram.py, so that tests and the console see it
        if what != "meme" and chat_id != self.owner_id:
            raise PermissionError("фото — только в личку владельца")

    async def send_file(self, chat_id, path, kind="photo", caption=None, reply_to=None, what="photo"):
        self._check_photo(chat_id, what)
        mid = next(self._ids)
        self.files.append((chat_id, path, kind))
        self._print(f"  [{chat_id}] 📎 {kind}: {path} {caption or ''}")
        return mid

    async def mark_read(self, chat_id: int, msg_id: int | None = None) -> None:
        if self.on_status:
            self.on_status("read", chat_id, msg=msg_id)

    async def is_typing(self, chat_id: int) -> bool:
        return False

    def typing_since(self, chat_id: int):
        return None

    def online_since(self, user_id: int):
        return None

    on_joined = None

    async def join(self, link):
        return None

    async def fetch_media(self, chat_id, msg_id, max_mb=20):
        return None, None

    async def send_sticker(self, chat_id, pack, index, reply_to=None):
        self._print(f"  [{chat_id}] 🧸 стикер {pack}#{index}")
        return next(self._ids)

    async def sticker_set(self, name):
        return {"title": name, "stickers": []}

    async def sticker_image(self, pack, index):
        return None

    async def gif_search(self, query, limit=4):
        self.gif_queries = getattr(self, "gif_queries", []) + [query]
        return [b"thumb"] * limit

    async def gif_send(self, chat_id, query, index, reply_to=None):
        self.gifs = getattr(self, "gifs", []) + [(chat_id, query, index)]
        self._print(f"  [{chat_id}] 🎞 гифка «{query}» #{index}")
        return next(self._ids)

    async def sticker_search(self, query, limit=3):
        return list(getattr(self, "found_packs", []))[:limit]

    async def block(self, user_id, on=True):
        self.blocked = getattr(self, "blocked", set())
        (self.blocked.add if on else self.blocked.discard)(user_id)

    async def contacts(self):
        return list(getattr(self, "contact_list", []))

    async def forward(self, chat_id, msg_id, from_chat=None, what="photo"):
        self._check_photo(chat_id, what)
        self.forwards = getattr(self, "forwards", []) + [(chat_id, from_chat, msg_id)]
        self._print(f"  [{chat_id}] ↪ forwarded #{msg_id}" + (f" из {from_chat}" if from_chat else ""))
        return next(self._ids)

    async def send_voice(self, chat_id, ogg, reply_to=None):
        self._print(f"  [{chat_id}] 🎤 голосовое {len(ogg)} байт")
        return next(self._ids)

    async def recording(self, chat_id):
        pass

    async def set_avatar(self, path):
        self._print(f"  ава → {path}")
        return ""
