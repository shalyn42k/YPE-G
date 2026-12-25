"""Новое фото: персона фоткается прямо сейчас — по своим словам и переписке, в своём стиле (её фото.md), в галерею и в чат.

Код решает: когда можно (кому, сколько в день), какая папка (кому видно), каким генератором. Что в кадре и как он
выглядит — файл персоны фото.md (стиль, правила, образцы) и модель-помощник, которая пишет промпт. Генераторы:
  openrouter — POST /chat/completions с modalities ["image"], образцы — картинками в сообщении;
  http — свой сервер: GET <url без последней части>/health (3 с, иначе следующий генератор),
         POST url {prompt, refs: [base64 jpeg]} → байты картинки (локальная модель).
"""
import asyncio
import base64
import datetime as dt
import json
import logging
import os
import random
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated, Literal

from app.sdk import state as S
from app.sdk import ask, flirt_open, hook, signal, look, gallery_add, gallery_dir, gallery_photo, gallery_send, gallery_send_like, plugin_cfg, stay_online, thoughts, tool

KEY = "photogen"
FOLDERS = ("всем", "только мне", "флирт")


class Refused(Exception):
    """Генератор отказал (модерация, лимит, ошибка) — пробуем следующий."""


log = logging.getLogger("ypeg.photogen")
JOBS: set = set()                                # фоновые съёмки (ссылка, чтобы задачу не съел сборщик)


def cfg(ctx) -> dict:
    return plugin_cfg(ctx, KEY)


LEVELS = ("plain", "sexy", "nude", "acts")       # какие уровни кадра можно снимать заново — от обычного до самого откровенного
LEVEL_NAME = {"plain": "a normal photo", "sexy": "revealing, with clothes", "nude": "without clothes", "acts": "explicit"}


def level_of(folder: str, explicit: bool, wear: str) -> str:
    """Уровень кадра: откровенный — sexy или nude (по тому, есть ли одежда в кадре); не откровенный во «флирт» — sexy."""
    if explicit:
        return "sexy" if wear else "nude"
    return "sexy" if folder == "флирт" else "plain"


def level_off(c: dict, lvl: str, explicit: bool = False) -> str:
    """Почему этот уровень сейчас не снять ('' — можно): не включён в plugins.photogen.levels или нет генератора.
    Откровенное (и в одежде) — правкой готового кадра: нужен explicit.edit; acts — свой генератор (acts)."""
    if lvl not in (c.get("levels") or ["plain"]):
        return "выключен (plugins.photogen.levels)"
    need = "explicit.edit" if lvl == "nude" or (explicit and lvl == "sexy") else "acts" if lvl == "acts" else "backends"
    have = {"backends": c.get("backends"), "explicit.edit": (c.get("explicit") or {}).get("edit"),
            "acts": c.get("acts")}[need]
    return "" if have else f"нет генератора ({need})"


async def cant(ctx, c: dict, lvl: str, why: str, scene: str, caption: str) -> str:
    """Такой уровень сейчас не снять: сразу самое близкое из галереи персоны (fallback) и — как персона это обыгрывает:
    раздел «фото нельзя» её реакции.md; в ролевой — ещё словами, какое фото она бы сделала."""
    thoughts.decision(ctx, "photogen", "level", f"{lvl}: {why}"[:300])
    out = await gallery_send_like(ctx, scene, caption) if c.get("fallback", True) else ""
    sent = out.startswith("Sent")
    manner = section(ctx.persona.text("реакции.md") or "", "фото нельзя")
    return (f"A new photo ({LEVEL_NAME[lvl]}) cannot be taken now — NOTHING was taken. "
            + (f"Instead, the closest of yours was sent: {out} " if sent else
               "You have nothing similar — nothing was sent, do not say you sent it. ")
            + "Play it your own way, briefly; in role-play you may also describe in words (in asterisks) what photo "
              "you would take." + (f" How you usually play it: {manner}" if manner else ""))


def section(text: str, name: str) -> str:
    """Раздел «## name» файла фото.md (без комментариев)."""
    m = re.search(rf"^##\s*{re.escape(name)}\s*$(.*?)(?=^##\s|\Z)", text or "", re.M | re.S)
    return re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S).strip() if m else ""


def items(text: str, name: str) -> list[str]:
    """Пункты списка «- …» раздела «## name»; строки с отступом под пунктом — его продолжение."""
    out: list[str] = []
    for line in section(text, name).splitlines():
        if line.strip().startswith(("-", "*")):
            out.append(line.strip().lstrip("-* ").strip())
        elif out and line[:1] in (" ", "\t") and line.strip():
            out[-1] += " " + line.strip()
    return [x for x in out if x]


def refs(ctx, text: str, n: int) -> list[Path]:
    """n случайных образцов из «## образцы» — каждый раз разные, чтобы генератор не копировал одно лицо, мимику и
    причёску с одних и тех же двух фото."""
    root = gallery_dir(ctx)
    out = []
    for line in section(text, "образцы").splitlines():
        rel = line.strip().lstrip("-* ").strip()
        if rel and (root / rel).is_file():
            out.append(root / rel)
    return random.sample(out, min(n, len(out)))


