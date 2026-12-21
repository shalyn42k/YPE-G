"""Тренажёр реплик: пока включён, аккаунт персоны в личке с владельцем играет собеседника — сам начинает разговор на
разные темы (scenarios.md: утро, ночь, флирт, откровенное, спор, собеседнику плохо…) и продолжает, пока владелец
отвечает. Владелец пишет от лица персоны. Записываются только его ответы — в реплики.md папки персоны, парой
«собеседник → персона» (метки — те, что уже стоят в файле; у нового файла «ты → я»), раздел = тема:
  - ты: доброе / спишь? → я: не / кофе жду / а ты чё так рано
Ход потом берёт оттуда образцы манеры (core/chat/replicas.py).

Пока включён: чат владельца на паузе (персона сама ему не пишет и не отвечает), эти сообщения не попадают в её базу и
память. В личке: /next — новая тема сейчас, /stop — выключить. Пульт: «🎙 Тренажёр».
В любое время: /так <как надо> реплаем на сообщение персоны — пара «собеседник → как надо» в реплики.md, её ответ в
памяти заменён.
Настройки plugins.trainer: gapMin (5) — пауза между темами, hours ([9, 24]) — когда начинать (время владельца),
maxTopics (40) в день, lang ("ru"), idleMin (15) — тема считается законченной, если владелец столько молчит,
maxTurns (12) — после стольких ответов персоны собеседник сворачивает тему (через 3 — конец в любом случае).
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from pathlib import Path

from app.sdk import ask, every, hook, pause_chat, persona_file, plugin_cfg
from app.sdk import button as B
from app.sdk import state as S

# Темы, завязки, теги и указания собеседнику — в scenarios.md персоны (своего нет — нейтральный из persona/ плагина).
SCEN = "scenarios.md"
HINTS_ONLY = "Откровенное — только намёками, без описаний."
FILE = "реплики.md"
HERE = Path(__file__).parent
KEY = "trainer"
log = logging.getLogger("trainer")
QUIET_SEC = 3.5                     # владелец дописывает — ждём тишины
_tasks: dict[str, asyncio.Task] = {}
_pending: list[str] = []

HIM = """Ты — собеседник в переписке в Telegram с персоной {name} ({about}). Это тренировка: за персону пишет живой
человек, ты — только собеседник.
Ты пишешь ТОЛЬКО свои сообщения — от себя. Реплики персоны приходят тебе как сообщения собеседника; никогда не пиши
за персону, не продолжай её мысль от её лица и не пересказывай её ответы.
Как писать:
- Как живой человек в мессенджере, по образцам ниже: коротко, без кавычек, иногда опечатки.
- Сначала отреагируй на последнее сообщение персоны — по смыслу, по-человечески: посмеяться, удивиться, обидеться,
  отстать, переспросить, если непонятно. Не пропускай её слова мимо, чтобы гнуть своё.
