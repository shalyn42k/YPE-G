"""Коллекция картинок и мемов: собирает сама, понимает через vision-модель, кидает по смыслу, учится юмору.

Конфиг behavior.memes:
  chats      — id чатов (обычно мем-группы), откуда персона сама забирает каждую картинку/видео/гифку
               (или владелец говорит ей «собирай мемы из …» — инструмент meme_source);
  maxPerDay  — сколько забирать в день (150); maxVideoMB — видео больше не качать (20);
  hint       — шанс подсказки «есть мем в тему» в ходе (0.15); только если с сообщением собеседника совпала треть слов.
Каждый файл описывает vision-модель (роль vision): мем ли это, что на нём, надпись, в чём шутка, темы, 18+.
Владельцу — любые; другим людям — только мемы-картинки с признаком foreign_ok (см. _seen_here). Одному человеку один и тот же — не повторяет.
Ночью (04:50) по новым мемам обновляет memory/юмор.md — чувство юмора персоны; оно всегда у неё в голове.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import random
import re
import shutil
import time
from pathlib import Path

from app.text import strip_tags
from app.llm.base import ChatRequest, LLMError
from app.persona import persona_file, runtime_dir
from typing import Annotated

from app.skills import daily, every, hook, tool
from core.debug import thoughts
from core.life import state as S

# коллекция описана по-русски: поиск мемов по словам (_stems) — по русским основам; язык описаний — формат данных
DESCRIBE = """Describe the picture for the personal collection of someone who collects memes. Return STRICTLY JSON:
{"meme": true/false — it is a meme/joke (not just a photo/screenshot without humour),
 "description": "what is shown, 8–25 words, in Russian",
 "text": "the text on the picture verbatim (in the original language) or empty",
 "joke": "what the joke is, 1 sentence in Russian, or empty",
 "tags": "5–10 comma-separated words: topics, emotions, situations when it fits to send it",
 "nsfw": true/false — explicit/18+,
 "for_anyone": true/false — true ONLY if it can be sent to any person, even a stranger or a teenager: no insults by
   nationality, race, sex or orientation; no violence, death, suicide, war, prison, politics, drugs, sex or strong
   swearing; no real private people, their names or chats. In doubt — false}"""
HUMOR = """You are {name}. Below are memes you saw recently (description, text, what the joke is) and your note about your
own humour. Update the note memory/юмор.md: first person, briefly (up to 50 lines) — what you find funny, which formats
and topics, running references and jokes from these memes you can drop into a conversation, what is cringe. Keep what is
yours, add the new, remove the outdated. Write in the language of the note. Return only the note text (markdown, with the
heading «# Мой юмор»)."""
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}


def _dir(ctx) -> Path:
    return Path(ctx.cfg.get("paths.gallery") or runtime_dir(ctx.cfg) / "gallery") / "pics"


def _kind(ext: str) -> str:
    return "video" if ext in VIDEO_EXT else "animation" if ext == ".gif" else "photo"


def add_pic(ctx, src: str, thumb: str | None = None, caption: str = "", source_chat: int | None = None,
            source_msg: int | None = None, description: str = "", is_meme: bool | None = None) -> tuple[int | None, str]:
    p = Path(src)
    if not p.is_file():
        return None, "File not found."
    ext = p.suffix.lower() or ".jpg"
    if ext not in IMG_EXT | VIDEO_EXT | {".gif"}:
        return None, "This is not a picture or a video."
    size = p.stat().st_size
    row = ctx.db.conn.execute("SELECT id FROM pics WHERE size=? AND ext=?", (size, ext)).fetchone()
    if row:
        return row["id"], "Already in the collection."
    d = _dir(ctx)
    d.mkdir(parents=True, exist_ok=True)
    name = f"p{int(time.time() * 1000):x}"
    shutil.copy2(p, d / f"{name}{ext}")
    t = None
    if thumb and Path(thumb).is_file():
        t = str(d / f"{name}_thumb.jpg")
        shutil.copy2(thumb, t)
    cur = ctx.db.conn.execute(
        "INSERT INTO pics(file, ext, size, kind, thumb, description, is_meme, caption, source_chat, source_msg, added) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (str(d / f"{name}{ext}"), ext, size, _kind(ext), t, description, None if is_meme is None else int(is_meme),
         caption[:500], source_chat, source_msg, time.time()))
    return cur.lastrowid, "Saved to the collection (described in the background)."