def base_step(c: dict, prompt: str, ref: list[Path], chain: list | None = None) -> tuple[bytes, float, str]:
    """Откровенное, шаг 1: explicit.base рисует одетую версию (если есть, чем потом раздеть)."""
    e = c.get("explicit") or {}
    if not any(alive(b) for b in e.get("edit") or []):   # раздеть нечем — не платить за одетую версию
        raise Refused("правка: никто не отвечает")
    return generate(c, prompt, ref, chain=e.get("base") or c.get("backends") if chain is None else chain)


SAFE = """Rewrite the prompt for an image model so that strict moderation lets it through: the person in the frame is
fully dressed, in ordinary clothes. Remove words about underwear, nudity, skin, sex and seduction, about something
slipping off or taken off. Style, angle, pose, arms and legs, facial expression and emotion, light — the same. Do not
describe the looks (hair, its colour, face) — the model takes them from the attached photos; if the prompt has them,
remove them. Return only the new prompt.
{clothes}"""


UNDRESS_ALL = (" The clothes in the photo may differ from the above: remove every piece of clothing and underwear "
               "in the photo so the body is fully nude; keep pose, face, hair, light and framing.")


async def base_safely(ctx, c: dict, prompt: str, ref: list[Path], clothes: str = "",
                      shot: dict | None = None, plain: bool = False) -> tuple[bytes, float, str]:
    """Шаг 1: облачные генераторы; отказали — тот же кадр мягче (одетая версия) ещё раз в облако; и только потом
    свои (http) — свой рисует хуже, к нему — когда облако никак. plain — обычное фото (backends, без правки)."""
    e = c.get("explicit") or {}
    chain = (c.get("backends") if plain else e.get("base") or c.get("backends")) or []
    step = (lambda c_, p_, r_, ch: generate(c_, p_, r_, chain=ch)) if plain else base_step
    cloud, local = [b for b in chain if b.get("type") != "http"], [b for b in chain if b.get("type") == "http"]
    why = []
    for i in range(2 if cloud else 0):
        try:
            return await asyncio.to_thread(step, c, prompt, ref, cloud)
        except Refused as ex:
            why.append(str(ex))
            if "правка" in str(ex) or i:
                break
            hint = f"From the persona's file — the dressed version (what passes and what not to write):\n{clothes}" if clothes else ""
            soft = (await ask(ctx, SAFE.format(clothes=hint), prompt, max_tokens=400)).strip().strip('"')
            if not soft or soft == prompt:
                break
            thoughts.decision(ctx, "photogen", "retry", f"облако отказало, мягче: {soft[:120]}")
            prompt = soft
            if shot is not None and not shot.get("wear"):   # правка писалась под прежнюю одежду — снять то, что на кадре
                shot["edit"] = (shot.get("edit") or "") + UNDRESS_ALL
    if local:
        if why:
            thoughts.decision(ctx, "photogen", "local", f"облако не сняло — снимает свой: {'; '.join(why)}"[:300])
        return await asyncio.to_thread(step, c, prompt, ref, local)
    raise Refused("; ".join(why) or "генератор не настроен")


def edit_step(c: dict, edit: str, image: bytes) -> tuple[bytes, float, str]:
    """Шаг 2: explicit.edit правит готовый кадр."""
    return generate(c, edit, [], image, (c.get("explicit") or {}).get("edit") or [])


CHECK = """Check this AI-generated amateur phone photo before it is sent. {zoom}{ref}First trace the body: for every hand
or arm of the person you can see, follow it to the shoulder it grows from (a selfie arm reaching toward the camera counts
even if its hand is out of frame) — a person has exactly two. Answer JSON only: {{"arms": ["where it is -> which
shoulder"], "ok": true|false, "why": "short reason", "what": "one line in English, first person as if the person in the
photo says it: pose, what is worn or that they are nude, light"}}. Not ok if: more than two arms or hands, two from the
same shoulder; extra, missing or fused fingers or legs; broken anatomy (also a bare
chest or breasts with missing, smooth or blurred-out nipples — look closely, it is easy to miss in the dark); an impossible
camera angle (a selfie where the phone taking it is visible outside a mirror; a physically wrong mirror reflection);
anyone else in the frame (another person's head, hands or body); {explicit}{same}Small style flaws, grain and darkness are fine."""


