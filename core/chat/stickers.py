"""Стикеры: свой каталог паков (через аккаунт, MTProto), описания картинок vision-моделью, выбор по смыслу.

Каталог — в state["stickers"] = {"packs": {name: {"title", "stickers": [{"emoji", "desc"}]}}} (индекс = порядок в паке).
Откровенный стикер узнаётся по описанию — слова в words.md «## nsfw_sticker» (шаблон набора «Стикеры»); нет слов —
стикеры не уходят вовсе, кроме случая, когда откровенные разрешены (nsfw_ok).
"""
from __future__ import annotations

import base64
import logging
import random
import re
import time
from typing import Annotated

from app.llm.base import ChatRequest, LLMError
from app.skills import every, hook, tool

log = logging.getLogger("stickers")

GROUPS = [
    ["злост", "злюс", "злая", "злой", "бесит", "бешен", "раздраж", "ярост", "агресс", "гнев", "сердит", "недовол", "angr", "annoy", "piss", "rage", "hate"],
    ["смех", "смеш", "ржу", "ржач", "хохо", "угар", "ахах", "хаха", "смеёт", "смеет", "весел", "радост", "laugh", "lol", "lmao", "funny", "haha", "happy", "joy"],
    ["груст", "плач", "слёз", "слез", "печал", "тоск", "обид", "расстро", "sad", "cry", "tear", "upset", "hurt"],
    ["люб", "сердц", "сердеч", "влюбл", "обним", "поцел", "нежн", "мил", "love", "heart", "hug", "kiss", "cute", "aww"],
    ["шок", "удивл", "офиг", "ахуе", "недоум", "ошара", "испуг", "паник", "shock", "surpris", "wow", "omg", "wtf", "scared", "panic"],
    ["устал", "спат", "сонн", "зева", "лень", "лениво", "tired", "sleep", "yawn", "lazy", "bored"],
    ["горд", "самодов", "крут", "уверен", "хвас", "пафос", "proud", "cool", "smug", "flex"],
    ["отвращ", "брезг", "фу", "мерз", "тошн", "disgust", "gross", "ew", "yuck"],
    ["подозр", "скепт", "хитр", "прищур", "задумч", "suspic", "sus", "think", "hmm", "side eye"],
]
# каталог описан по-русски: поиск по смыслу (_words, GROUPS) — по русским основам; язык каталога — формат данных
DESCRIBE_PROMPT = ("Describe the sticker for a catalog in one line, in Russian: who/what is drawn, what emotion or meaning, "
                   "the text on it (if any — verbatim in quotes). No preamble, up to 25 words.")


def nsfw_ok(ctx) -> bool:
    """Откровенные стикеры: только владельцу в личку, если персоне это разрешено (behavior.media.nsfwStickers), и не
    младше 18."""
    from core.life import state as S
    return bool(ctx.cfg.get("behavior.media.nsfwStickers", False)) and ctx.is_owner and not ctx.is_group and not S.minor(ctx)


def catalog(ctx) -> dict:
    return ctx.db.get("stickers", {"packs": {}}) or {"packs": {}}


def summary(cat) -> str:
    if not cat["packs"]:
        return "The catalog is empty."
    return "\n".join(f"{n} «{p['title']}» — {len(p['stickers'])} pcs, emoji: "
                     + "".join(dict.fromkeys(s["emoji"] for s in p["stickers"] if s.get("emoji")))
                     for n, p in cat["packs"].items())


async def add_pack(ctx, raw: str) -> str:
    name = re.sub(r"[/?#].*$", "", re.sub(r"^.*addstickers/", "", str(raw or "").strip()))
    if not name:
        return "A pack name is needed"
    cat = catalog(ctx)
    if name in cat["packs"]:
        return f"Pack {name} is already there ({len(cat['packs'][name]['stickers'])} pcs)"
    ss = await ctx.channel.sticker_set(name)
    cat["packs"][ss.get("name") or name] = {"title": ss["title"], "added": time.time(),
                                            "stickers": [{"emoji": s.get("emoji", "")} for s in ss["stickers"]]}
    ctx.db.set("stickers", cat)
    return f"Added pack «{ss['title']}» ({len(ss['stickers'])} pcs), pictures will be described in the background"


def _words(about: str) -> list[str]:
    raw = [w for w in re.split(r"[^а-яёa-z0-9]+", (about or "").lower()) if len(w) > 1]
    out: list[str] = []
    for w in raw:
        g = next((gr for gr in GROUPS if any(w.startswith(k) or (len(w) > 2 and k.startswith(w[:4])) for k in gr)), None)
        out += g if g else ([w[:max(4, len(w) - 2)]] if len(w) > 2 else [])
    return list(dict.fromkeys(out))