@hook("incoming", order=45)
async def collect(ctx, msg):
    """Из мем-чатов забирает всё визуальное сама (молча, без ответа)."""
    cfg = ctx.cfg.get("behavior.memes") or {}
    if msg.chat_id not in source_chats(ctx):
        return None
    if not msg.media or msg.media[0].kind not in ("photo", "video"):
        return None
    today = time.time() - 86400
    n = ctx.db.conn.execute("SELECT COUNT(*) FROM pics WHERE added>? AND source_chat IS NOT NULL", (today,)).fetchone()[0]
    if n >= cfg.get("maxPerDay", 150):
        return None
    path, thumb = msg.media[0].path, None
    if not path or msg.media[0].kind == "video":
        path, thumb = await ctx.channel.fetch_media(msg.chat_id, msg.msg_id, cfg.get("maxVideoMB", 20))
    if path:
        add_pic(ctx, path, thumb, caption=msg.text or "", source_chat=msg.chat_id, source_msg=msg.msg_id)
    return None


def source_chats(ctx) -> set[int]:
    cfg = ctx.cfg.get("behavior.memes") or {}
    return {int(c) for c in cfg.get("chats", [])} | {int(c) for c in (ctx.db.get("memes:chats", []) or [])}


@tool(access="owner")
async def meme_source(ctx, chat: Annotated[str, "group name (as in Telegram) or its id"],
                      on: Annotated[bool, "true — collect memes from there, false — stop"] = True) -> str:
    """Start or stop collecting memes and pictures from a group (the owner asked to collect memes from …)."""
    q = chat.strip().lower()
    groups = {int(k): v for k, v in ctx.cfg.names.items() if int(k) < 0 and not S.is_channel(ctx.db, int(k))}
    groups.update({int(k): (v.get("name") if isinstance(v, dict) else str(v)) for k, v in (ctx.cfg.get("people.groups") or {}).items() if not S.is_channel(ctx.db, int(k))})
    hit = [i for i, n in groups.items() if q == str(i) or q in (n or "").lower()]
    if len(hit) != 1:
        return ("No such group found — something has to be written there at least once while you are in it." if not hit else
                "Several match: " + ", ".join(f"{groups[i]} ({i})" for i in hit[:6]) + " — be more specific.")
    cur = set(ctx.db.get("memes:chats", []) or [])
    (cur.add if on else cur.discard)(hit[0])
    ctx.db.set("memes:chats", sorted(cur))
    return f"{'Collecting' if on else 'No longer collecting'} memes from «{groups[hit[0]]}»."