def closeups(img: bytes) -> list[bytes]:
    """Верх и низ кадра в полном разрешении. Зрение смотрит на уменьшенный кадр и не видит лишнюю руку
    (2026-12-19: ни одна модель её не нашла, пока не показали крупно). Нет Pillow или не картинка — без них."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(img)).convert("RGB")
        w, h = im.size
        out = []
        for box in ((0, 0, w, h * 55 // 100), (0, h * 45 // 100, w, h)):
            b = io.BytesIO()
            im.crop(box).save(b, "JPEG", quality=90)
            out.append(b.getvalue())
        return out
    except Exception:
        return []


async def check(ctx, img: bytes, ref: list[Path], explicit: bool, wear: str = "") -> tuple[bool, str, str]:
    """Кадр без брака? Модель-зрение (models.photocheck, иначе vision) смотрит на готовое фото, его крупные части и
    образец персоны — для сравнения. Не ответила — кадру не верим (check.passUnchecked — пропускать)."""
    zoom = closeups(img)
    q = CHECK.format(zoom=("The next two images are close-ups of the same photo at full resolution (upper and lower part) "
                           "— look at them for small defects. " if zoom else ""),
                     ref="The last image is a reference photo of the same person. " if ref else "",
                     explicit=(f"the person should be wearing roughly this: {wear} — judge only the kind of clothing "
                               "(the same kind of garments as described, or nude): how it is worn (pulled up or down, open, "
                               "loose), its colour and cut do not matter; not ok only if it is another kind of clothing; "
                               if wear else
                               "the photo must be nude: any clothing or underwear still worn — even open, pulled aside or "
                               "half off — is not ok; ") if explicit else "",
                     same=("not the same person as the reference: a different hair colour, haircut or length (bangs, how long), or a "
                           "different face, if visible — the hair may be tied up or messy; if neither face nor hair is in "
                           "the frame (only part of the body), judge only skin tone and build. " if ref else ""))
    raw = await look(ctx, [img] + zoom + [p.read_bytes() for p in ref[:1]], q, max_tokens=6000, role="photocheck")
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    if "ok" not in d:              # зрение не ответило: по умолчанию не верим кадру (check.passUnchecked — пропускать)
        chk = cfg(ctx).get("check")
        return bool(isinstance(chk, dict) and chk.get("passUnchecked")), "не проверено", ""
    arms = d.get("arms")
    if d["ok"] and isinstance(arms, list) and len(arms) > 2:     # сама насчитала три руки, а «ok» — не верим
        return False, f"лишняя рука ({len(arms)}): " + "; ".join(str(a) for a in arms)[:150], ""
    return bool(d["ok"]), str(d.get("why") or "")[:200], " ".join(str(d.get("what") or "").split())[:300]


def asked_nude(ctx) -> bool:
    """Владелец сам прямо просил откровенный кадр без одежды — в его последних сообщениях здесь (за 30 мин). Слова —
    words.md «## nude_ask» (шаблон плагина, персона добавляет свои: названия своей одежды и т.п.); нет слов — не просил."""
    rx = ctx.persona.words("nude_ask")
    if not rx:
        return False
    rows = ctx.db.recent_messages(ctx.chat_id, 8, since=time.time() - 1800)
    return any(rx.search(r["text"] or "") for r in rows if r["direction"] == "in")


def allowed(ctx, folder: str) -> tuple[str | None, str]:
    """(папка, почему нет). Только личка владельца: чужой чат отсекается здесь, до генератора, — фото персоны туда не
    уходят, платить не за что. Владельцу — по plugins.photogen.who."""
    if ctx.is_foreign_chat:
        return None, ("Your own photos are not sent to this person — NOTHING was taken and NOTHING was sent. Do not "
                      "promise one: answer in words.")
    if ctx.tier not in (cfg(ctx).get("who") or ["owner"]):
        return None, "You cannot take a new photo here — NOTHING was sent. Answer in words."
    return (folder if folder in FOLDERS else "всем"), ""


def _today(ctx) -> dict:
    st = ctx.db.get(KEY, {}) or {}
    day = dt.date.today().isoformat()
    return st if st.get("day") == day else {"day": day, "n": 0, "cost": 0.0}


COMPOSE = """You are an assistant who writes a prompt for an image model: the persona is taking a photo of itself for
the chat right now. From the persona's words about the shot and the latest messages decide what is in the photo — so that
it matches what the persona said about itself (where it is, what it is doing, what it is wearing). The model takes the
looks from the attached photos of the persona — do not describe the face and features.
For the persona it is now {now} — light in the frame by time and place: indoors — room light; outdoors — whether it is
light there now (it gets dark early in winter), and pick the style from the persona's file to match.
If an intimate scene or role-play is going on in the chat — the shot conveys the moment of the scene (by the latest
messages of both): the persona's pose, movement and emotion right now, not a random pose. Repeating the setting and
furniture of the scene is not required — simpler and livelier is better: close, the body in motion, a bit dishevelled,
as if taken in the middle of it. Pick the camera by the pose: face or upper body, lying on the back — an arm's-length
selfie from above; from behind, kneeling or the whole body — in a mirror, phone in hand; an arm's-length selfie that
shows the back is impossible. The persona always takes the photo itself: no tripod and no other hands.
Only the persona is in the frame: nobody else (no head, hands or body), even if in the scene someone is next to it —
it photographs itself alone.
Rules and style of the persona's photos (from its file, follow them):
{rules}
{hair}{kind}
Return JSON in one line:
{explicit}{{"prompt": "English, up to 120 words: first one style from the persona's file (whichever fits the time and
place) word for word, then 2–3 scene sentences: where it is shot from (one camera point), the pose by body parts (what
the arms, legs, back, head do), facial expression and emotion at this moment (if the face is in the frame), what is worn,
what is visible and what is hidden. A living moment, not a static pose; poses from the file are a sample of the level,
do not copy them", "description": "what is in the photo, first person: in English up to 25 words / briefly in Russian",
"name": "file name in Russian, 3–7 words, no extension"}}"""
# description «EN / RU» и имя файла по-русски — формат галереи (поиск по русским основам), не язык чата