@tool(access="group")   # в группе — как в личке: реакция, стикер, гифка в этот же чат
async def sticker_send(ctx, about: Annotated[str, "what you want to say / what emotion, in your own words"] = "",
                       emoji: Annotated[str, "emoji mood (optional)"] = "",
                       pack: Annotated[str, "pack name (optional)"] = "",
                       id: Annotated[str, "send a specific sticker by id from preview"] = "",
                       preview: Annotated[bool, "only show 6 options with descriptions and ids"] = False,
                       list: Annotated[bool, "only show the catalog"] = False) -> str:
    """Send a sticker. The key is about: what you want to say with the sticker in your own words (lol, annoyed, love,
    go away) — a sticker whose picture and text fit the meaning is picked. Want to choose by eye — first preview, then id.
    The sticker goes out at once as a separate message; do not announce it; if the sticker is the whole answer — NO_REPLY
    after it."""
    cat = catalog(ctx)
    if list or not (about or emoji or pack or id):
        ex = [f"{s.get('emoji', '')} {s['desc']}" for p in cat["packs"].values() for s in p["stickers"] if s.get("desc")][:25]
        return summary(cat) + "\n\nExamples:\n" + "\n".join(ex)
    lewd = nsfw_ok(ctx)
    nsfw = None if lewd else ctx.persona.words("nsfw_sticker")   # слова — words.md (шаблон набора «Стикеры»)
    if not lewd and nsfw is None:                # нечем отличить откровенный — не шлём ничего, чем рискнуть
        log.warning("стикеры: нет words.md «## nsfw_sticker» — без фильтра стикеры не отправляются")
        return "Stickers are unavailable right now — answer in words."
    pool = [{**s, "pack": n, "idx": i} for n, p in cat["packs"].items() if not pack or n == pack
            for i, s in enumerate(p["stickers"]) if s.get("desc") and (lewd or not nsfw.search(s["desc"]))]
    if not pool:
        return "No described stickers. " + summary(cat)
    words = _words(about)
    score = lambda s: sum(w in s["desc"].lower() for w in words) * 2 + (1 if emoji and s.get("emoji") and (emoji in s["emoji"] or s["emoji"] in emoji) else 0)
    sid = lambda s: f"{s['pack']}:{s['idx']}"
    matched = False
    if id:
        pool = [s for s in pool if sid(s) == id.strip()]
        if not pool:
            return "No sticker with this id — run preview again"
        matched = True
    elif words or emoji:
        best = max(map(score, pool))
        if best > 0:
            pool = [s for s in pool if score(s) == best]       # только лучшие: «почти подходящий» бывает про другое
            matched = True
    if preview:
        sample = random.sample(pool, min(6, len(pool)))
        return (("Matching:" if matched else "Nothing exact by meaning, random ones:") + "\n"
                + "\n".join(f"id {sid(s)} {s.get('emoji', '')} — {s['desc']}" for s in sample) + "\nSend the one you want: sticker_send with id.")
    if not matched:   # случайный стикер не по настроению (фак после «я растаяла») хуже, чем никакого
        return ("No sticker fits the meaning — NOTHING was sent. Do not mention it; answer in words, with a gif "
                "(gif_send) or find a pack (sticker_find).")
    s = random.choice(pool)
    await ctx.act("choose_sticker", random.uniform(1.5, 4))      # «выбирает стикер…» — не мгновенно
    await ctx.channel.send_sticker(ctx.chat_id, s["pack"], s["idx"])
    ctx.db.add_message(ctx.chat_id, "out", f"[стикер: {s['desc']}]", relay=ctx.relay)
    ctx.db.set(f"sticker_sent:{ctx.chat_id}", time.time())
    return f"Sent (this is your answer; if there is nothing to add — exactly NO_REPLY): {s['desc']} {s.get('emoji', '')}"


@tool(access="owner")
async def sticker_pack_add(ctx, name: Annotated[str, "pack name or link t.me/addstickers/…"]) -> str:
    """Add a sticker pack to your catalog (when the owner sent a sticker from a pack you do not have yet)."""
    try:
        return await add_pack(ctx, name)
    except Exception as e:
        return f"Could not add the pack: {e}"


@hook("incoming", order=40)
async def sticker_incoming(ctx, msg):
    for m in re.finditer(r"(?:t\.me|telegram\.me)/addstickers/([A-Za-z0-9_]+)", msg.text or ""):
        try:
            await add_pack(ctx, m.group(1))
        except Exception:
            pass
    for md in msg.media:
        if md.kind != "sticker":
            continue
        pack, idx = md.meta.get("pack"), md.meta.get("index")
        cat = catalog(ctx)
        if pack and ctx.is_owner and pack not in cat["packs"]:
            try:
                await add_pack(ctx, pack)
                cat = catalog(ctx)
            except Exception:
                pass
        known = cat["packs"].get(pack, {}).get("stickers", [])
        if idx is not None and idx < len(known) and known[idx].get("desc"):
            md.meta["description"] = known[idx]["desc"]
        elif md.path:
            md.meta["description"] = await describe_bytes(ctx, open(md.path, "rb").read(), "image/webp")
    return None


async def describe_bytes(ctx, data: bytes, mime: str) -> str:
    url = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    try:
        r = await ctx.engine.llm.chat(ChatRequest(system=DESCRIBE_PROMPT, max_tokens=4000, messages=[
            {"role": "user", "content": [{"type": "text", "text": "Describe the sticker."}, {"type": "image_url", "image_url": {"url": url}}]}]),
            role="media")
        return " ".join(r.text.split())[:200]
    except LLMError:
        return ""


@every("2m")
async def describe_missing(ctx):
    """Фоном описывать стикеры без описания (по 5 за раз)."""
    cat = catalog(ctx)
    todo = [(n, i) for n, p in cat["packs"].items() for i, s in enumerate(p["stickers"]) if not s.get("desc") and not s.get("failed")][:5]
    for n, i in todo:
        img = await ctx.channel.sticker_image(n, i)
        desc = await describe_bytes(ctx, *img) if img else ""
        cat = catalog(ctx)
        st = cat["packs"][n]["stickers"][i]
        if desc:
            st["desc"] = desc
        else:
            st["failed"] = True
        ctx.db.set("stickers", cat)
