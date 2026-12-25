"""Зрение: каждое фото, скриншот, гифку, видео, кружок персона «рассматривает» сразу, как пришло.

Описание (что на нём, весь текст дословно, в чём шутка) сохраняется вместе с сообщением — поэтому и в разговоре,
и в истории группы, и через неделю персона знает, что там было. Гифки/видео — 3 кадра (нужен ffmpeg).
Конфиг vision: {"seeAll": true, "maxPerDay": 400, "maxVideoMB": 25, "selfCheck": true}. Каналы-рассылки не смотрит
(там — коллекция мемов).

Самопроверка (selfCheck): вскоре после запуска модели зрения дают картинку со случайным числом. Прочла — всё хорошо;
не прочла — персона перестаёт «рассматривать» картинки (иначе модель, которая их не видит, уверенно выдумывает, что
там), в лог и «мозг» — предупреждение, в «как персона сейчас» — строка. Результат запоминается для цепочки моделей
(models.vision → chat, fallback): повтор только после смены моделей. Сеть или ключ упали — не приговор, проверит позже.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import random
import re
import struct
import subprocess
import tempfile
import time
import zlib
from pathlib import Path

from app.llm.base import ChatRequest, LLMError
from app.skills import every, hook
from core.debug import thoughts
from core.debug.i18n import brain_lang
from core.life import state as S

log = logging.getLogger("vision")
# описание хранится в базе («[фото: …]») и по нему ищут русскими основами — его язык пока формат данных, не чата
SEE = ("You are the eyes of a person who was sent this in Telegram. Describe it in Russian, 1–4 sentences, no intro: "
       "what is in the image (who, what they do, setting, emotion); ALL text on it verbatim (a chat or post screenshot — "
       "who writes what); if it is a chat screenshot — start with the words «Скриншот переписки», say whose chat it is "
       "(name in the header) and copy the messages verbatim with who writes them. Several frames are one video/gif: "
       "describe what happens. People in chats mostly send memes and jokes: circled things, arrows, captions, \"find the "
       "odd one\", a strange detail — that points to the joke, it is not a ghost or a riddle. If you recognise a format "
       "or a reference (a known meme, a captioned template) — name it. The last line ALWAYS: «Шутка: <what the joke is, "
       "one sentence>», or «Шутка: нет» (a normal photo), or «Шутка: ?» — if it is clearly a joke but unclear which "
       "(do not invent an explanation).")
SEE_EN = ("\nAfter the description, on a new line: «EN: » and the same in one short sentence in English "
          "(for the owner's log; do not copy the text from the picture there).")
IMG = {".jpg", ".jpeg", ".png", ".webp"}


def duration(path: str) -> float:
    """Длина видео в секундах из «Duration: 00:00:03.20» в выводе ffmpeg -i (ffprobe в образе нет); не вышло — 0."""
    try:
        err = subprocess.run(["ffmpeg", "-hide_banner", "-i", path], capture_output=True, text=True, timeout=20).stderr
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0


def frames(path: str, kind: str) -> list[tuple[bytes, str]]:
    p = Path(path)
    if not p.is_file():
        return []
    if kind == "photo" or p.suffix.lower() in IMG:
        mime = {".png": "image/png", ".webp": "image/webp"}.get(p.suffix.lower(), "image/jpeg")
        return [(p.read_bytes(), mime)]
    dur = duration(path)
    times = [0.0] if dur < 1.5 else [dur * 0.15, dur * 0.5, dur * 0.85]
    out = []
    with tempfile.TemporaryDirectory() as d:
        for i, t in enumerate(times):
            f = f"{d}/{i}.jpg"
            try:
                subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                                "-vf", "scale=640:-2", "-q:v", "5", f], timeout=30, check=True)
                out.append((Path(f).read_bytes(), "image/jpeg"))
            except (OSError, subprocess.SubprocessError):
                pass
    return out


def split_en(text: str) -> tuple[str, str]:
    """Ответ зрения → (описание по-русски, строка по-английски для «мозга» или "")."""
    m = re.search(r"(?:^|\n)\s*EN:\s*(.+)\s*$", text or "", re.S)
    if not m:
        return " ".join((text or "").split())[:700], ""
    return " ".join(text[:m.start()].split())[:700], " ".join(m.group(1).split())[:300]


async def describe(ctx, imgs: list[tuple[bytes, str]], kind: str, caption: str = "", en: bool = False) -> str | tuple[str, str]:
    """Описание по-русски (по нему работают поиск, галерея, скрины). en — ещё и строка по-английски: вернёт (ru, en)."""
    content = [{"type": "text", "text": ({"photo": "Photo/screenshot.", "animation": "Frames from a gif.",
                                          "video_note": "Frames from a video note.",
                                          "video": "Frames from a video."}.get(kind, "Image.")
                                         + (f" Its caption: «{caption}»" if caption else ""))}]
    content += [{"type": "image_url", "image_url": {"url": f"data:{m};base64,{base64.b64encode(b).decode()}"}} for b, m in imgs]
    r = await ctx.engine.llm.chat(ChatRequest(system=SEE + (SEE_EN if en else ""), max_tokens=4000,
                                              messages=[{"role": "user", "content": content}]), role="vision")
    if en:
        return split_en(r.text or "")
    return " ".join((r.text or "").split())[:700]


def _norm(t: str) -> str:
    return " ".join(re.sub(r"[^\wё ]+", " ", (t or "").lower().replace("ё", "е")).split())


def _loose(t: str) -> str:
    """Для сравнения с распознанным текстом: OCR путает l/I (AIvanka ↔ Alvanka)."""
    return _norm(t).replace("l", "i")


def mine_hit(ctx, desc: str) -> tuple[str, int | None]:
    """Есть ли на скрине собственные сообщения персоны (за 2 недели, из любого чата) — вернуть одно для цитаты и из
    какого чата они (чаще всего встречается среди совпавших) — чтобы знала, чья это переписка.
    Достаточно двух её фраз; или одной, если на скрине видно имя того, кому персона это писала (шапка чата), или
    фраза длинная."""
    d = _loose(desc)
    if not d:
        return "", None
    words = set(d.split())
    acc = _loose(ctx.cfg.get("telegram.accountName") or "")
    rows = ctx.db.conn.execute("SELECT chat_id, text FROM messages WHERE direction='out' AND ts>? AND text NOT LIKE '[%' "
                               "ORDER BY ts DESC LIMIT 600", (time.time() - 14 * 86400,)).fetchall()
    hits, chats, sure = [], [], False
    for chat, t in rows:
        n = _loose(t)
        w = n.split()
        if len(w) >= 3 and (n in d or (len(w) >= 4 and sum(x in words for x in w) / len(w) >= 0.85)):
            hits.append(t)
            chats.append(chat)
            peer = [x for x in _loose(ctx.cfg.who(chat)).split() if len(x) >= 4]
            sure = sure or len(w) >= 5 or any(x in d for x in peer)
    if len(hits) >= 2 or (hits and (sure or (acc and acc in d))):
        # the chat first, then the quote from that chat only: a line of another chat would get its mark and leak.
        # A tie goes to the chat of the newest line.
        where = max(chats, key=chats.count)
        return " ".join(hits[chats.index(where)].split())[:120], where
    return "", None


@hook("notes", order=7, guest=True)
def screenshot_of_me(ctx, topic):
    """Кинули скрин переписки самой персоны — неприятно, как любому человеку. И персона должна понимать, ЧЬЯ это
    переписка и что подпись к скрину («че она сама с собой общается») — про неё."""
    shot = next(((m, md) for m in ctx.batch for md in m.media if md.meta.get("mine")), None)
    if not shot:
        return None
    m, md = shot
    where = md.meta.get("mine_from")
    hidden = ctx.is_foreign_chat and where != ctx.chat_id        # whose chat it is and her words there stay there
    if hidden:
        chat = "from another chat of yours"
    elif where == ctx.chat_id:
        chat = "from this same chat"
    elif where and where < 0:
        chat = f"from the group «{ctx.cfg.who(where)}»"
    elif where == ctx.cfg.owner_id:
        chat = f"your private chat with {S.owner_name(ctx)}"
    elif where:
        chat = f"your private chat with {ctx.cfg.who(where)}"
    else:
        chat = "your chat"
    sender = "" if not ctx.is_group else f" {ctx.cfg.who(m.sender_id)} sent it, and everyone in the group sees it."
    cap = (f" Screenshot caption: «{' '.join(m.text.split())[:150]}» — it is about YOU and your messages there."
           if (m.text or "").strip() else "")
    return ("[Someone sent you a SCREENSHOT OF YOUR chat: " + chat + " — it shows YOUR messages"
            + ("" if hidden else " (for example «" + md.meta["mine"] + "»)") + "." + sender + cap +
            " You know what was there — answer to the point of what was said about it, not past it. You may be stung "
            "that they screenshot you (like anyone), you may laugh at yourself if it really came out funny — in your own "
            "words, one or two lines. Do not repeat the same complaint if you already said it in this conversation.]")


@hook("incoming", order=6)
async def see(ctx, msg):
    v = ctx.cfg.get("vision") or {}
    if msg.is_channel or not v.get("seeAll", True) or blind(ctx):
        return None
    from core.chat.memes import source_chats
    if msg.chat_id in source_chats(ctx):
        return None   # мем-чат: картинки описывает коллекция
    for md in msg.media:
        if md.kind not in ("photo", "video", "animation", "video_note", "document"):
            continue
        if md.kind == "document" and not (md.path and Path(md.path).suffix.lower() in IMG):
            continue
        used = ctx.db.get("vision:day", {}) or {}
        today = time.strftime("%Y-%m-%d")
        if used.get("day") != today:
            used = {"day": today, "n": 0}
        if used["n"] >= v.get("maxPerDay", 400):
            return None
        path = md.path
        if not path:
            path, _ = await ctx.channel.fetch_media(msg.chat_id, msg.msg_id, v.get("maxVideoMB", 25))
        if not path:
            continue
        imgs = await asyncio.get_running_loop().run_in_executor(None, frames, path, md.kind)
        if not imgs:
            continue
        try:
            if brain_lang(ctx) == "en":            # «мозг» на английском — заодно строка для карточки хода
                md.meta["description"], en = await describe(ctx, imgs, md.kind, msg.text or "", en=True)
                if en:
                    md.meta["description_en"] = en
            else:
                md.meta["description"] = await describe(ctx, imgs, md.kind, msg.text or "")
        except LLMError as e:
            log.warning("не разглядела %s: %s", msg.msg_id, e)
            continue
        if md.kind in ("photo", "document"):
            hit, where = mine_hit(ctx, md.meta["description"])
            if hit:
                md.meta["mine"] = hit
                md.meta["mine_from"] = where
        used["n"] += 1
        ctx.db.set("vision:day", used)
    return None


# --- самопроверка: видит ли модель картинки ------------------------------------------------
DIGITS = {   # цифры 3×5: строка — ряд пикселей
    "0": ("111", "101", "101", "101", "111"), "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"), "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"), "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"), "7": ("111", "001", "010", "010", "010"),
    "8": ("111", "101", "111", "101", "111"), "9": ("111", "101", "111", "001", "111"),
}
CHECK_Q = "What number is written in the picture? Answer with the digits only."
# ошибка провайдера «картинки не поддерживаются» (OpenRouter: «No endpoints found that support image input»)
NO_IMAGES = re.compile(r"support(s|ed)? (image|vision|multimodal)|image input|image_url|does not support images?"
                       r"|vision is not supported|not a (vision|multimodal) model", re.I)


def number_card(number: str, scale: int = 14) -> bytes:
    """PNG: чёрные цифры на белом, без Pillow (zlib + struct)."""
    cols = []
    for i, d in enumerate(number):
        if i:
            cols.append("0" * 5)                           # промежуток между цифрами
        for c in range(3):
            cols.append("".join(DIGITS[d][r][c] for r in range(5)))
    pad = 2
    w_cells, h_cells = len(cols) + pad * 2, 5 + pad * 2
    rows = []
    for y in range(h_cells * scale):
        cy = y // scale - pad
        line = bytearray()
        for x in range(w_cells * scale):
            cx = x // scale - pad
            on = 0 <= cy < 5 and 0 <= cx < len(cols) and cols[cx][cy] == "1"
            line.append(0 if on else 255)
        rows.append(b"\0" + bytes(line))
    w, h = w_cells * scale, h_cells * scale

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def _chain(ctx) -> str:
    return " → ".join(ctx.engine.llm.refs("vision"))


def blind(ctx) -> bool:
    """Самопроверка показала: модели зрения картинок не видят (для текущей цепочки моделей)."""
    st = ctx.db.get("vision:check") or {}
    return st.get("ok") is False and st.get("chain") == _chain(ctx)


async def self_check(ctx) -> bool | None:
    """Картинка со случайным числом → модель зрения. True — прочла, False — нет, None — не дошли (сеть, ключ)."""
    number = str(random.randint(1000, 9999))
    content = [{"type": "text", "text": CHECK_Q},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(number_card(number)).decode()}}]
    try:
        r = await ctx.engine.llm.chat(ChatRequest(system="", messages=[{"role": "user", "content": content}],
                                                  max_tokens=200), role="vision")
    except LLMError as e:
        if NO_IMAGES.search(str(e)):                       # «модель не принимает картинки» — это и есть ответ
            return False
        log.info("самопроверка зрения не дошла до модели: %s", e)
        return None
    return number in re.sub(r"\D", "", r.text or "")


@every("1h")
async def vision_selfcheck(ctx):
    if not (ctx.cfg.get("vision") or {}).get("selfCheck", True):
        return
    chain = _chain(ctx)
    if (ctx.db.get("vision:check") or {}).get("chain") == chain:
        return                                             # эти модели уже проверены
    ok = await self_check(ctx)
    if ok is None:
        return                                             # не приговор — через час ещё раз
    ctx.db.set("vision:check", {"chain": chain, "ok": ok, "at": time.time()})
    if ok:
        log.info("зрение: %s видит картинки", chain)
        return
    msg = (f"зрение: {chain} не прочла число на картинке — картинки не рассматриваю, чтобы не выдумывать. "
           "Поставь в models.vision модель, которая видит картинки")
    log.warning(msg)
    thoughts.post(ctx, "👁 " + msg)


@hook("status", order=90)
def vision_status(ctx):
    return ("👁 vision", "⚠️ can't see pictures — set models.vision") if blind(ctx) else None