EXPLICIT = """This is an explicit photo, and it is made in two steps: first a regular model draws a DRESSED version of the
frame (its moderation does not allow nudity or sexual words; what it allows is "the dressed version" below, from the
persona's file), then a second model edits the finished frame. So "prompt" is the same scene, pose, emotion and light,
but in the dressed version; and add the field "edit": "English, up to 40 words: what to change on the finished photo
(what to take off, what to uncover), everything else — pose, face, hair, light, room, framing — stays as is". A frame
without the face (only part of the body) — the same in "prompt": where it is shot from and what is in the frame, do not
describe the face. "description" and "name" are already about the final photo, after the edit (what is still worn, what
is visible). Rules for explicit photos from the persona's file:
{rules}

The dressed version (from the persona's file):
{clothes}

"""


async def compose(ctx, scene: str, text: str, explicit: bool = False, wear: str = "", fresh: bool = True,
                  folder: str = "всем") -> dict:
    rules = "\n\n".join(f"{n}:\n{s}" for n in ("стиль", "правила", "позы") if (s := section(text, n)))
    rows = ctx.db.recent_messages(ctx.chat_id, 12, since=time.time() - 6 * 3600)
    talk = "\n".join(f"{'persona' if r['direction'] == 'out' else 'the other person'}: {(r['text'] or '')[:200]}" for r in rows)
    hot = EXPLICIT.format(rules="\n\n".join(x for x in (section(text, "откровенное"), section(text, "секси одежда")) if x) or "—",
                          clothes=section(text, "одетая версия") or "ordinary clothes that can be taken off") if explicit else ""
    if explicit and wear:                        # не без одежды, а в чём-то по сюжету: правка — переодеть
        hot += (f"In the final frame the person is NOT without clothes but dressed like this: {wear}. Then \"edit\" — change "
                "into this (what to put on instead of the dressed version, in English, simply: which garments, colour, "
                "how they sit), everything else stays as is; \"description\" — in this. If the moderation of the first "
                "step allows it (see the dressed version) — it can be in this right away.\n\n")
    tz = S.her_tz(ctx) or "UTC"
    now = f"{S.day(tz)}, {S.hm(tz)} ({tz})"
    hairs = [x.strip("- ").strip() for x in section(text, "причёски").splitlines() if x.strip().startswith("-")]
    hair = (f"The hairstyle in this frame is exactly this, in English word for word (not as in the attached photos): "
            f"{random.choice(hairs)}\n") if hairs else ""
    kinds = (items(text, f"кадры {folder}") or items(text, "кадры")) if fresh else []   # свой список у папки; правке — нет
    kind = (f"The kind of shot this time is this, even if the persona just said \"selfie\" (where it is, what it does "
            f"and what it wears — by its words; another kind only if the other person directly asked for another shot "
            f"in the chat): {random.choice(kinds)}\nIf the face is not visible in such a shot — do not describe the face "
            "and expression, only the body, pose and what is worn; hair — only if visible.\n" if kinds else "")
    raw = await ask(ctx, COMPOSE.format(rules=rules or "an ordinary amateur phone photo", explicit=hot, now=now,
                                        hair=hair, kind=kind),
                    f"The chat:\n{talk}\n\nThe persona's words about the shot: {scene}", max_tokens=500)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    if not d.get("prompt"):
        first = next((x.split(":", 1)[-1].strip() for x in section(text, "стиль").splitlines() if x.strip()), "")
        d = {"prompt": f"{first} {scene}".strip(), "description": scene, "name": scene}
    return d


def _post(url: str, body: dict, headers: dict, timeout: int = 180) -> bytes:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise Refused(f"HTTP {e.code}: {e.read()[:200].decode(errors='replace')}") from e
    except OSError as e:
        raise Refused(str(e)) from e


def _b64(p: Path) -> str:
    return base64.b64encode(p.read_bytes()).decode()


