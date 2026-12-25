"""Как сообщения выглядят для модели: кто пишет, кому отвечает, что во вложениях (описание, расшифровка)."""
from __future__ import annotations

import json
import re

KIND = {"photo": "фото", "video": "видео", "animation": "гифка", "video_note": "кружок", "voice": "голосовое",
        "sticker": "стикер", "document": "файл", "audio": "аудио"}


def _get(md, key, default=None):
    return md.get(key, default) if isinstance(md, dict) else getattr(md, key, default)


def media_text(media, chat: int | None = None, owner: int | None = None) -> str:
    """Вложения словами: «[гифка: кот падает со стола]», «[голосовое, расшифровка: …]»."""
    if isinstance(media, str):
        try:
            media = json.loads(media)
        except ValueError:
            return ""
    out = []
    for md in media or []:
        kind, meta = _get(md, "kind", ""), _get(md, "meta", {}) or {}
        name = KIND.get(kind, kind)
        if kind in ("voice", "video_note") and meta.get("transcript"):
            extra = f"; видно: {meta['description']}" if meta.get("description") else ""
            out.append(f"[{name}, расшифровка: {meta['transcript']}{extra}]")
        elif kind == "sticker":
            desc = " ".join(x for x in (meta.get("emoji"), meta.get("description")) if x)
            out.append(f"[стикер {desc}]" if desc else "[стикер]")
        elif meta.get("description"):
            # her words from another chat are quoted only to the owner; without `chat` — to nobody. The key was mine_chat
            # before 0.5.5: that mark could name one chat and carry a line of another, so old records are not trusted
            quote = chat is not None and (chat == owner or meta.get("mine_from") == chat)
            mine = " — ⚠ YOUR OWN MESSAGES ARE ON THIS SCREENSHOT" if meta.get("mine") else ""
            mine += f": «{meta['mine']}»" if mine and quote else ""
            out.append(f"[{name}: {meta['description']}{mine}]")
        else:
            out.append(f"[{name}]")
    return " ".join(out)


def short(name: str) -> str:
    """«Макс Петров (@max_example)» → «Макс Петров»: в ленте чата ники только мешают."""
    return re.sub(r"\s*\(@[^)]*\)", "", name or "").strip() or name


def reply_text(db, cfg, chat_id: int, reply_to: int | None) -> str:
    """«(replying to you: «…»)» / «(replying to Petya: «…»)»."""
    if not reply_to:
        return ""
    r = db.conn.execute("SELECT direction, sender_id, text, media FROM messages WHERE chat_id=? AND tg_id=?",
                        (chat_id, reply_to)).fetchone()
    if not r:
        return "(replying to a message above)"
    who = "you" if r["direction"] == "out" else short(cfg.who(r["sender_id"] or 0))
    body = " ".join(((r["text"] or "") + " " + media_text(r["media"], chat_id, cfg.owner_id)).split())[:60]
    return f"(replying to {who}: «{body}»)"


def owner_mark(cfg, chat_id: int, sender_id: int | None, name: str) -> str:
    """В группе владельца подписывают ником из Telegram («Миша»), а в файлах персоны он под другим именем — помечаем,
    что это владелец."""
    if chat_id >= 0 or not sender_id or sender_id != cfg.owner_id:
        return name
    own = cfg.get("owner.name") or ""
    return f"{name} (your owner{' — ' + own if own and own.lower() not in (name or '').lower() else ''})"


AT = re.compile(r"@(\w{3,})")
# для всего, что пишет память персоны по группам (дневник, ночная память, записная книжка, обиды)
NOT_ME = ("In groups, \"she\", \"he\", \"the bot\", \"the AI\" (in any language) often mean someone else's bot or "
          "another person — people talk about their own bots and partners. Write \"me / about me\" only when it is "
          "clearly about you: a reply to your message (\"→ you\"), your name, or words addressed straight to you. "
          "Unclear — write it as in the text (\"X said they connected someone to bots\"), do not take it as yours.")


def _uid_by_username(cfg, uname: str) -> int | None:
    """«@petya99» → id из конфига / выученных имён (там имя вида «Петя (@petya99)»)."""
    tag = "@" + uname.lower()
    for group in ("trusted", "guests"):
        for k, info in (cfg.get(f"people.{group}", {}) or {}).items():
            name = info.get("name", "") if isinstance(info, dict) else str(info)
            if re.search(re.escape(tag) + r"(?!\w)", name.lower()):
                return int(k)
    for k, name in (getattr(cfg, "names", {}) or {}).items():
        if re.search(re.escape(tag) + r"(?!\w)", str(name).lower()):
            return int(k)
    return None


def _is_her(cfg, text: str) -> bool:
    pat = cfg.get("telegram.mentionRegex") or re.escape(cfg.get("persona.name", "") or "")
    return bool(pat) and bool(re.search(pat, text or "", re.I))


def addressee(db, cfg, row, me_id: int | None = None, depth: int = 0) -> str:
    """Группа: кому это сообщение — «you», «Пете», «probably Пете» (догадка) или "" (непонятно / всем).
    Ответ на чьё-то сообщение — тому; ответ на своё — тому же, кому было своё; @ник — тому; имя персоны — персоне;
    без ответа и ника — как у прошлого сообщения того же автора (до 10 мин): люди дописывают мысль тому же."""
    if row["chat_id"] >= 0 or row["direction"] == "out" or depth > 4:
        return ""
    text = row["text"] or ""
    if row["reply_to"]:
        r = db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND tg_id=?", (row["chat_id"], row["reply_to"])).fetchone()
        if r:
            if r["direction"] == "out" or (me_id and r["sender_id"] == me_id):
                return "you"
            if r["sender_id"] != row["sender_id"]:
                return short(cfg.who(r["sender_id"] or 0))
            return addressee(db, cfg, r, me_id, depth + 1)
    for u in AT.findall(text):
        uid = _uid_by_username(cfg, u)
        if uid and uid != row["sender_id"]:
            return "you" if uid == me_id else short(cfg.who(uid))
    if _is_her(cfg, text):
        return "you"
    prev = db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND ts<? AND ts>? ORDER BY ts DESC LIMIT 1",
                           (row["chat_id"], row["ts"], row["ts"] - 600)).fetchone()
    if prev and prev["direction"] == "in" and prev["sender_id"] == row["sender_id"]:
        to = addressee(db, cfg, prev, me_id, depth + 1)
        return to if not to or to.startswith("probably ") else "probably " + to    # догадка, не факт
    return ""


def row_line(db, cfg, row, me: str = "you", me_id: int | None = None) -> str:
    """Строка истории чата из таблицы messages. В группе — ещё «→ кому» (по ответам, @нику, продолжению мысли)."""
    mine = row["direction"] == "out" or (me_id is not None and row["sender_id"] == me_id)
    who = me if mine else owner_mark(cfg, row["chat_id"], row["sender_id"], short(cfg.who(row["sender_id"] or 0)))
    to = "" if mine else addressee(db, cfg, row, me_id)
    rep = reply_text(db, cfg, row["chat_id"], row["reply_to"])
    body = " ".join(((row["text"] or "") + " " + media_text(row["media"], row["chat_id"], cfg.owner_id)).split())
    return f"{who}{' → ' + to if to else ''}{' ' + rep if rep else ''}: {body[:400]}"
