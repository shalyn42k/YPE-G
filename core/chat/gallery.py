"""Галерея (фото персоны и то, что присылал владелец), смена авы, возврат к своему старому сообщению.
Каталог — state["gallery"] = {"items": [{id, file, ext, size, kind: me|other, description, added, lastSent, private?}]}.
private: true — фото только для владельца (в его личку), другим и в группы не уходит и не предлагается.
flirt: true — ещё уже: только владельцу и только когда вы флиртуете (в последних сообщениях флирт, стадия отношений ≥ 2).
Файлы — paths.gallery. Фото/видео — только в личку владельца (проверяет и канал); в любом другом чате — только мемы."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import random
import re
import shutil
import time
from pathlib import Path
from typing import Annotated, Literal

from app.text import strip_tags
from app.persona import runtime_dir
from app.skills import hook, tool
from core.life import state as S

log = logging.getLogger("gallery")

STOP = {"фото", "фотка", "фотку", "видео", "меня", "себя", "мой", "моё", "моя", "мои", "тикток", "селфи", "флирт",
        "флиртовое", "перед", "для", "тебя", "него", "свое", "своё", "какое", "нибудь", "что"}
NOT_FOR_GUESTS = "Not with this person — this is only for the owner. Just answer in text."
ONLY_MEMES = ("Only memes go to this person: your own photos and pictures are not sent to them — NOTHING was sent. "
              "Do not say you sent it and do not promise one: answer in words.")
PHOTOS_CLOSED = "your own photos are not sent to this person — do not promise them"     # the fact of a foreign chat


NOT_PHOTO = re.compile(r"\bmii\b|аватар|avatar|\bpfp\b|мультяш|cartoon|рисун|drawing|sticker|стикер|аниме-верс", re.I)


def gal(ctx) -> dict:
    return ctx.db.get("gallery", {"items": []}) or {"items": []}


def _gdir(ctx) -> Path:
    return Path(ctx.cfg.get("paths.gallery") or runtime_dir(ctx.cfg) / "gallery")


def _stems(q: str, stop=STOP) -> list[str]:
    return [w[:max(4, len(w) - 2)] for w in re.split(r"[^а-яёa-z0-9]+", (q or "").lower()) if len(w) > 2 and w not in stop]


def _best(pool, words):
    score = lambda i: sum(w in (i["description"] + " " + Path(i["file"]).stem).lower() for w in words)
    best = max(map(score, pool), default=0)
    return best, [i for i in pool if score(i) == best]


def _chat_media(ctx) -> set[Path]:
    """Files attached to messages of this chat: this batch and the last 50 stored messages."""
    out = {Path(m.path).resolve() for i in ctx.batch for m in (i.media or []) if m.path}
    for (raw,) in ctx.db.conn.execute("SELECT media FROM messages WHERE chat_id=? AND media IS NOT NULL "
                                      "ORDER BY id DESC LIMIT 50", (ctx.chat_id,)):
        try:
            items = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for it in items if isinstance(items, list) else [items]:
            if isinstance(it, dict) and it.get("path"):
                out.add(Path(it["path"]).resolve())
    return {f for f in out if f.is_file()}


@tool(access="guest")
async def media_save(ctx, path: Annotated[str, "path to the file from an incoming message attachment"],
                     kind: Annotated[Literal["me", "other", "meme", "pic"],
                                     "me — you are in the photo; other — the owner's personal; meme — a meme/funny; pic — just a cool picture/video"],
                     description: Annotated[str, "what is in the photo/video, 3–12 words"] = "") -> str:
    """Save a photo/video/gif for yourself. meme and pic go to your collection (described automatically): later memes
    can be sent to others (never one that somebody sent you privately), pictures only to the owner. me and other — only
    from the chat with the owner. Call it silently."""
    if kind in ("me", "other") and (ctx.is_group or ctx.tier not in ("owner", "trusted")):
        return "Only memes and pictures here (kind meme / pic)."
    media_root = (runtime_dir(ctx.cfg) / "media").resolve()
    # only this chat's own attachments: otherwise a guest could pull a file of another chat (the owner's private photo)
    # into the collection by a piece of its name; the owner in private keeps the search over all incoming media
    mine = None if (ctx.is_owner and not ctx.is_group) else _chat_media(ctx)
    p, name = Path(path), Path(path).name
    src = p.resolve() if p.is_absolute() and p.resolve().is_file() and media_root in p.resolve().parents else None
    if src and mine is not None and src not in mine:
        src = None
    if not src and name:
        pool = sorted(mine) if mine is not None else sorted(f for f in media_root.rglob("*") if f.is_file())
        stem = name.split(".")[0]
        src = next((f for f in pool if f.name == name), None) or next((f for f in pool if stem and stem in f.name), None)
    if not src:
        return "File not found — no matter, just answer, do not try again."
    if kind in ("meme", "pic"):
        from core.chat import memes
        last = ctx.last
        _, res = memes.add_pic(ctx, str(src), caption=last.text if last else "", source_chat=ctx.chat_id,
                               source_msg=last.msg_id if last else None, description=description, is_meme=kind == "meme")
        return res
    g = gal(ctx)
    size, ext = src.stat().st_size, src.suffix.lower()
    if any(i["size"] == size and i["ext"] == ext for i in g["items"]):
        return "Already in the gallery"
    _gdir(ctx).mkdir(parents=True, exist_ok=True)
    gid = "g" + format(int(time.time() * 1000), "x")
    dst = _gdir(ctx) / f"{gid}{ext}"
    shutil.copy2(src, dst)
    g["items"].append({"id": gid, "file": str(dst), "ext": ext, "size": size, "kind": kind,
                       "description": description[:200], "added": dt.datetime.now().isoformat(), "lastSent": None})
    ctx.db.set("gallery", g)
    return f"Saved ({gid})"


@tool(access="guest")
async def media_send(ctx, kind: Annotated[Literal["me", "other", "meme", "pic", ""],
                                          "me — your photo; other — the owner's/personal (only to them); meme — a meme from the collection; pic — a picture from the collection"] = "",
                     query: Annotated[str, "what exactly you want to show, in your own words (me with tea, my outfit)"] = "",
                     id: Annotated[str, "id from the gallery"] = "",
                     caption: Annotated[str, "usually empty. A caption only if it is about what is IN the photo; say the rest in a separate message"] = "",
                     list: Annotated[bool, "only show the gallery"] = False) -> str:
    """Send a photo/video from your gallery. If nothing matches the query, nothing is sent and you will be told.
    Without query — a random fitting one by kind. Without parameters — shows the last 15 you can send now; an older
    one — find it with query.
    A photo of yourself (me) — only if it matches what you just said about yourself: where you are, what you are doing,
    what you are wearing (said "I'm at the shop" — do not send a photo from bed). And not instead of answering their
    question. The same photo to this chat — at most once a day (unless they asked for exactly that one: then by id).
    Memes — to others too, except what somebody sent you privately. Your photos, pictures and what the owner sent you —
    only in the owner's private chat: anywhere else only kind meme works.
    A meme id is the number from a hint or the list (list with kind meme)."""
    return await send_media(ctx, kind, query, id, caption, list)


LIST_MAX = 15        # строк в списке галереи: длинный список лёг бы в историю и в каждый ход
LIST_DESC = 90


def _short(text: str) -> str:
    return text if len(text) <= LIST_DESC else text[:LIST_DESC - 1].rstrip() + "…"


async def send_media(ctx, kind: str = "", query: str = "", id: str = "", caption: str = "", list: bool = False, *,
                     fresh: bool = False) -> str:
    """Тело media_send. fresh — только для кадра, который персона сама что-то минуту назад сняла в этом чате
    (зовёт gallery_send, модели параметра не видно): в личке владельца не перепроверять флирт и слать сразу, а не в
    очередь after_text хода. Доступ гостю и в группе от fresh не меняется."""
    if ctx.is_foreign_chat and kind != "meme":        # first of all: no list, no search, no status
        return ONLY_MEMES
    if kind in ("meme", "pic"):
        from core.chat import memes
        if list:
            return memes.list_pics(ctx, kind == "meme")
        return await memes.send_pic(ctx, query, kind == "meme", int(id) if str(id).isdigit() else 0, caption)
    g = gal(ctx)
    if kind in ("me", "") and (ctx.report.get("photogen") or ctx.report.get("photogen_pending")) and not list:
        return "A new photo of yourself is already going out in this reply — a second one was NOT sent. One photo at a time."
    if not g["items"]:
        return "The gallery is empty. Save photos with media_save."
    fresh_own = fresh and ctx.is_owner                        # свой свежий кадр; сюда доходит только личка владельца
    if list or not (kind or query or id):
        shown = [i for i in g["items"] if os.path.exists(i["file"]) and (not i.get("flirt") or fresh_own or flirt_open(ctx))
                 and (not kind or i["kind"] == kind)]
        if not shown:
            return "Nothing to show right now."
        lines = [f"{i['id']} [{i['kind']}] {_short(i['description'])}" + (f" (sent {i['lastSent'][:10]})" if i.get("lastSent") else "")
                 for i in shown[-LIST_MAX:]]                  # последние добавленные — в конце
        if len(shown) > LIST_MAX:
            lines.append(f"…and {len(shown) - LIST_MAX} more — ask with query to find a specific one.")
        return "\n".join(lines)
    pool = [i for i in g["items"] if os.path.exists(i["file"]) and (not i.get("flirt") or fresh_own or flirt_open(ctx))]
    if not query and not id:                       # наугад — только настоящие фото персоны, не аватарки и рисунки
        pool = [i for i in pool if not NOT_PHOTO.search(i["description"])]
    if id:
        pool = [i for i in pool if i["id"] == id]
    if kind:
        pool = [i for i in pool if i["kind"] == kind]
    words = _stems(query)
    if words:
        hidden = [i for i in g["items"] if i.get("flirt") and not flirt_open(ctx)]
        best, pool = _best(pool, words)
        hbest = _best(hidden, words)[0] if hidden and not id else 0
        if hbest > best and hbest >= max(1, (len(words) + 1) // 2):
            return ("You have such a photo, but it is from «флирт» — only when you are flirting, and you are not now. "
                    "NOTHING was sent. Do not send another one instead and do not say you sent it: tease, let them ask properly.")
        if best and best < max(1, (len(words) + 1) // 2):   # совпало меньше половины слов — это другое фото
            best = 0
        if best == 0:
            return ("No fitting photo/video — NOTHING was sent. Do not say you sent it. "
                    + (others(ctx, g, kind) or "Get out of it like a person (did not take one, too lazy, not looking great today) or just go without a photo."))
    if not pool:
        return "Nothing fitting — nothing was sent"
    if not id:                                         # то же фото в этот чат — не чаще раза в сутки
        sent = {r[0] for r in ctx.db.conn.execute(
            "SELECT text FROM messages WHERE chat_id=? AND direction='out' AND ts>? AND text LIKE '[фото: %'",
            (ctx.chat_id, time.time() - 86400))}
        pool = [i for i in pool if not any(t.startswith(f"[фото: {i['description']}]") for t in sent)]
        if not pool:
            return ("You already sent this photo here today — NOTHING was sent. Do not send it again and do not say you did. "
                    + (others(ctx, g, kind) or "Say it in words or get out of it (no new photos, too lazy to take one)."))
    pool.sort(key=lambda i: i.get("lastSent") or "")
    unseen = [i for i in pool if not i.get("lastSent") or time.time() - dt.datetime.fromisoformat(i["lastSent"]).timestamp() > 7 * 86400]
    queued = (ctx.report.setdefault("after_text", []) if ctx.batch and "t0" in ctx.report
              and not ctx.report.get("turn_over") and not fresh_own else None)   # идёт ответ владельцу (кончился — фото из фона уходит сразу)
    if queued is not None:
        taken = {getattr(f, "item_id", None) for f in queued}
        pool = [i for i in pool if i["id"] not in taken]   # одно и то же фото дважды за ход — не уходит
        unseen = [i for i in unseen if i["id"] not in taken]
        if not pool:
            return ("This photo is already going out in this reply — NOT sent a second time. There is no other fitting one: "
                    "do not call media_send again this turn.")
    item = random.choice(unseen or pool[:max(1, len(pool) // 3)])
    k = "video" if item["ext"] in (".mp4", ".mov", ".webm") else "animation" if item["ext"] == ".gif" else "photo"

    async def send() -> str | None:
        nonlocal caption
        from core.core.filters import said_recently
        if caption and said_recently(ctx, strip_tags(caption)):   # подпись = то, что персона только что написала, — без подписи
            caption = ""
        await ctx.act("upload_video" if k == "video" else "upload_photo", random.uniform(2, 6))   # ищет в галерее, грузит
        try:
            await ctx.channel.send_file(ctx.chat_id, item["file"], kind=k, caption=strip_tags(caption)[:900] or None)
        except PermissionError:
            return NOT_FOR_GUESTS
        ctx.engine.media_sent(ctx, k, item["id"])
        g2 = gal(ctx)
        for i in g2["items"]:
            if i["id"] == item["id"]:
                i["lastSent"] = dt.datetime.now().isoformat()
        ctx.db.set("gallery", g2)
        ctx.db.add_message(ctx.chat_id, "out", f"[фото: {item['description']}]" + (f" {strip_tags(caption)}" if caption else ""),
                          relay=ctx.relay)
        return None

    if queued is not None:   # ответ владельцу: фото уходит ПОСЛЕ текста персоны этого хода («ладно, держи одно» → фото), а не до
        send.item_id = item["id"]
        queued.append(send)
        return (f"Ready: {item['description']} — goes out right after your text of this turn. "
                "Write the lead-in as text; after the photo add nothing about it.")
    err = await send()
    return err or f"Sent: {item['description']}"


# слова флирта и сцены — words.md персоны (ctx.persona.words): шаблон у плагина «Отношения»
# (plugins/relationship/persona/words.md), персона добавляет свои; в коде слов нет
def _has(rx, t: str) -> bool:
    return bool(rx and rx.search(t))


ASK_PIC = re.compile(r"(скинь|кинь|покажи|пришли|отправь|давай)\w*\b.{0,40}(фот|селфи|себя)|(фот|селфи)\w*.{0,30}(скинь|кинь|покажи)", re.I)


def flirt_open(ctx) -> bool:
    """Можно ли сейчас отправить фото из «флирт»: во флирте — да; в личке владельца вне флирта — если включено
    behavior.flirtPhotosAnytime (когда кинуть — решает персона по своим файлам). Чужим и в группах — никогда."""
    if not ctx.is_owner or ctx.is_group:
        return False
    return bool(ctx.cfg.get("behavior.flirtPhotosAnytime")) or flirting(ctx)


def flirting(ctx) -> bool:
    """Сейчас флирт: личка владельца, стадия отношений ≥ 2, и в его последних сообщениях есть флирт."""
    if not ctx.is_owner or ctx.is_group:
        return False
    if S.stage(ctx) < 2:
        return False
    if (ctx.db.get("flirt:allow") or {}).get("until", 0) > time.time():
        return True                               # открыто на время (например, срок обещанного фото)
    his = [r["text"] or "" for r in ctx.db.recent_messages(ctx.chat_id, 12) if r["direction"] == "in"][-6:]
    his += [m.text or "" for m in ctx.batch]
    if S.stage(ctx) >= 3 and any(ASK_PIC.search(t) for t in his[-4:]):     # прямо просит фото персоны — уже флирт
        return True
    flirt = ctx.persona.words("flirt")
    return sum(_has(flirt, t) for t in his) >= 2 or hot(ctx)


HOT_MIN = 30            # сцена держится столько минут после последней горячей реплики (любой стороны)


SCENE_END = re.compile(r"не начинай|выдохся|выдохлась|сдулся|без сил|устал[а]?\b|давай спать|пойд[её]м спать|"
                       r"спать пойд|иду спать|пош(?:ла|ёл|ел) спать|уш(?:ла|ёл|ел) спать|я спать|спатки|спокойной|"
                       r"сладких снов|засыпа[йю]|до завтра|не сейчас|стоп\b|хватит", re.I)


SLEEP_END = re.compile(r"выдохся|выдохлась|сдулся|без сил|устал[а]?\b|спать|спатки|спокойной|сладких снов|засыпа[йю]|"
                       r"до завтра|\b(tired|exhausted|going to (bed|sleep)|good ?night|gn)\b", re.I)   # конец всерьёз
STOP = re.compile(r"\bстоп\b|хватит|не сейчас|не начинай|\b(stop|enough)\b", re.I)


def stop_rx(ctx):
    """Чем владелец останавливает сцену всерьёз. Есть стоп-слово (persona.json behavior.scene.stopWord, общее у
    персоны и владельца) — только им: «не надо», «стоп» тогда — реплики в игре. Нет — обычные «стоп», «хватит»,
    «не сейчас»."""
    w = str(ctx.cfg.get("behavior.scene.stopWord") or "").strip()
    return re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.I) if w else STOP
CARD_FRESH_SEC = 30 * 60


def _sent_today(ctx) -> set[str]:
    return {r[0] for r in ctx.db.conn.execute(
        "SELECT text FROM messages WHERE chat_id=? AND direction='out' AND ts>? AND text LIKE '[фото: %'",
        (ctx.chat_id, time.time() - 86400))}


def others(ctx, g: dict | None = None, kind: str | None = "me", n: int = 6) -> str:
    """Под запрос не нашлось или уже кидала — какие ещё фото персоны можно кинуть сейчас (сегодня в этот чат не
    уходили). Во флирте/сцене — сначала из «флирт»: владелец просит фото, а у персоны они есть, просто описаны
    другими словами."""
    g = g or gal(ctx)
    sent = _sent_today(ctx)
    flirt = flirting(ctx)
    pool = [i for i in g["items"] if os.path.exists(i["file"]) and (not kind or i["kind"] == kind)
            and (not i.get("flirt") or flirt) and not any(t.startswith(f"[фото: {i['description']}]") for t in sent)]
    if flirt:
        pool.sort(key=lambda i: not i.get("flirt"))
    if not pool:
        return ""
    return ("Not sent to them yet today: " + "; ".join(f"id {i['id']}: {i['description'].split(' / ')[-1][:90]}"
                                                    for i in pool[:n])
            + ". If one of them fits what they ask for — send it (media_send with id), without explanations.")


def hot(ctx) -> bool:
    """Идёт флирт/ролевая: за последние HOT_MIN минут хотя бы 2 горячие реплики любой стороны. Без этого посреди
    сцены движок думал «не флирт»: фото из «флирт» не давал, кубик «флирт первой» не выпадал — и персона отвечала
    сухо."""
    if not ctx.is_owner or ctx.is_group or S.stage(ctx) < 2:
        return False
    raw = ctx.db.recent_messages(ctx.chat_id, 60, since=time.time() - HOT_MIN * 60)   # персона пишет по 5 пузырей — окно шире
    raw = [r for r in raw if not (r["text"] or "").startswith("[")]
    rows = [(r["direction"], r["text"] or "") for r in raw] + [("in", m.text or "") for m in ctx.batch]
    stamps = [r["ts"] for r in raw] + [time.time()] * len(ctx.batch)
    flirt, scene = ctx.persona.words("flirt"), ctx.persona.words("scene")     # сцена — действия и тело, а не «красивая/скучаю»
    hit = lambda t: _has(flirt, t) or _has(scene, t) or bool(ASK_PIC.search(t))
    last_hit = max((i for i, (_, t) in enumerate(rows) if hit(t)), default=-1)
    card = ctx.db.get("scene:card") or {}
    stop_now = any(SLEEP_END.search(m.text or "") or stop_rx(ctx).search(m.text or "") for m in ctx.batch)
    if stop_now:
        ctx.db.set("scene:end", time.time())     # конец всерьёз — помним: следующие сообщения без «устал» его не отменяют
    ended = time.time() - float(ctx.db.get("scene:end") or 0) < CARD_FRESH_SEC
    if ended and not any(hit(m.text or "") for m in ctx.batch):
        return False                      # владелец сказал «хватит/устал» — сцену возвращает только его новое горячее
    field = ctx.report.get("scene")       # поле scene шага «мысль» (по смыслу его последнего сообщения) главнее слов и карточки;
    if field is not None:                 # явный стоп владельца — главнее поля; None (служебный ход, сбой «мысли») — по словам
        if stop_now or any(SCENE_END.search(m.text or "") for m in ctx.batch):
            return False                  # стоп в этой же пачке — даже рядом с горячим словом и при поле «сцена»
        if ended:
            ctx.db.set("scene:end", 0)
        if field != "сцена" and card.get("mode") in ("ролевая", "секстинг") and time.time() - card.get("ts", 0) < CARD_FRESH_SEC:
            ctx.db.set("scene:card", {**card, "mode": "нет", "ts": time.time()})   # карточка следует за полем
        ctx.db.set("scene:last", {"v": field, "ts": time.time()})                 # последнее решение «мысли» — для ходов без поля
        return field == "сцена"
    if ended:
        ctx.db.set("scene:end", 0)        # владелец сам начал снова — сцена опять идёт (карточка свежая — сразу)
        ended = False
    last = ctx.db.get("scene:last") or {}
    if last.get("v") and time.time() - float(last.get("ts") or 0) <= HOT_MIN * 60:
        # хода без «мысли» (проактив, сигналы до «мысли») решает её последнее свежее решение, а не горячие слова
        if stop_now or any(SCENE_END.search(m.text or "") for m in ctx.batch):
            return False
        return last["v"] == "сцена"
    if card.get("mode") in ("ролевая", "секстинг") and time.time() - card.get("ts", 0) < CARD_FRESH_SEC and not ended:
        return True                       # карточка (модель по всей переписке) видит сцену — она главнее слов-признаков:
        # «ладно, только тихо» сцену не выключает; «не сейчас» — только если у них есть своё стоп-слово
    if card.get("mode") == "нет" and last_hit >= 0 and card.get("ts", 0) >= stamps[last_hit]:
        return False                      # карточка сцены уже решила: разговор ушёл в обычную тему, а горячего с тех пор не было
    if any(SCENE_END.search(t) for _, t in rows[last_hit + 1:]) or (last_hit >= 0 and SCENE_END.search(rows[last_hit][1])):
        return False                      # после последнего горячего — «не начинай», «выдохся», «спать» — сцена кончилась
    # сцена — это действия (words.md «## scene»), а не одно «скучаю»; и владелец в ней участвует, а не только персона
    return (sum(hit(t) for _, t in rows) >= 2 and any(_has(scene, t) for _, t in rows)
            and any(d == "in" and hit(t) for d, t in rows))


@hook("turn_done", order=1)
async def send_after_text(ctx, report):
    """Фото, которые персона «отправила» посреди ответа, — уходят после её текста."""
    report["turn_over"] = True                   # дальше (фото, доснятое в фоне) — сразу, очереди уже никто не ждёт
    for f in report.pop("after_text", None) or []:
        try:
            await f()
        except Exception:
            log.exception("фото после текста")


@tool(access="owner")
async def avatar_set(ctx, query: Annotated[str, "which photo, in your own words"] = "", id: Annotated[str, "id from the gallery"] = "",
                     asked: Annotated[bool, "the owner asked to change the avatar"] = False) -> str:
    """Change your avatar to a photo from your gallery — when you feel like it or the owner asked. On your own — at most
    once in 3 hours. They ask for a specific photo that is not in the gallery — say so, do not set another instead.
    Only the owner sees the avatar (privacy is set automatically)."""
    av = ctx.db.get("avatar", {}) or {}
    if not (asked and ctx.is_owner) and av.get("last") and time.time() - av["last"] < 3 * 3600:
        return "You changed the avatar recently — too early."
    pool = [i for i in gal(ctx)["items"] if os.path.exists(i["file"]) and re.search(r"\.(jpe?g|png|webp)$", i["file"], re.I)]
    if id:
        pool = [i for i in pool if i["id"] == id]
    elif query:
        best, pool = _best(pool, _stems(query, set()))
        if not best:
            return "No such photo in the gallery — avatar not changed."
    if not pool:
        return "No fitting photo — avatar not changed."
    item = random.choice(pool)
    err = await ctx.channel.set_avatar(item["file"])
    if err:
        return f"Could not change the avatar: {err}"
    ctx.db.set("avatar", {"last": time.time(), "id": item["id"], "description": item["description"]})
    return f"Avatar changed: {item['description']}. You may (if you like) ask the owner to rate it — in your own words, briefly."


@tool(access="owner")
async def quote_myself(ctx, query: Annotated[str, "words from your old message"],
                       mode: Annotated[Literal["reply", "forward"], "reply — reply to it, forward — forward it"] = "reply") -> str:
    """Return to YOUR OWN old message that they did not answer: find it by words, then reply to it (you get its id — write
    your reply as normal text starting with [[reply_to:id]]) or forward it. Write only one message after this."""
    words = [w for w in (query or "").lower().split() if len(w) > 2]
    rows = ctx.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND direction='out' AND tg_id IS NOT NULL ORDER BY ts DESC LIMIT 200",
                               (ctx.chat_id,)).fetchall()
    need = max(1, -(-len(words) // 2))
    hit = next((r for r in rows if words and sum(w in r["text"].lower() for w in words) >= need), None)
    if not hit:
        return "No such message of yours found"
    if mode == "forward":
        if ctx.is_foreign_chat:                       # a forward may carry a photo: the channel lets only memes through
            return "NOT forwarded: forwarding works only in the owner's private chat. Use mode reply."
        await ctx.channel.forward(ctx.chat_id, hit["tg_id"])
        return "Forwarded. Add your words, if any, in your normal reply."
    # сам текст не шлём: ответ уйдёт обычным путём хода (фильтры, утечки, лимиты), метка сделает цитату
    return (f"Found your message #{hit['tg_id']}. Write your reply now as normal text starting with [[reply_to:{hit['tg_id']}]] — "
            "it will quote that message. Do not call this tool again this turn.")



@hook("notes", order=2, guest=True)
def photos_closed_note(ctx, topic):
    """The fact for the step that writes the reply (and for the old turn): photos are closed in this chat."""
    if not ctx.is_foreign_chat:
        return None
    ctx.report.setdefault("think_notes", {})["photos_closed_note"] = ""     # the thought gets it as a signal, once
    return f"[{PHOTOS_CLOSED.capitalize()}.]"


@hook("signals", order=6, guest=True)
def photos_closed_signal(ctx):
    return PHOTOS_CLOSED if ctx.is_foreign_chat else None


@hook("notes", order=60)
def avatar_note(ctx, topic):
    if not ctx.is_owner or not re.search(r"(^|[^а-яё])ав(а|е|у|ы|ой|ку|ка)([^а-яё]|$)|аватар", topic):
        return None
    av = ctx.db.get("avatar", {}) or {}
    return f"[Your current avatar (you see it, you set it yourself): {av['description']}]" if av.get("description") else None


ABOUT_PICS = re.compile(r"галере|твои фот|твоих фот|фотк|селфи|фоточк|какие у тебя .{0,20}фот", re.I)


@hook("notes", order=46)
def own_photos(ctx, topic):
    """Владелец спрашивает про фото/галерею персоны — список её фото, чтобы не выдумывала несуществующие."""
    if not ctx.is_owner or ctx.is_group or not ctx.batch or not ABOUT_PICS.search(ctx.text or ""):
        return None
    mine = [i for i in gal(ctx)["items"] if i["kind"] == "me"]
    if not mine:
        return "[You have no photos of yourself in the gallery — do not invent any.]"
    where = lambda i: "флирт — only while flirting" if i.get("flirt") else "only to the owner" if i.get("private") else "everyone"
    lines = [f"- {i['description'].split(' / ')[-1][:90]} ({where(i)})" for i in mine]
    return ("[Your photos in the gallery — there are no others, do not invent ones that do not exist. "
            "Asked \"do you have one like…\" — answer from the list:\n" + "\n".join(lines) + "]")