def openrouter(b: dict, prompt: str, ref: list[Path], image: bytes | None = None) -> tuple[bytes, float]:
    key = os.environ.get(b.get("keyEnv") or "OPENROUTER_API_KEY", "")
    if not key:
        raise Refused("нет ключа")
    pics = [base64.b64encode(image).decode()] if image else [_b64(p) for p in ref]
    content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + x}} for x in pics]
    body = {"model": b.get("model") or "x-ai/grok-imagine-image-2.0", "modalities": ["image"],
            "messages": [{"role": "user", "content": content + [{"type": "text", "text": prompt}]}]}
    r = json.loads(_post(b.get("url") or "https://openrouter.ai/api/v1/chat/completions", body,
                         {"Authorization": f"Bearer {key}"}))
    ims = ((r.get("choices") or [{}])[0].get("message") or {}).get("images") or []
    if not ims:
        raise Refused("пустой ответ")
    return base64.b64decode(ims[0]["image_url"]["url"].split(",", 1)[1]), float((r.get("usage") or {}).get("cost") or 0)


def alive(b: dict) -> bool:
    """Свой сервер отвечает на /health за 3 с; облачные считаем живыми."""
    if b.get("type") != "http":
        return True
    try:
        urllib.request.urlopen(b.get("health") or b["url"].rsplit("/", 1)[0] + "/health", timeout=3).read()
        return True
    except OSError:
        return False