def _image_for(row) -> tuple[bytes, str] | None:
    src = row["thumb"] if row["kind"] != "photo" else row["file"]
    if not src or not Path(src).is_file():
        return None
    ext = Path(src).suffix.lower()
    mime = {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
    return Path(src).read_bytes(), mime


def _parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else {}


@every("1m")
async def describe_pics(ctx):
    """Фоном: понять каждую новую картинку (по 4 за раз)."""
    rows = ctx.db.conn.execute("SELECT * FROM pics WHERE status='new' ORDER BY id LIMIT 4").fetchall()
    for r in rows:
        img = _image_for(r)
        if not img:
            # видео без кадра: остаётся с подписью из чата, если есть
            ctx.db.conn.execute("UPDATE pics SET status=?, description=COALESCE(NULLIF(description,''), ?) WHERE id=?",
                                ("ok" if r["caption"] or r["description"] else "failed", r["caption"][:200], r["id"]))
            continue
        url = f"data:{img[1]};base64,{base64.b64encode(img[0]).decode()}"
        hint = f"Caption in the chat: {r['caption']}" if r["caption"] else "Describe it."
        try:
            res = await ctx.engine.llm.chat(ChatRequest(system=DESCRIBE, max_tokens=4000, messages=[{"role": "user", "content": [
                {"type": "text", "text": hint + (" (this is a frame from a video)" if r["kind"] != "photo" else "")},
                {"type": "image_url", "image_url": {"url": url}}]}]), role="media")
            d = _parse(res.text)
        except (LLMError, ValueError) as e:
            ctx.db.conn.execute("UPDATE pics SET status='failed' WHERE id=?", (r["id"],))
            ctx.db.event("job_error", job="describe_pics", error=str(e)[:200])
            continue
        ctx.db.conn.execute(
            "UPDATE pics SET status='ok', is_meme=COALESCE(is_meme, ?), nsfw=?, foreign_ok=?, description=?, text=?, joke=?, tags=? WHERE id=?",
            (int(bool(d.get("meme"))), int(bool(d.get("nsfw"))), int(d.get("for_anyone") is True and not d.get("nsfw")),
             (r["description"] or str(d.get("description", "")))[:300], str(d.get("text", ""))[:400],
             str(d.get("joke", ""))[:300], str(d.get("tags", ""))[:200], r["id"]))


def _stems(q: str) -> list[str]:
    stop = {"мем", "мемы", "мемчик", "смешной", "смешное", "картинк", "картинку", "какой", "нибудь", "что", "про"}
    return [w[:max(4, len(w) - 2)] for w in re.split(r"[^а-яёa-z0-9]+", (q or "").lower()) if len(w) > 2 and w not in stop]


def _hay(r) -> str:
    return " ".join((r["description"], r["text"], r["joke"], r["tags"], r["caption"])).lower()


def _seen_here(ctx) -> str:
    """SQL, one lock for the search, the sending by id, the lists and the counts. A foreign chat gets only what is marked
    as fit for anyone (pics.foreign_ok; not marked — closed) and is a still picture: a video is described by one frame.
    A picture somebody sent in a private chat stays between that chat and the owner."""
    return (f"AND foreign_ok=1 AND kind='photo' AND (source_chat<0 OR source_chat={int(ctx.chat_id)}) "
            if ctx.is_foreign_chat else "")


def candidates(ctx, query: str, memes: bool, chat_id: int, allow_nsfw: bool) -> tuple[int, list]:
    rows = ctx.db.conn.execute(
        "SELECT * FROM pics WHERE status='ok' AND is_meme=? " + ("" if allow_nsfw else "AND nsfw=0 ") +
        _seen_here(ctx) + "AND id NOT IN (SELECT pic_id FROM pic_sent WHERE chat_id=?)", (int(memes), chat_id)).fetchall()
    rows = [r for r in rows if Path(r["file"]).is_file()]
    words = _stems(query)
    if not words:
        return 0, rows
    score = lambda r: sum(w in _hay(r) for w in words)
    best = max(map(score, rows), default=0)
    return best, [r for r in rows if score(r) == best] if best else []


def nsfw_ok(ctx) -> bool:
    """18+ картинки и мемы — только владельцу в личку и только если персоне есть 18."""
    return not ctx.is_foreign_chat and not S.minor(ctx)


def _is_meme_file(ctx, row) -> bool:
    """A meme that may leave the owner's private chat: marked as a meme, and its file is neither inside the persona's
    photo folders nor one of the gallery's items (compared after resolve: a link does not hide a photo). The collection
    itself lives in a subfolder of paths.gallery (_dir) — that subfolder is not the persona's photos."""
    from core.chat.gallery import _gdir, gal
    from core.chat.gallery_inbox import root
    f = Path(row["file"]).resolve()
    photos = (f.is_relative_to(_gdir(ctx).resolve()) and not f.is_relative_to(_gdir(ctx).resolve() / "pics")
              or f.is_relative_to(root(ctx).resolve()))
    return row["is_meme"] == 1 and not photos and f not in {Path(i["file"]).resolve() for i in gal(ctx)["items"]}


NOT_A_MEME = ("This is not a meme, and only memes can be sent to this person — NOTHING was sent. "
              "Do not say you sent it: answer in words.")


async def send_pic(ctx, query: str, memes: bool, pid: int = 0, caption: str = "") -> str:
    allow_nsfw = nsfw_ok(ctx)
    if pid:
        r = ctx.db.conn.execute("SELECT * FROM pics WHERE id=? AND status='ok' " + _seen_here(ctx), (pid,)).fetchone()
        pool = [] if not r or (r["nsfw"] and not allow_nsfw) else [r]
        if not pool and not (memes and ctx.is_foreign_chat):
            return "No such one (or not allowed for this person) — nothing was sent."
    else:
        best, pool = candidates(ctx, query, memes, ctx.chat_id, allow_nsfw)
    other = ""
    if ctx.is_foreign_chat:                       # before the status «sending a photo»
        found, pool = pool, [r for r in pool if _is_meme_file(ctx, r)]
        if not pool and memes:                    # few are marked for others: words rarely match, and she was asked for «any funny one»
            pool = [r for r in candidates(ctx, "", True, ctx.chat_id, allow_nsfw)[1] if _is_meme_file(ctx, r)]
            other = " (not the one you looked for: another from your collection, without your caption)"
            caption = ""                          # it was written for the other meme
        if found and not pool:
            return NOT_A_MEME
    if not pool:
        what = "meme" if memes else "picture"
        return (f"No fitting {what} (or you already sent them all to this person) — NOTHING was sent. Do not say you "
                "sent it; just answer in words.")
    r = random.choice(pool)
    what = "meme" if _is_meme_file(ctx, r) else "photo"
    how = "sent"
    fwd = (ctx.cfg.get("behavior.memes") or {}).get("forward", 0.5)
    sent = None
    await ctx.act("upload_photo", random.uniform(2, 5))
    # forward straight from where the persona saw it — only from a channel or group: forwarding from a private chat would show
    # someone's private message and account to another person. To a foreign chat — always as a file: a forward (and «from …»)
    # names the owner's group or a person in it
    if not ctx.is_foreign_chat and r["source_chat"] and r["source_chat"] < 0 and r["source_msg"] and random.random() < fwd:
        try:
            sent = await ctx.channel.forward(ctx.chat_id, r["source_msg"], r["source_chat"], what=what)
            how = f"forwarded from «{ctx.cfg.who(r['source_chat'])}»"
        except Exception as e:   # удалили / нет доступа — кинем файлом
            ctx.db.event("job_error", job="meme_forward", error=str(e)[:200])
    if not sent:
        await ctx.channel.send_file(ctx.chat_id, r["file"], kind=r["kind"], caption=strip_tags(caption)[:900] or None,
                                    what=what)
    ctx.engine.media_sent(ctx, r["kind"], r["id"])      # a file or a forward: the meme went out
    if sent and caption:
        await ctx.channel.send_text(ctx.chat_id, caption[:900])
    ctx.report["meme_sent"] = r["id"]
    ctx.db.conn.execute("INSERT INTO pic_sent(pic_id, chat_id, ts) VALUES (?,?,?)", (r["id"], ctx.chat_id, time.time()))
    label = "мем" if memes else "картинка"
    ctx.db.add_message(ctx.chat_id, "out", f"[{label}: {r['description']}" + (f" — «{r['text']}»" if r["text"] else "") + "]"
                       + (f" {strip_tags(caption)}" if caption else ""), relay=ctx.relay)
    return f"Sent ({how}){other}: {r['description']}" + (f" (joke: {r['joke']})" if r["joke"] else "") + \
        ". If there is nothing to add — NO_REPLY."


def list_pics(ctx, memes: bool) -> str:
    rows = ctx.db.conn.execute("SELECT id, description, text FROM pics WHERE status='ok' AND is_meme=? " + _seen_here(ctx) + "ORDER BY id DESC LIMIT 40",
                               (int(memes),)).fetchall()
    total = ctx.db.conn.execute("SELECT COUNT(*) FROM pics WHERE status='ok' AND is_meme=? " + _seen_here(ctx), (int(memes),)).fetchone()[0]
    if not rows:
        return "Empty so far."
    return f"Total {total}, latest:\n" + "\n".join(f"id {r['id']}: {r['description']}" + (f" «{r['text'][:60]}»" if r["text"] else "")
                                                      for r in rows)


@hook("notes", order=45, guest=True)
def meme_hint(ctx, topic):
    """Иногда: «у тебя есть мем в тему» — персона сама решает, кидать ли."""
    if ctx.service or not ctx.batch or S.asleep(ctx.db) or len(topic) < 8:
        return None
    p = (ctx.cfg.get("behavior.memes") or {}).get("hint", 0.15)
    query = ctx.text or ""                       # только то, что собеседник написал сейчас, а не весь шум подсказок
    words = _stems(query)
    best, pool = candidates(ctx, query, True, ctx.chat_id, nsfw_ok(ctx))
    if not pool or best < max(2, (len(words) + 2) // 3):     # совпала хотя бы треть его слов, не случайные два
        return None
    r = random.random()
    ctx.dice(f"мем в тему (совпало слов: {best}): шанс {p * 100:.0f}% · выпало {r * 100:.0f}")
    if r >= p:
        return None
    m = random.choice(pool)
    return (f"[You have a meme on topic in your collection: id {m['id']} — {m['description']}"
            + (f", text «{m['text'][:100]}»" if m["text"] else "") + (f"; joke: {m['joke']}" if m["joke"] else "")
            + f". Send it (media_send kind \"meme\" id {m['id']}) only if its joke is about the same thing you are talking "
              "about now and it is really funny in reply to their words. In doubt — do not send: an off-target meme is "
              "worse than none.]")


@hook("system", order=20)
def humor(ctx):
    doc = ctx.persona.doc("memory/юмор.md")
    return f"[Your sense of humour (your note):\n{doc.body.strip()[:1500]}]" if doc and doc.body.strip() else None


@daily("04:50", name="humor_nightly")
async def humor_nightly(ctx):
    from core.life import memlock
    e0 = memlock.epoch()                           # стёрли период, пока ждали модель, — результат выбросим
    rows = ctx.db.conn.execute("SELECT description, text, joke FROM pics WHERE status='ok' AND is_meme=1 AND added>? ORDER BY id DESC LIMIT 120",
                               (time.time() - 26 * 3600,)).fetchall()
    if len(rows) < 3:
        return
    src = ctx.persona.find("memory/юмор.md")
    cur = src.read_text(encoding="utf-8") if src else "# Мой юмор\n"
    memes = "\n".join(f"- {r['description']}" + (f" | «{r['text']}»" if r["text"] else "") + (f" | joke: {r['joke']}" if r["joke"] else "")
                      for r in rows)
    try:
        res = await ctx.engine.llm.chat(ChatRequest(system=HUMOR.format(name=ctx.cfg.get("persona.name", "the persona")),
                                                    messages=[{"role": "user", "content": f"=== The note now ===\n{cur}\n\n=== Memes of the last day ===\n{memes}"}],
                                                    max_tokens=5000), role="service")
    except LLMError as e:
        ctx.db.event("job_error", job="humor_nightly", error=str(e)[:200])
        return
    text = (res.text or "").strip()
    if text.startswith("#") and len(text) > 100:
        async with memlock.lock():                 # замок — только на запись
            now_src = ctx.persona.find("memory/юмор.md")
            if memlock.epoch() != e0 or (now_src.read_text(encoding="utf-8") if now_src else "# Мой юмор\n") != cur:
                ctx.db.event("suppressed", what="humor_changed_meanwhile")      # стёрли период или файл поменяли — не затираем
                return
            if src:
                bk = runtime_dir(ctx.cfg) / "backups" / f"{dt.datetime.now():%Y-%m-%d-%H%M%S}-юмор.md"
                bk.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, bk)
            persona_file(ctx, "memory/юмор.md").write_text(text + "\n", encoding="utf-8")
        thoughts.post(ctx, f"😂 Юмор: просмотрено {len(rows)} мемов за сутки, memory/юмор.md обновлён")


@hook("joined", order=10)
async def memes_on_join(ctx, info):
    """Зашла в чат — если там в основном картинки/видео, это мем-чат: собирать оттуда и забрать то, что уже есть."""
    hist = info["history"]
    visual = [m for m in hist if m.media and m.media[0].kind in ("photo", "video")]
    info["visual"] = len(visual)
    auto = (ctx.cfg.get("behavior.memes") or {}).get("autoDetect", True)
    if not auto or len(visual) < 5 or len(visual) < 0.5 * max(1, len(hist)):
        return
    cur = set(ctx.db.get("memes:chats", []) or [])
    cur.add(info["chat"])
    ctx.db.set("memes:chats", sorted(cur))
    n = 0
    for m in visual[-40:]:
        path, thumb = m.media[0].path, None
        if not path or m.media[0].kind == "video":
            path, thumb = await ctx.channel.fetch_media(info["chat"], m.msg_id, (ctx.cfg.get("behavior.memes") or {}).get("maxVideoMB", 20))
        if path:
            pid, res = add_pic(ctx, path, thumb, caption=m.text or "", source_chat=info["chat"], source_msg=m.msg_id)
            n += res.startswith("Saved")
    info["memes"] = n


@hook("notes", order=44, guest=True)
def memes_truth(ctx, topic):
    """Когда речь про мемы/каналы/группы — как на самом деле (иначе модель сочиняет, что «листает и ржёт»)."""
    if not re.search(r"мем|канал|групп|чат|коллекц|картинк|прикол|ржак|листа", topic):
        return None
    q = lambda sql, *a: ctx.db.conn.execute(sql, a).fetchone()[0]
    ok = q("SELECT COUNT(*) FROM pics WHERE status='ok' AND is_meme=1 " + _seen_here(ctx))
    pics = q("SELECT COUNT(*) FROM pics WHERE status='ok' AND is_meme=0")
    new = q("SELECT COUNT(*) FROM pics WHERE status='new'")
    named = not ctx.is_foreign_chat                    # others are not told which chats she is in
    src = [ctx.cfg.who(c) for c in sorted(source_chats(ctx))] if named else []
    groups = sorted({ctx.cfg.who(g) for g in S.known_groups(ctx)}) if named else []
    recent = ctx.db.conn.execute("SELECT id, description, joke FROM pics WHERE status='ok' AND is_meme=1 "
                                 + _seen_here(ctx) + "ORDER BY id DESC LIMIT 5").fetchall()
    have = (f"your collection has {ok} memes and {pics} pictures" + (f", {new} more you have not looked at yet" if new else "")
            if named else f"memes you can send to this person: {ok or 'none'}")
    # the two-step turn: whether a meme goes out is decided by the thought, the order to send comes with its form
    order = "." if ctx.is_foreign_chat and ctx.report.get("v2") else \
        " — if you bring up a meme, you SEND it (media_send kind \"meme\" with id), with a couple of words or none."
    return (f"[How it really is (invent nothing beyond this): {have}. "
            + (f"You collect memes from: {', '.join(src)}. " if src else "You have no meme chats yet. " if named else "")
            + (f"Chats you are in and have seen something: {', '.join(groups[:12])}. " if groups else "")
            + "What you have not seen — do not pretend you have: say so honestly (not looked yet, empty there). "
            + "**Do not retell memes in words**" + order
            + (" The latest memes you looked at (you can talk about them):\n" + "\n".join(
                f"  id {r['id']}: {r['description']}" + (f" — joke: {r['joke']}" if r["joke"] else "") for r in recent) if recent else "")
            + "]")


# только явный разговор про мем: «картинка», «скину», «кину» сами по себе — не мем («какая ты картинка без футболки»,
# «скину фотку» во флирте докидывали мем посреди горячего)
MEME_TALK = re.compile(r"\bмем|мемас|мемчик|пикч|прикол\w* (в канале|видела|скину|кину)|в канале|"
                       r"(скину|кину|покажу|видела?)\s+(тебе\s+)?(одну\s+|такую\s+|ржачную\s+|смешную\s+)?картинк", re.I)


@hook("turn_done", order=5)
async def meme_follow_through(ctx, report):
    """Сказала про мем, а не кинула — докидывает самый подходящий (по словам персоны)."""
    if report.get("meme_sent"):
        return
    if ctx.is_foreign_chat:
        return                                                # «no memes for you» is also talk about a meme; the tool finds one itself
    said = " ".join(x if isinstance(x, str) else str(x) for x in (report.get("sent") or []))
    if not said or not MEME_TALK.search(said) or S.asleep(ctx.db):
        return
    from core.chat.gallery import flirting
    if flirting(ctx) and not re.search(r"\bмем|мемас|мемчик", said, re.I):
        return                                                # во флирте — только если правда сказала «мем»
    allow = nsfw_ok(ctx)
    best, pool = candidates(ctx, said, True, ctx.chat_id, allow)
    if best < 1:   # по словам не нашлось — свежий из тех, про которые персона знает
        pool = ctx.db.conn.execute(
            "SELECT * FROM pics WHERE status='ok' AND is_meme=1 " + ("" if allow else "AND nsfw=0 ") +
            _seen_here(ctx) + "AND id NOT IN (SELECT pic_id FROM pic_sent WHERE chat_id=?) ORDER BY id DESC LIMIT 5", (ctx.chat_id,)).fetchall()
        pool = [r for r in pool if Path(r["file"]).is_file()][:1]
    if not pool:
        return
    res = await send_pic(ctx, "", True, pool[0]["id"])
    thoughts.post(ctx, f"🖼 Мем упомянут, но не отправлен — дослан: {res[:160]}")
