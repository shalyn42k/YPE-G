"""Вход в Telegram-аккаунт персонажа (один раз).

  python -m tools.tg_login send-code +79990000000
  python -m tools.tg_login sign-in 12345 [пароль-2FA]
  python -m tools.tg_login status

Сессия пишется в telegram.session из конфига. ⚠️ Не запускать, пока работает движок на этой же сессии.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from app.config import Config


def api_creds() -> tuple[int, str]:
    """TG_API_ID / TG_API_HASH из окружения; нет или кривые — понятная остановка."""
    api_id, api_hash = os.environ.get("TG_API_ID", "").strip(), os.environ.get("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        raise SystemExit("нет TG_API_ID / TG_API_HASH: возьми их на my.telegram.org (API development tools) и положи в .env")
    if not api_id.isdigit():
        raise SystemExit(f"TG_API_ID должен быть числом, а сейчас {api_id!r}")
    return int(api_id), api_hash


async def main():
    api_id, api_hash = api_creds()   # сначала ключи: без них дальше смысла нет
    cfg = Config.load()
    sess = Path(cfg.get("telegram.session"))
    pending = sess.with_suffix(".pending.json")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    saved = sess.read_text().strip() if sess.exists() else (json.loads(pending.read_text())["session"] if pending.exists() else "")
    client = TelegramClient(StringSession(saved), api_id, api_hash)
    await client.connect()
    if cmd == "send-code":
        phone = sys.argv[2]
        r = await client.send_code_request(phone)
        pending.write_text(json.dumps({"phone": phone, "hash": r.phone_code_hash, "session": client.session.save()}))
        print("код отправлен")
    elif cmd == "sign-in":
        p = json.loads(pending.read_text())
        try:
            await client.sign_in(p["phone"], sys.argv[2], phone_code_hash=p["hash"])
        except SessionPasswordNeededError:
            await client.sign_in(password=sys.argv[3])
        sess.parent.mkdir(parents=True, exist_ok=True)
        sess.write_text(client.session.save())
        os.chmod(sess, 0o600)
        pending.unlink(missing_ok=True)
        me = await client.get_me()
        print(f"вошла: {me.first_name} id {me.id}")
    else:
        print("авторизована" if await client.is_user_authorized() else "не авторизована")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