- Не задавай вопрос в каждом ходе. Не повторяй уже заданный вопрос — нет ответа: отпусти или спроси иначе один раз.
- Не начинай сообщения с «ахаха» по привычке — смейся, только когда правда смешно, и по-разному.
- Держись завязки и не высасывай новые темы из пальца; тема выдохлась — сворачивай.
- Людей, которых назвала персона, не переименовывай; новых знакомых без нужды не выдумывай.
{inside}- Откровенное — только намёками, без описаний. Мем, фото, стикер — в скобках: «[мем: …]».
Верни строго JSON: {{"messages": ["…"], "end": false}}. end=true — если разговор сам естественно закончился
(попрощались, тебя отшили, тема выдохлась); тогда messages может быть пустым или с последней репликой."""


# --- состояние ------------------------------------------------------------------------------------------
def _him(ctx) -> str:
    """Кто персона для собеседника — из persona.json: имя, возраст; кто вы друг другу и ваши общие шутки —
    plugins.trainer (together, inside), иначе — стадия из memory/relationship.md. Слов конкретной персоны в коде нет."""
    c = cfg(ctx)
    name = c.get("herName") or ctx.cfg.get("persona.name", "она")
    age = ctx.cfg.get("persona.age")
    rel = c.get("together")
    if not rel:
        doc = ctx.persona.doc("memory/relationship.md")
        rel = f"ваши отношения: {doc.meta.get('stage_name')}" if doc and doc.meta.get("stage_name") else "вы давно общаетесь"
    about = ", ".join(x for x in ((f"{age}" if age else ""), rel) if x)
    inside = "".join(f"- {x}\n" for x in (c.get("inside") or []) if x)
    return HIM.format(name=name, about=about, inside=inside)


def cfg(ctx) -> dict:
    c = {"gapMin": 5, "hours": [9, 24], "maxTopics": 40, "lang": "ru", "idleMin": 15, "maxTurns": 12}
    c.update(plugin_cfg(ctx, "learning") or {})
    return c


def _st(ctx) -> dict:
    return ctx.db.get(KEY, {}) or {}


def _save(ctx, st: dict) -> None:
    ctx.db.set(KEY, st)


LINE_OPT = re.compile(r"^!\s*(«[^»]+»|[^:]+?)\s*:\s*(.*)$")


def library(ctx=None) -> dict[str, dict]:
    """Сценарии тренажёра из scenarios.md персоны (нет своего — нейтральный из persona/ плагина). Под «## тема»:
    «> …» — подсказка владельцу; «! tags: flirt, scene, private» — флирт уместен / ролевая сцена (вдвое длиннее,
    откровенность — из указаний темы) / реплики темы только в личке с владельцем; «! partner: …» — указание модели,
    которая играет собеседника; «! «начало завязки»: …» — указание, если завязка так начинается; «! time: 08:40» — час
    сцены; «! en: …» — имя темы в пульте; остальные строки — завязки."""
    body = (ctx.persona.text(SCEN) if ctx is not None and getattr(ctx, "persona", None) else "") or \
        (HERE / "persona" / SCEN).read_text(encoding="utf-8")
    out: dict[str, dict] = {}
    for m in re.finditer(r"^##\s*(.+?)\s*\n(.*?)(?=^##\s|\Z)", body, re.M | re.S):
        t = {"seeds": [], "hint": [], "tags": set(), "say": [], "by_seed": {}, "time": "", "en": ""}
        for x in (line.strip() for line in m.group(2).splitlines()):
            if not x or x.startswith("#"):
                continue
            if x.startswith(">"):
                t["hint"].append(x[1:].strip())
            elif o := LINE_OPT.match(x):
                k, v = o.group(1).strip(), o.group(2).strip()
                if k == "tags":
                    t["tags"] = {w.strip().lower() for w in v.split(",") if w.strip()}
                elif k == "partner":
                    t["say"].append(v)
                elif k in ("time", "en"):
                    t[k] = v
                elif k.startswith("«"):
                    t["by_seed"][k.strip("«»")] = v
            else:
                t["seeds"].append(x)
        if t["seeds"]:
            out[m.group(1).strip()] = t
    return out


def scenarios(ctx=None) -> dict[str, list[str]]:
    return {k: v["seeds"] for k, v in library(ctx).items()}


def hints(ctx=None) -> dict[str, str]:
    """Подсказка владельцу по теме — строки «> …» под заголовком темы в scenarios.md."""
    return {k: " ".join(v["hint"]) for k, v in library(ctx).items()}


def header(ctx, topic: str, seed: str) -> str:
    """Что сейчас играем — первой строкой темы в чат тренажёра (мимо базы персоны)."""
    h = hints(ctx).get(topic, "")
    return f"🎬 Тема: {topic} — {seed}" + (f"\nКак играть: {h}" if h else "") + "\n(отвечай за персону; /next — другая тема, /stop — стоп)"


def count(ctx) -> int:
    return len(re.findall(r"^- ", ctx.persona.text(FILE) or "", re.M))


def by_topic(ctx) -> dict[str, int]:
    """Сколько пар записано по каждой теме (разделы ## реплики.md)."""
    out, cur = {}, None
    for line in (ctx.persona.text(FILE) or "").splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
        elif line.startswith("- ") and cur:
            out[cur] = out.get(cur, 0) + 1
    return out


LABELS = ("ты", "я")             # метки нового файла: собеседник и сама персона (у старых файлов — свои, например «он → она»)
PAIR = re.compile(r"^-\s*([^\s:→/()][^:→/()]{0,23}):.*?→\s*([^\s:→/()][^:→/()]{0,23}):", re.M)
FIRST = re.compile(r"^-\s*(\([^)]{1,24}\))\s*[^\s:→/()][^:→/()]{0,23}:", re.M)


def _entry(body: str, his: list[str], she: list[str]) -> str:
    """Строка пары теми же метками, что уже стоят в файле (первая пара в нём); пустой файл — LABELS."""
    m, f = PAIR.search(body), FIRST.search(body)
    a, b = (m[1].strip(), m[2].strip()) if m else LABELS
    first = f[1] if f else "(начало)"
    return (f"- {a}: {' / '.join(his)} → " if his else f"- {first} ") + f"{b}: " + " / ".join(she)


def save(ctx, topic: str, his: list[str], she: list[str], cont: bool = False) -> str:
    """Пара «собеседник → персона» в реплики.md, раздел ## <тема>. cont — персона дописала, а собеседник не ответил: к
    прошлой записи."""
    p = persona_file(ctx, FILE)
    body = p.read_text(encoding="utf-8") if p.exists() else (
        "# Реплики — как персона на самом деле пишет\n\nНастоящие ответы (тренажёр). Ход берёт отсюда образцы манеры.\n"
        f"Формат: «- {LABELS[0]}: … → {LABELS[1]}: …», пузыри через « / ». Метки можно сменить на свои. "
        "Править можно руками.\n")
    entry = _entry(body, his, she)
    head = f"## {topic}"
    if cont and head in body:
        i = body.index(head) + len(head)
        nxt = body.find("\n## ", i)
        sec = body[i:len(body) if nxt < 0 else nxt]
        last = sec.rstrip("\n").rsplit("\n", 1)[-1]
        if last.startswith("- "):
            entry = last + " / " + " / ".join(she)
            body = body[:i] + sec.replace(last, entry, 1) + (body[nxt:] if nxt >= 0 else "")
            p.write_text(body, encoding="utf-8")
            return entry
    if head in body:
        i = body.index(head) + len(head)
        nxt = body.find("\n## ", i)
        end = len(body) if nxt < 0 else nxt
        body = body[:end].rstrip("\n") + "\n" + entry + "\n" + body[end:]
    else:
        body = body.rstrip("\n") + f"\n\n{head}\n{entry}\n"
    p.write_text(body, encoding="utf-8")
    ctx.db.event("trainer", topic=topic, n=len(she))
    return entry


# --- собеседник ------------------------------------------------------------------------------------------
def his_voice(ctx, k: int = 25) -> list[str]:
    """Как пишет сам владелец — его настоящие сообщения персоне (короткие, текст)."""
    rows = ctx.db.conn.execute("SELECT text FROM messages WHERE chat_id=? AND direction='in' AND text!='' "
                               "ORDER BY ts DESC LIMIT 600", (ctx.cfg.owner_id,)).fetchall()
    lang = cfg(ctx)["lang"]
    xs = [" ".join(r["text"].split()) for r in rows if 2 <= len(r["text"]) <= 80 and not r["text"].startswith(("[", "/"))
          and bool(re.search(r"[а-яё]", r["text"], re.I)) == (lang == "ru")]
    random.shuffle(xs)
    return xs[:k]


def parse(text: str) -> tuple[list[str], bool]:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else {}
    except ValueError:
        j = {}
    msgs = [" ".join(str(x).split())[:300] for x in (j.get("messages") or []) if str(x).strip()][:4]
    return msgs, bool(j.get("end"))


def exchanges(st: dict) -> int:
    """Сколько раз персона ответила в этой теме (её пачка = один обмен)."""
    d = st.get("dialog", [])
    return sum(1 for i, x in enumerate(d) if x["w"] == "she" and (i == 0 or d[i - 1]["w"] != "she"))


YOU_TAG = re.compile(r"^\s*(ты|я|он|она|he|she)\s*:\s*", re.I)
LAUGH = re.compile(r"^\W*(а?ха){2,}|^\W*хах", re.I)


def clean(msgs: list[str], name: str = "") -> list[str]:
    """Ход собеседника без чужих строк: «персона: …» / «<имя>: …» (модель продолжила за персону) — выкинуть, метку
    «ты:» — снять."""
    she = re.compile(r"^\s*(персона|persona" + (f"|{re.escape(name)}" if name else "") + r")\s*:", re.I)
    return [YOU_TAG.sub("", m) for m in msgs if not she.match(m) and YOU_TAG.sub("", m).strip()]


def history(dialog: list[dict]) -> list[dict]:
    """Переписка по ролям: собеседник — assistant (в его же формате JSON), персона — user. Подряд одного — одним
    сообщением."""
    out: list[dict] = []
    for d in dialog:
        role = "assistant" if d["w"] == "he" else "user"
        if out and out[-1]["role"] == role:
            out[-1]["_t"].append(d["t"])
        else:
            out.append({"role": role, "_t": [d["t"]]})
    return [{"role": o["role"], "content": json.dumps({"messages": o["_t"], "end": False}, ensure_ascii=False)
             if o["role"] == "assistant" else "\n".join(o["_t"])} for o in out]


def turn_notes(dialog: list[dict], rnd=random) -> str:
    """Подсказки на этот ход: сколько сообщений, какие вопросы уже были, не залип ли собеседник на «ахаха»."""
    his = [d["t"] for d in dialog if d["w"] == "he"]
    n = rnd.choices([1, 2, 3], weights=[50, 35, 15])[0]
    out = [f"В этот раз — {n} сообщени{'е' if n == 1 else 'я'}" + (" (коротко)." if n == 1 else ".")]
    asked = [q for q in his if "?" in q][-6:]
    if asked:
        out.append("Твои вопросы уже были (не повторяй): " + " | ".join(asked))
    if sum(bool(LAUGH.match(h)) for h in his[-4:]) >= 2:
        out.append("Последние твои сообщения начинались со смеха — сейчас без «ахаха».")
    return "\n".join(out)


async def his_turn(ctx, st: dict) -> tuple[list[str], bool]:
    dialog = st.get("dialog", [])[-30:]
    lib = library(ctx).get(st.get("topic", ""), {})
    rp = "scene" in lib.get("tags", ())
    n, cap = exchanges(st), int(cfg(ctx)["maxTurns"]) * (2 if rp else 1)   # сцена длиннее обычного разговора
    wrap = ("" if n < cap else
            "Разговор уже длинный — сворачивай естественно (дела, спать, «ладно позже напишу»), можно последней "
            "репликой; end=true.\n" if n < cap + 2 else "Заканчивай разговор этим ходом: end=true.\n")
    tz = S.his_tz(ctx)
    mood = ("Флирт тут уместен — по завязке.\n" if "flirt" in lib.get("tags", ()) else
            "Это НЕ флирт: обычный разговор по завязке — без комплиментов, подкатов, «скучаю», намёков и ласковых "
            "прозвищ. Начнёт флиртовать персона — можешь коротко подыграть и вернуться к теме.\n")
    seed = str(st.get("seed", ""))
    mood += "".join(x + "\n" for x in lib.get("say", []))
    mood += "".join(v + "\n" for k, v in lib.get("by_seed", {}).items() if seed.startswith(k))
    when = lib.get("time") or ("23:50" if rp else S.hm(tz))
    prev = st.get("prev") or {}
    past = ("Чем кончился ваш прошлый разговор сегодня (персона может припомнить — ты помнишь):\n"
            + "\n".join(prev.get("lines", [])) + "\n\n") if prev.get("lines") and time.time() - prev.get("at", 0) < 12 * 3600 else ""
    him = _him(ctx)
    him = him.replace(HINTS_ONLY, "Насколько откровенно — по указаниям темы.") if rp else him
    side = {"f": "Ты играешь девушку.\n", "m": "Ты играешь парня.\n"}.get(st.get("his"), "")   # выбор владельца перед стартом
    system = ((him + "\n" + side + "\n" + f"Сейчас у тебя {when}, {S.weekday(tz)} (это время сцены — не спорь с ним). "
                f"Тема: {st.get('topic', '')}. Завязка: {st.get('seed', '')}.\n" + mood
                + ("Язык: английский.\n" if cfg(ctx)["lang"] == "en" else ""))
              + past + "Как ты пишешь (твои настоящие сообщения): " + " | ".join(his_voice(ctx)) + "\n\n"
              + "На этот ход:\n" + turn_notes(dialog) + "\n" + wrap)
    hist = history(dialog)
    user = "" if hist and hist[-1]["role"] == "user" else ("(персона молчит — продолжай или заканчивай)" if hist else "Начни разговор.")
    msgs, end = [], False
    for tokens in (400, 700):                            # кривой/пустой/обрезанный ответ — ещё раз, с запасом токенов
        raw = await ask(ctx, system, user, max_tokens=tokens, role="trainer", history=hist)
        msgs, end = parse(raw)
        msgs = clean(msgs, ctx.cfg.get("persona.name", ""))
        if msgs or end:
            break
        log.warning("тренажёр: собеседник ответил не по формату (%s ток.): %r", tokens, (raw or "")[:300])
    return msgs, end or n >= cap + 3                     # страховка: тема не тянется бесконечно


async def _send(ctx, msgs: list[str]) -> None:
    owner = ctx.cfg.owner_id
    for t in msgs:
        await ctx.engine.act(owner, "typing", random.uniform(1.0, 2.5))
        await ctx.channel.send_text(owner, t)            # мимо базы персоны: в память не идёт


def pick_seed(pool: list[tuple[str, str]], done: dict[str, int], rnd) -> tuple[str, str]:
    """Сначала тема — чем меньше по ней уже реплик, тем чаще (1 / (1 + пар)), потом завязка в ней наугад.
    Иначе выпадало по числу завязок, и слабые темы («собеседнику плохо», «спор») почти не набирались."""
    topics = sorted({t for t, _ in pool})
    t = rnd.choices(topics, weights=[1 / (1 + done.get(x, 0)) for x in topics])[0]
    return rnd.choice([p for p in pool if p[0] == t])


async def start_topic(ctx, topic: str | None = None) -> bool:
    st = _st(ctx)
    sc = scenarios(ctx)
    recent = st.get("recent", [])
    pool = [(t, s) for t, ss in sc.items() if not topic or t == topic for s in ss if s not in recent] or \
           [(t, s) for t, ss in sc.items() for s in ss]
    t, seed = pick_seed(pool, by_topic(ctx), random)
    if st.get("topic") and not st.get("answered"):
        st["ignored"] = st.get("ignored", 0) + 1         # прошлую тему владелец не подхватил — следующую позже
    day = time.strftime("%Y-%m-%d")
    if st.get("dialog") and st.get("answered"):         # прошлая тема — собеседнику в память: он может к ней вернуться
        st["prev"] = {"topic": st.get("topic"), "at": st.get("last", 0),
                      "lines": [f"{'ты' if d['w'] == 'he' else 'персона'}: {d['t']}" for d in st["dialog"][-14:]]}
    st.update(topic=t, seed=seed, dialog=[], answered=False, ended=False, started=time.time(), last=time.time(),
              recent=(recent + [seed])[-12:], topics=(st.get("topics", 0) + 1) if st.get("day") == day else 1, day=day)
    _save(ctx, st)
    msgs, _ = await his_turn(ctx, st)
    if not msgs:
        return False
    st["dialog"] = [{"w": "he", "t": m} for m in msgs]
    _save(ctx, st)
    await ctx.channel.send_text(ctx.cfg.owner_id, header(ctx, t, seed))   # служебное — не в диалог и не в базу персоны
    await _send(ctx, msgs)
    return True


async def _answer(ctx) -> None:
    """Пачка владельца от лица персоны: дождаться тишины → записать пару → собеседник отвечает."""
    owner = ctx.cfg.owner_id
    while True:
        await asyncio.sleep(QUIET_SEC)
        t0 = time.time()
        while time.time() - t0 < 60 and await ctx.channel.is_typing(owner):
            await asyncio.sleep(1.0)
        if not await ctx.channel.is_typing(owner):
            break
    she = [x for x in _pending if x]
    _pending.clear()
    st = _st(ctx)
    if not she or not st.get("on"):
        return
    dialog = st.get("dialog", [])
    his = []
    for d in reversed(dialog):                       # реплики собеседника после прошлого ответа персоны
        if d["w"] != "he":
            break
        his.insert(0, d["t"])
    cont = not his and any(d["w"] == "she" for d in dialog)
    save(ctx, st.get("topic") or "разное", his, she, cont=cont)
    dialog += [{"w": "she", "t": x} for x in she]
    st.update(dialog=dialog, answered=True, ignored=0, last=time.time())
    _save(ctx, st)
    msgs, end = await his_turn(ctx, st)                  # собеседник уже попрощался, а персона пишет дальше — разговор продолжается
    st = _st(ctx)
    st["dialog"] = st.get("dialog", []) + [{"w": "he", "t": m} for m in msgs]
    st.update(ended=end, last=time.time())
    _save(ctx, st)
    await _send(ctx, msgs)


# --- хуки -----------------------------------------------------------------------------------------------
def _spawn(name: str, coro) -> None:
    t = _tasks.get(name)
    if t and not t.done():
        t.cancel()
    task = asyncio.get_running_loop().create_task(coro)
    task.add_done_callback(_log_crash)
    _tasks[name] = task


def _log_crash(task: asyncio.Task) -> None:
    """Ошибка внутри фоновой задачи тренажёра — в лог, а не молча (иначе собеседник просто замолкает)."""
    if not task.cancelled() and task.exception():
        log.error("тренажёр упал", exc_info=task.exception())


# --- /так: правка в живом чате ------------------------------------------------------------------------------
FIX = re.compile(r"^\s*/(так|fix)\b\s*", re.I)
TOPIC_PICK = """Ниже — сообщение собеседника персоне и её ответ. Выбери тему из списка — одну, ровно как написано в списке.
Ничего не подходит — верни «из живого чата». Только название темы.
Темы: {topics}"""


def _around(ctx, her_id: int) -> tuple[list[str], list[str]] | None:
    """Ответ персоны, в котором сообщение her_id (её сообщения подряд), и сообщения собеседника перед этим ответом."""
    rows = ctx.db.conn.execute("SELECT tg_id, direction, text FROM messages WHERE chat_id=? ORDER BY ts, id",
                               (ctx.cfg.owner_id,)).fetchall()
    at = next((i for i, r in enumerate(rows) if r["tg_id"] == her_id and r["direction"] == "out"), None)
    if at is None:
        return None
    i = at
    while i > 0 and rows[i - 1]["direction"] == "out":
        i -= 1
    j = at
    while j + 1 < len(rows) and rows[j + 1]["direction"] == "out":
        j += 1
    k = i
    while k > 0 and rows[k - 1]["direction"] == "in":
        k -= 1
    his = [r["text"] for r in rows[k:i] if (r["text"] or "").strip() and not FIX.match(r["text"])][-6:]
    she = [r["text"] for r in rows[i:j + 1] if (r["text"] or "").strip()]
    return his, she


def re_entry(ctx, topic: str, old: str, his: list[str], she: list[str]) -> str:
    """Запись old в реплики.md заменить парой «собеседник → персона» (там же, где была); не нашлась — новой записью в тему."""
    p = persona_file(ctx, FILE)
    body = p.read_text(encoding="utf-8") if p.exists() else ""
    entry = _entry(body, his, she)
    lines = body.split("\n")
    if old and old in lines:
        lines[lines.index(old)] = entry
        p.write_text("\n".join(lines), encoding="utf-8")
        return entry
    return save(ctx, topic, his, she)


def forget_answer(ctx, she: list[str], better: list[str]) -> bool:
    """В памяти персоны (стенограмма разговора) её ответ заменить правильным: дальше она «помнит», что ответила так."""
    rows = ctx.db.conn.execute("SELECT id, msg FROM history WHERE chat_id=? ORDER BY id DESC LIMIT 60",
                               (ctx.cfg.owner_id,)).fetchall()
    probe = [x for x in she if not x.startswith("[")] or she
    for r in rows:
        m = json.loads(r["msg"])
        if m.get("role") == "assistant" and isinstance(m.get("content"), str) and any(x and x in m["content"] for x in probe):
            m["content"] = "\n\n".join(better)
            ctx.db.conn.execute("UPDATE history SET msg=? WHERE id=?", (json.dumps(m, ensure_ascii=False), r["id"]))
            ctx.db.conn.commit()
            return True
    return False


async def fix_reply(ctx, msg) -> str:
    """/так <как надо> реплаем на сообщение персоны: пара «собеседник → как надо» в реплики.md, её ответ в памяти — заменён."""
    better = [b.strip() for b in re.split(r"\s+/\s+|\n+", FIX.sub("", msg.text or "", 1)) if b.strip()]
    if not better:
        return "✍️ /так <как надо ответить> — реплаем на сообщение персоны"
    if not msg.reply_to:
        return "✍️ ответь этим реплаем на сообщение персоны, которое надо поправить"
    got = _around(ctx, msg.reply_to)
    if not got:
        return "✍️ сообщение не найдено — нужен реплай на сообщение персоны в этом чате"
    his, she = got
    st = _st(ctx)
    last = st.get("last_fix") or {}
    if last.get("she") == she and time.time() - last.get("ts", 0) < 600:        # ещё /так на тот же ответ — дописать
        both = last["better"] + better
        entry = re_entry(ctx, last["topic"], last["entry"], his, both)
        forgot = forget_answer(ctx, last["better"], both)
        st["last_fix"] = {**last, "better": both, "entry": entry, "ts": time.time()}
        _save(ctx, st)
        ctx.db.event("fix_reply", topic=last["topic"], was=" / ".join(she)[:200], now=" / ".join(both)[:200])
        return f"✍️ дописано к прошлой правке ({last['topic']})" + ("" if forgot else " · в памяти ответ не найден")
    topics = sorted(set(by_topic(ctx)) | set(scenarios(ctx)))
    topic = (await ask(ctx, TOPIC_PICK.format(topics=", ".join(topics)),
                       f"Собеседник: {' / '.join(his) or '(начало — персона)'}\nПерсона: {' / '.join(better)}", max_tokens=30)).strip().strip("«»\"'. ")
    if topic not in topics:
        topic = "из живого чата"
    entry = save(ctx, topic, his, better)
    forgot = forget_answer(ctx, she, better)
    st = _st(ctx)
    st["last_fix"] = {"she": she, "topic": topic, "better": better, "entry": entry, "ts": time.time()}
    _save(ctx, st)
    ctx.db.event("fix_reply", topic=topic, was=" / ".join(she)[:200], now=" / ".join(better)[:200])
    return f"✍️ в реплики ({topic})" + ("" if forgot else " · в памяти ответ не найден")


@hook("incoming", order=0)
async def take_owner(ctx, msg):
    """Пока тренажёр включён: личка владельца — его, а не персоны. Сообщения не пишутся в базу и не идут в ход.
    /так — в любое время: правка ответа персоны (только владелец, только в личке)."""
    if msg.is_group or msg.chat_id != ctx.cfg.owner_id or msg.sender_id != ctx.cfg.owner_id:
        return None
    if FIX.match(msg.text or ""):
        await ctx.channel.send_text(ctx.cfg.owner_id, await fix_reply(ctx, msg))
        return "drop"
    if not _st(ctx).get("on"):
        return None
    text = (msg.text or "").strip()
    if text.lower() in ("/next", "/дальше"):
        _spawn("topic", start_topic(ctx))
        return "drop"
    if text.lower() in ("/stop", "/стоп"):
        set_on(ctx, False)
        await ctx.channel.send_text(ctx.cfg.owner_id, f"🎙 тренажёр выключен · {count(ctx)} реплик")
        return "drop"
    if not text and msg.media:
        md = msg.media[0]
        name = {"sticker": "стикер", "animation": "гифка", "photo": "фото", "video": "видео", "voice": "голосовое"}.get(md.kind, md.kind)
        text = f"[{name}{' ' + md.meta['emoji'] if md.meta.get('emoji') else ''}]"
    _pending.append(text)
    _spawn("answer", _answer(ctx))
    return "drop"


@every("1m")
async def trainer_tick(ctx):
    """Новая тема: прошлая закончилась или владелец молчит idleMin; пауза gapMin (растёт, если темы игнорит); часы владельца."""
    st = _st(ctx)
    if not st.get("on") or any(t and not t.done() for t in _tasks.values()):
        return
    c = cfg(ctx)
    lo, hi = c["hours"]
    if not lo <= S.hour_in(S.his_tz(ctx)) < hi:
        return
    if st.get("day") == time.strftime("%Y-%m-%d") and st.get("topics", 0) >= c["maxTopics"]:
        return
    idle = (time.time() - st.get("last", 0)) / 60
    over = st.get("ended") or idle >= c["idleMin"] or not st.get("topic")
    gap = min(c["gapMin"] * 2 ** st.get("ignored", 0), 180)
    if over and idle >= gap and S.can_initiate(ctx, ctx.cfg.owner_id, "trainer")[0]:
        await start_topic(ctx)


def set_on(ctx, on: bool, his: str | None = None) -> None:
    st = _st(ctx)
    st.update(on=on)
    if his:
        st.update(his=his)                       # за кого играет собеседник: m — мужской род, f — женский
    if not on:
        st.update(topic=None, dialog=[], ended=True)
    _save(ctx, st)
    pause_chat(ctx, ctx.cfg.owner_id, on)


# --- пульт (по-английски) -------------------------------------------------------------------------------------
def _t(ctx, topic: str) -> str:
    """Тема для пульта: имя из «! en: …» в scenarios.md, иначе как есть."""
    return "from the live chat" if topic == "из живого чата" else (library(ctx).get(topic, {}).get("en") or topic)


def _lines(n: int) -> str:
    return f"{n} line{'' if n == 1 else 's'}"


@hook("menu")
def menu_button(ctx):
    on = _st(ctx).get("on")
    return [B(f"🎙 Trainer: {'▶️ running' if on else 'off'} · {_lines(count(ctx))}", "tr:menu", "primary" if on else None)]


def screen(ctx):
    st, c = _st(ctx), cfg(ctx)
    on = st.get("on")
    done, names = by_topic(ctx), list(scenarios(ctx))
    left = [t for t in names if t not in done]
    head = (f"<b>🎙 Trainer</b> · {'▶️ running' if on else 'off'}\n"
            f"{_lines(count(ctx))} recorded · {len(names)} topics" + (f", {len(left)} not tried yet" if left else ""))
    if st.get("his"):
        head += f"\nthe other side: {'a girl' if st['his'] == 'f' else 'a guy'}"
    if on and st.get("topic"):
        head += f"\n\nnow: <b>{_t(ctx, st['topic'])}</b>" + (f"\n<i>{st.get('seed')}</i>" if st.get("seed") else "")
    rows = sorted(((_t(ctx, t), n) for t, n in done.items()), key=lambda x: -x[1]) + [(_t(ctx, t), 0) for t in left]
    w = max([len(t) for t, _ in rows] or [0])
    table = "<pre>" + "\n".join(f"{t.ljust(w)}  {n if n else '—'}" for t, n in rows) + "</pre>" if rows else ""
    how = ("<blockquote expandable>How it works: while the trainer runs, the persona's account in your DM plays the other side — "
           "starts a topic and keeps going while you answer as the persona. Only your answers are saved (реплики.md). The persona "
           f"doesn't write anyone meanwhile, and none of it goes to its memory. A new topic comes {c['gapMin']} min after the last one ends (or "
           f"after {c['idleMin']} min of silence), between {c['hours'][0]}:00 and {c['hours'][1]}:00. In the DM: /next — new "
           "topic, /stop — turn off; /так as a reply — fix the persona's answer any time.</blockquote>")
    kb = [[B("⛔ Turn off", "tr:off", "danger") if on else B("▶️ Turn on", "tr:on", "success")]]
    kb.append([B("🔀 New topic", "tr:next", "primary"), B("📋 Pick a topic ›", "tr:topics")] if on
              else [B("📋 Pick a topic ›", "tr:topics")])
    kb.append([B("‹ Menu", "main")])
    return "\n\n".join(x for x in (head, table, how) if x), kb


@hook("panel")
def on_press(ctx, data: str):
    if not data.startswith("tr:"):
        return None
    what, _, arg = data[3:].partition(":")
    if what == "on" and arg not in ("m", "f"):     # перед стартом — в каком роде играет собеседник
        return ("<b>🎙 Who writes to the persona in the trainer?</b>\nwho the other side plays",
                [[B("👦 A guy", "tr:on:m", "primary"), B("👧 A girl", "tr:on:f", "primary")], [B("‹ Trainer", "tr:menu")]]), None
    if what == "on":
        set_on(ctx, True, arg)
        _spawn("topic", start_topic(ctx))
        return screen(ctx), "▶️ on — writing now"
    if what == "off":
        set_on(ctx, False)
        return screen(ctx), "⛔ off"
    if what == "next":
        _spawn("topic", start_topic(ctx))
        return screen(ctx), "🔀 new topic"
    if what == "topics":
        names = list(scenarios(ctx))
        done = by_topic(ctx)
        rows = [[B(f"{_t(ctx, n)} · {done.get(n, 0)}", f"tr:t:{i}") for i, n in list(enumerate(names))[k:k + 2]] for k in range(0, len(names), 2)]
        return ("<b>📋 Which topic to start with</b>\nthe number is how many lines are recorded; the trainer starts it right away",
                rows + [[B("‹ Trainer", "tr:menu")]]), None
    if what == "t":
        names = list(scenarios(ctx))
        if arg.isdigit() and int(arg) < len(names):
            if not _st(ctx).get("on"):
                set_on(ctx, True)
            _spawn("topic", start_topic(ctx, names[int(arg)]))
        return screen(ctx), "▶️ starting"
    if what == "menu":
        return screen(ctx), None
    return None
