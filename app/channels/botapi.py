"""Тонкий клиент Telegram Bot API на aiohttp (без сторонних библиотек): вызовы, загрузка файлов, скачивание.

Общий для канала «чат-бот» (app/channels/bot.py) и пульта в боте «мозг» (core/debug/panel.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import aiohttp

log = logging.getLogger("botapi")

DEFAULT_BASE = "https://api.telegram.org"


class BotApiError(RuntimeError):
    pass


class Api:
    """await api("sendMessage", chat_id=…, text=…) → весь ответ {"ok":…, "result":…} (не бросает).
    await api.call(...) → только result (бросает BotApiError)."""

    def __init__(self, token: str, base: str | None = None):
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.url = f"{self.base}/bot{token}/"
        self.file_url = f"{self.base}/file/bot{token}/"
        self.s: aiohttp.ClientSession | None = None

    def _session(self) -> aiohttp.ClientSession:
        if self.s is None or self.s.closed:
            self.s = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        return self.s

    async def close(self) -> None:
        if self.s and not self.s.closed:
            await self.s.close()

    async def __call__(self, method: str, **params) -> dict:
        params = {k: v for k, v in params.items() if v is not None}
        for attempt in range(3):
            try:
                async with self._session().post(self.url + method, json=params) as r:
                    data = await r.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as e:
                if attempt == 2:
                    return {"ok": False, "description": f"сеть: {e}"}
                await asyncio.sleep(1 + attempt)
                continue
            retry = (data.get("parameters") or {}).get("retry_after")
            if not data.get("ok") and retry and attempt < 2:   # 429: Telegram просит подождать
                await asyncio.sleep(min(float(retry), 30))
                continue
            return data
        return {"ok": False, "description": "не вышло"}

    async def call(self, method: str, **params):
        r = await self(method, **params)
        if not r.get("ok"):
            raise BotApiError(f"{method}: {r.get('description')}")
        return r.get("result")

    async def upload(self, method: str, field: str, file: str | bytes, filename: str | None = None, **params):
        """multipart: sendPhoto/sendVoice/sendDocument… с локальным файлом или байтами."""
        form = aiohttp.FormData()
        for k, v in params.items():
            if v is None:
                continue
            form.add_field(k, v if isinstance(v, str) else json.dumps(v) if isinstance(v, (dict, list)) else str(v))
        if isinstance(file, (bytes, bytearray)):
            form.add_field(field, bytes(file), filename=filename or field)
        else:
            form.add_field(field, open(file, "rb"), filename=filename or Path(file).name)
        async with self._session().post(self.url + method, data=form) as r:
            data = await r.json(content_type=None)
        if not data.get("ok"):
            raise BotApiError(f"{method}: {data.get('description')}")
        return data.get("result")

    async def download(self, file_id: str, dest: str | Path | None = None, max_mb: float = 20) -> bytes | str | None:
        """Скачать файл по file_id: в dest (вернёт путь) или в память (вернёт байты). Bot API отдаёт до 20 МБ."""
        info = await self.call("getFile", file_id=file_id)
        if info.get("file_size") and info["file_size"] > max_mb * 1024 * 1024:
            return None
        async with self._session().get(self.file_url + info["file_path"]) as r:
            if r.status != 200:
                raise BotApiError(f"download: HTTP {r.status}")
            data = await r.read()
        if dest is None:
            return data
        p = Path(dest)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)