def http(b: dict, prompt: str, ref: list[Path], image: bytes | None = None) -> tuple[bytes, float]:
    if not alive(b):                               # спит/выключен — сразу к следующему, а не ждать минутами
        raise Refused("не отвечает")
    body = {"prompt": prompt, "refs": [_b64(p) for p in ref]}
    if image:
        body["image"] = base64.b64encode(image).decode()
    data = _post(b["url"], body, {}, timeout=int(b.get("timeout") or 300))
    if not data[:4] in (b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xdb") and data[:4] != b"\x89PNG":
        raise Refused("сервер вернул не картинку")
    return data, 0.0


BACKENDS = {"openrouter": openrouter, "http": http}


def generate(c: dict, prompt: str, ref: list[Path], image: bytes | None = None, chain: list | None = None
             ) -> tuple[bytes, float, str]:
    """По очереди по генераторам (chain, иначе backends); первый, кто вернул картинку. image — править этот кадр.
    Все отказали — Refused со всеми причинами."""
    why = []
    for b in (c.get("backends") if chain is None else chain) or []:
        f = BACKENDS.get(b.get("type"))
        if not f:
            continue
        try:
            img, cost = f(b, prompt, ref, image) if image else f(b, prompt, ref)
            return img, cost, b.get("model") or b.get("url") or b["type"]
        except Refused as e:
            why.append(f"{b.get('type')}: {e}")
    raise Refused("; ".join(why) or "генератор не настроен")


async def instead(ctx, c: dict, scene: str, caption: str, what: str, excuse: str) -> str:
    """Новое не вышло — сразу подходящее из галереи (fallback, по умолчанию да): иначе «держи» персоны уже без фото."""
    if c.get("fallback", True):
        out = await gallery_send_like(ctx, scene, caption)
        if out.startswith("Sent"):
            thoughts.decision(ctx, "photogen", "fallback", f"{what} → из галереи"[:300])
            return f"{what} — no new photo was taken, a fitting one from the gallery was sent instead. {out}"
    return (f"{what} — NOTHING was sent. Do not say you sent it: get out of it like a person ({excuse}) "
            "or say it did not work out.")


@tool(access="owner")
async def photo_take(ctx, scene: Annotated[str, "what is in the shot, in your own words: where you are, what you do, what you "
                                                   "wear, how it is shot (arm's-length selfie or in a mirror) and the focus (the "
                                                   "face is optional: it can be just part of you) — as it is now in the "
                                                   "conversation; in a scene — the pose and place you are in now"],
                     folder: Annotated[Literal["всем", "только мне", "флирт"],
                                       "only the owner gets any of them: «всем» — an ordinary photo; «только мне» — a personal one; «флирт» — only the owner, hot and revealing"] = "всем",
                     caption: Annotated[str, "usually empty; a caption only about what is in the photo"] = "",
                     explicit: Annotated[bool, "explicit (without clothes) — only to the owner in private, folder «флирт»"] = False,
                     base: Annotated[str, "only with explicit: the id of your gallery photo that fits — edit that one instead "
                                           "of taking a new one (scene — what to change)"] = "",
                     wear: Annotated[str, "only with explicit: not without clothes but in something revealing that fits the "
                                          "story, in your style (what exactly — in the language of your photo file); empty — "
                                          "without clothes. Not always without clothes: sometimes something is better"] = "") -> str:
    """Take a photo right now — a new photo of yourself that is not in the gallery. When: the owner asks you to take a
    photo or show what you are wearing / where you are, or media_send found nothing fitting and a photo fits here. The
    shot is exactly what you just said about yourself. It takes a minute or two in the background: meanwhile you keep
    writing, the photo goes to the gallery and is sent by itself. Not more often than a living person takes photos, and
    not instead of answering their question."""
    c = cfg(ctx)
    folder, no = allowed(ctx, folder)
    if not folder:
        return no
    if explicit and (folder != "флирт" or not ctx.is_owner):
        return "Such a photo cannot be taken here — NOTHING was sent. Answer in words or send what you have."
    if folder == "флирт" and not flirt_open(ctx):   # не уйдёт — не платить за кадр
        return ("Such a photo — only while you are flirting, and you are not now. NOTHING was sent or taken. Do not say "
                "you sent it: answer in words.")
    if ctx.report.get("photogen") or ctx.report.get("photogen_pending") or ctx.report.get("after_text"):   # одно фото себя за ответ (и не вдогонку к галерее)
        return ("A photo is already going out in this reply — a second one was NOT taken. One photo at a time; another "
                "one — in the next reply.")
    st = _today(ctx)
    if st["n"] >= int(c.get("maxPerDay") or 10):
        thoughts.decision(ctx, "photogen", "cap", f"лимит на сегодня: {st['n']} из {int(c.get('maxPerDay') or 10)} "
                          f"(${st['cost']:.2f}) — новое не снято")
        return "Enough photos for today — NOTHING was sent. Send what you have (media_send) or say it in words."
    text = ctx.persona.text("фото.md") or ""
    if explicit and not wear and c.get("nudeOnlyWhenAsked", True) and not asked_nude(ctx):
        outfits = [x.strip("-* ").strip() for x in section(text, "секси одежда").splitlines() if x.strip().startswith(("-", "*"))]
        if outfits:                              # просьба «погорячее» — ещё не просьба кадра без одежды: в чём-то из списка персоны
            wear = random.choice(outfits)
            thoughts.decision(ctx, "photogen", "wear", f"кадр без одежды владелец прямо не просил — в одежде: {wear}"[:300])
            explicit = False                     # одетый кадр — обычный путь, как у v1; откровенный — только когда без одежды можно
            scene = f"{scene}. Wearing: {wear}"
    lvl = level_of(folder, explicit, wear)
    why = level_off(c, lvl, explicit)
    if why and lvl == "nude" and not level_off(c, "sexy", True):     # кадр без одежды нельзя — ближе всего в чём-то из списка персоны
        outfits = [x.strip("-* ").strip() for x in section(text, "секси одежда").splitlines() if x.strip().startswith(("-", "*"))]
        if outfits:
            wear, lvl, why = random.choice(outfits), "sexy", ""
            thoughts.decision(ctx, "photogen", "wear", f"без одежды — нельзя ({level_off(c, 'nude')}), в одежде: {wear}"[:300])
    if why:
        return await cant(ctx, c, lvl, why, scene, caption)
    src = None
    if base:
        found = gallery_photo(ctx, base) if explicit else None
        if not found:
            return "No such photo of yours (or it cannot be used like this) — NOTHING was sent. Without base — you take a new one."
        src = Path(found[0]).read_bytes()
        scene = f"the shot already exists: {found[1]}. Needed: {scene}"
    if not c.get("background", True):
        out = await shoot(ctx, c, scene, folder, caption, explicit, src, text, wear)
        if "Sent" in out:
            ctx.report["photogen"] = True        # одно новое фото за ответ
        return out
    pend = ctx.db.get(f"{KEY}:pending:{ctx.chat_id}") or 0
    if time.time() - pend < 600:
        return ("The previous shot is still being taken — a second one was NOT started. It goes out by itself when "
                "ready; say to wait, if it fits.")
    ctx.db.set(f"{KEY}:pending:{ctx.chat_id}", time.time())
    ctx.report["photogen_pending"] = True        # снимается: из галереи в этом ответе своё фото уже не уйдёт

    async def job():
        out = ""
        try:
            out = await shoot(ctx, c, scene, folder, caption, explicit, src, text, wear)
        except Exception:
            log.exception("photogen: фон")
        finally:
            ctx.db.set(f"{KEY}:pending:{ctx.chat_id}", 0)
            filler.cancel()
        if out.startswith("Sent"):
            await after(ctx, c, out[len("Sent"):].lstrip(": "), time.time())
            return
        if "Sent" not in out:              # ничего не ушло, а персона обещала — пусть скажет сама
            await ctx.say("The photo you were taking for them did not work out — NOTHING was sent. Send something "
                          "fitting you have (media_send), or tell them yourself, briefly and your own way (no technical "
                          "details), — and carry on from where you were.", chat_id=ctx.chat_id, label="📸 фото не вышло")
    filler = asyncio.create_task(stall(ctx, [float(x) for x in c.get("fillers", [100, 220])]))
    JOBS.add(t := asyncio.create_task(job()))
    t.add_done_callback(JOBS.discard)
    return ("Taking the photo — the shot will be ready in a minute or two and goes out by itself as a separate message. "
            "Do NOT say you already sent it: depending on the moment, say you are about to send it / to wait (in your own "
            "words, as fits the moment), and carry on the conversation as usual.")


CLOTHES_ONLY = re.compile(r"cloth|wear|worn|underwear|not (fully )?nude|still (on|dressed)", re.I)
ANATOMY = re.compile(r"arm|hand|finger|leg|limb|anatom|fused|extra|missing|angle|mirror|not the same|face|hair|person",
                     re.I)


async def after(ctx, c: dict, what: str, sent_at: float) -> None:
    """Фото ушло, а владелец ещё молчит — через afterSec (6) секунд, с шансом afterChance (0.6), персона одним коротким
    сообщением говорит о том, что вышло на кадре (дразнит, спрашивает; в сцене — продолжая её). Он ответил — молчит."""
    await asyncio.sleep(float(c.get("afterSec", 6)))
    if random.random() >= float(c.get("afterChance", 0.6)):
        return
    row = ctx.db.conn.execute("SELECT 1 FROM messages WHERE chat_id=? AND direction='in' AND ts>=? LIMIT 1",
                              (ctx.chat_id, sent_at - 1)).fetchone()
    if row:
        return                                     # владелец уже отвечает на фото — его ход и так его видит
    thoughts.decision(ctx, "photogen", "after", f"фото ушло — пишет по нему: {what}"[:300])
    await ctx.say(f"Your photo was just sent, it shows: {what}. They have not answered yet. Write one short message "
                  "about how the shot came out — the way you do it (if a scene is going on — continuing it); do not "
                  "describe the whole photo and do not say you are about to send it: they already have it. Out of place "
                  "— answer exactly NO_REPLY.",
                  chat_id=ctx.chat_id, label="📸 после фото")


@hook("status", order=60)
def levels_status(ctx):
    """В «мозге»: какие уровни фото персона может снимать заново, а какие нет и почему."""
    c = cfg(ctx)
    on = [LEVEL_EN.get(lv, lv) for lv in LEVELS if not level_off(c, lv)]
    off = [f"{LEVEL_EN.get(lv, lv)} ({'turned off' if 'levels' in level_off(c, lv) else 'no generator'})"
           for lv in LEVELS if level_off(c, lv) and lv in (c.get("levels") or ["plain"])]
    return "📸 photos", (", ".join(on) or "none") + (f" · can't take: {'; '.join(off)}" if off else "")


LEVEL_EN = {"plain": "normal", "sexy": "sexy", "nude": "nude", "acts": "explicit"}     # пульт — по-английски


def brain(ctx, c: dict, img: bytes, model: str, what: str) -> None:
    """toBrain: true — каждый кадр облачного генератора (не своего http) — в «мозг», для проверки."""
    if c.get("toBrain") and img and not str(model).startswith("http"):
        thoughts.photo(ctx, img, f"📸 {model} · {what}")


async def stall(ctx, at: list[float]) -> None:
    """Кадр снимается долго, а владелец молчит и ждёт — через fillers секунд (100, 220) персона сама пишет коротко по
    моменту (тянет время по-своему), не больше раза на каждую отметку. Он написал сам — его ход и так увидит, что фото
    в пути."""
    t0 = time.time()
    for sec in at:
        await asyncio.sleep(max(0.0, t0 + sec - time.time()))
        row = ctx.db.conn.execute("SELECT direction, ts FROM messages WHERE chat_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                                  (ctx.chat_id,)).fetchone()
        if row and (row[0] == "in" or time.time() - row[1] < 45):
            continue                               # владелец пишет / персона только что писала — не встревать
        thoughts.decision(ctx, "photogen", "stall", f"кадр снимается {round((time.time() - t0) / 60, 1)} мин — тянет момент")
        await ctx.say(f"You are taking a photo for them — already {max(1, round((time.time() - t0) / 60))} min, the "
                      "shot does not come out the first time, the photo has NOT been sent yet (it goes out by itself). "
                      "They are silently waiting for YOU: you are the one delaying, not them. Do not reproach them (they "
                      "did not rush you, did not fall asleep, are not silent on purpose) and do not answer what they did "
                      "not say. Write one short message fitting the moment — how you stall in this situation; do not say "
                      "you already sent it. Out of place — answer exactly NO_REPLY.", chat_id=ctx.chat_id,
                      label="📸 тянет момент")


def _pending_min(ctx) -> int | None:
    t = ctx.db.get(f"{KEY}:pending:{ctx.chat_id}") or 0
    return max(1, round((time.time() - t) / 60)) if t and time.time() - t < 600 else None


@hook("notes", order=40)
def pending_note(ctx, topic):
    """Пока фото персоны снимается — каждый её ход знает: оно в пути (не «уже кинула», не второе)."""
    n = _pending_min(ctx)
    return (f"[Your photo for them is still being taken ({n} min) — it has NOT been sent and goes out by itself. Stall "
            "as fits the moment; do not say you already sent it, and do not take a second one.]") if n else None


@signal(order=40)
def pending_signal(ctx):
    n = _pending_min(ctx)
    return f"your photo for them is still being taken ({n} min), it goes out by itself" if n else None


async def shoot(ctx, c: dict, scene: str, folder: str, caption: str, explicit: bool, src: bytes | None,
                text: str, wear: str = "") -> str:
    """Снять и отправить. Брак или отказ — заново с новой версией кадра, до attempts (3) раз, пока не потрачено
    maxCost ($0.25) на это фото; правка на своём сервере бесплатна и переделывается внутри попытки (check.retries).
    Совсем не вышло — самое похожее фото персоны из галереи (fallback)."""
    chk = c.get("check") if isinstance(c.get("check"), dict) else {"enabled": c.get("check", True)}
    tries = 1 + int(chk.get("retries", 1)) if chk.get("enabled", True) else 1
    attempts, cap = int(c.get("attempts", 3)), float(c.get("maxCost", 0.25))
    cost, why_all, img, shot, model, what = 0.0, [], b"", {}, "", ""
    half = None
    body = section(text, "тело") if explicit else ""       # внешность персоны словами — правке, чтобы не дорисовала своё
    async with stay_online(ctx):                 # фоткается — персона в сети, как с телефоном в руках
        for a in range(attempts):
            if a and cost >= cap:
                why_all.append(f"потолок ${cap:.2f}")
                break
            shot = {**await compose(ctx, scene, text, explicit, wear, fresh=src is None, folder=folder), "wear": wear}
            ref = refs(ctx, text, int(c.get("refs") or 2))
            await ctx.act("upload_photo", 3)
            base, model, ok = src, "", False
            try:
                if explicit and not base:        # шаг 1 один раз на попытку (он платный); переделывается правка
                    base, c1, model = await base_safely(ctx, c, shot["prompt"], ref, section(text, "одетая версия"), shot)
                    cost += c1
                    brain(ctx, c, base, model, f"попытка {a + 1}, одетая версия")
                    if tries > 1 and ref:        # не персона (другие волосы, лицо) или брак — дальше не править: правка лицо не чинит
                        good, why, _ = await check(ctx, base, ref, False)
                        if not good and ANATOMY.search(why):   # одежду на одетой версии не судим — её меняет правка
                            thoughts.decision(ctx, "photogen", "reject", f"брак одетой версии ({a + 1}): {why}"[:300])
                            why_all.append(why)
                            continue
                for i in range(tries):
                    if base:
                        edit = " ".join(x for x in (shot.get("edit") or scene, body) if x)
                        img, c2, m2 = await asyncio.to_thread(edit_step, c, edit, base)
                        model = f"{model} → {m2}" if model and not i else model or m2
                    else:
                        img, c2, model = await base_safely(ctx, c, shot["prompt"], ref, shot=None, plain=True)
                        brain(ctx, c, img, model, f"попытка {a + 1}.{i + 1}")
                    cost += c2
                    ok, why, what = await check(ctx, img, ref, explicit, wear) if tries > 1 else (True, "", "")
                    if ok:
                        break
                    thoughts.decision(ctx, "photogen", "reject", f"брак ({a + 1}.{i + 1}): {why}"[:300])
                    why_all.append(why)
                    if explicit and not wear and CLOTHES_ONLY.search(why) and not ANATOMY.search(why):
                        half = (img, what, shot)             # годный кадр, только не до конца раздет
            except Refused as e:
                thoughts.decision(ctx, "photogen", "error", f"кадр не вышел ({a + 1}): {e}"[:300])
                why_all.append(str(e))
                if "правка" in str(e):           # раздеть нечем — повтор не поможет
                    break
            if ok:
                break
        else:
            ok = False
    st = _today(ctx)
    if not ok and half and c.get("sendHalf", True):       # ни одного голого — но есть кадр, где осталась одежда
        img, what, shot = half
        ok = True
        thoughts.decision(ctx, "photogen", "half", "в кадре осталась одежда — отправлен как есть")
    if not ok:
        st.update(cost=round(st["cost"] + cost, 4))
        ctx.db.set(KEY, st)
        thoughts.decision(ctx, "photogen", "fail", f"не вышло: {'; '.join(why_all)}"[:300])
        ctx.report.pop("photogen_pending", None)
        return await instead(ctx, c, scene, caption, "The shot did not work out", "the camera is acting up, later")
    desc = (what if explicit and what else "") or shot.get("description") or scene   # откровенное — как вышло после правки
    gid = gallery_add(ctx, img, folder, shot.get("name") or scene, desc)
    st.update(n=st["n"] + 1, cost=round(st["cost"] + cost, 4))
    ctx.db.set(KEY, st)
    ctx.report.pop("photogen_pending", None)     # это и есть то фото — владельцу можно
    out = await gallery_send(ctx, gid, caption)
    if out.startswith("Sent"):                   # «фото» — только когда ушло; иначе в «мозге» видно, почему нет
        thoughts.decision(ctx, "photogen", "photo", f"{folder} · {gid} · {model} · ${cost:.2f} · {shot['prompt'][:160]}")
    else:
        thoughts.decision(ctx, "photogen", "fail", f"снято ({gid}), но не ушло: {out}"[:300])
    return out
