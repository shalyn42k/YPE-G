"""Настоящие реплики: образцы из реплики.md персоны (тренажёр, импорт) — к каждому ходу, как пример манеры.

Не правила и не описание — пары «собеседник → персона», написанные живым человеком. Берём до K: сначала похожие на
сообщение собеседника (общие слова), потом случайные из того же языка, — чтобы модель видела, как персона пишет на
обычное, а не только «острое». Пары, ответ которых персона уже отправила за последние сутки, не берём (иначе копирует
дословно). Фильтр на выходе (`no_copy`): строка персоны почти дословно из реплик (4+ слова подряд) — строку убираем;
если убрать нечего оставить — одна короткая переписка той же мысли своими словами. Короткие «ахах», «ну да» не трогаем.
"""
from __future__ import annotations

import random
import re
import time

from app.skills import hook
from core.chat.lang import chat_lang, detect

FILE = "реплики.md"
SCEN = "scenarios.md"   # темы реплик и их теги — файл персоны (тренажёр пишет реплики по этим темам)
# «- <кто>: … → <кто>: …» с любыми двумя метками («он → она», «ты → я»…); без реплики собеседника — «- (…) <кто>: …».
# Метки задаёт файл персоны: код их не знает и род из них не выводит.
LABEL = r"[^\s:→/()][^:→/()]{0,23}"
LINE = re.compile(rf"^-\s*(?:{LABEL}:\s*(?P<his>.*?)\s*→\s*|\([^)]{{1,24}}\)\s*){LABEL}:\s*(?P<she>.+)$")


def load(ctx) -> list[dict]:
    txt = ctx.persona.text(FILE) or ""
    out, topic = [], ""
    for line in txt.splitlines():
        if line.startswith("## "):
            topic = line[3:].strip()
        elif m := LINE.match(line.strip()):
            out.append({"topic": topic, "his": (m["his"] or "").strip(), "she": m["she"].strip()})
    return out


def topic_tags(ctx) -> dict[str, set[str]] | None:
    """Теги тем из scenarios.md: private — про вас двоих, в других чатах не образец; scene — откровенное, только когда
    сцена с владельцем уже идёт (тогда — первыми). Файла нет — None: тогда всё считается личным (не протечёт).
    A topic missing from the file counts as private too (see pick)."""
    body = ctx.persona.text(SCEN)
    if not body:
        return None
    out: dict[str, set[str]] = {}
    cur = None
    for line in body.splitlines():
        if line.startswith("## "):
            cur = out.setdefault(line[3:].strip(), set())
        elif cur is not None and (m := re.match(r"^!\s*tags\s*:\s*(.*)$", line.strip())):
            cur |= {w.strip().lower() for w in m.group(1).split(",") if w.strip()}
    return out


def with_tag(ctx, tag: str, tags: dict | None = None) -> set[str]:
    tags = topic_tags(ctx) if tags is None else tags
    return {t for t, ts in (tags or {}).items() if tag in ts}


def _words(s: str) -> set[str]:
    return {w[:max(4, len(w) - 2)] for w in re.split(r"[^а-яёa-z0-9]+", (s or "").lower()) if len(w) > 2}


def pick(ctx, text: str, k: int = 10, rnd=random) -> list[dict]:
    items = load(ctx)
    if not items:
        return []
    lang = chat_lang(ctx)
    items = [i for i in items if detect(i["she"], 6) in (lang, None)]
    tags = topic_tags(ctx)
    if ctx.is_foreign_chat:                         # foreign chat: only topics listed in scenarios.md and not private;
        private = with_tag(ctx, "private", tags)       # an unknown topic (or a line with no topic) counts as private
        items = [i for i in items if i["topic"] in (tags or {}) and i["topic"] not in private]
    scene_only = with_tag(ctx, "scene", tags)
    from core.chat.flirt import detail_ok
    scene = not ctx.is_foreign_chat and detail_ok(ctx)
    if not scene:
        items = [i for i in items if i["topic"] not in scene_only]
    recent = " ".join(r["text"] or "" for r in ctx.db.recent_messages(ctx.chat_id, 60, since=time.time() - 86400)
                      if r["direction"] == "out").lower()
    items = [i for i in items if i["she"].split(" / ")[0].lower() not in recent]
    his = _words(text)
    scored = sorted(((len(his & _words(i["his"])), rnd.random(), i) for i in items), key=lambda x: (-x[0], x[1]))
    near = [i for s, _, i in scored if s > 0][:k // 2]
    if scene:                                   # в сцене — образцы тем scene вперёд: так персона пишет именно тут
        hot_ = [i for i in items if i["topic"] in scene_only and i not in near]
        rnd.shuffle(hot_)
        near = (near + hot_)[:k // 2 + k // 4]
    rest = [i for i in items if i not in near]
    rnd.shuffle(rest)
    return near + rest[:k - len(near)]


def _n(she: str) -> int:
    return len([x for x in she.split(" / ") if x.strip()])


def _q(she: str) -> bool:
    return bool(re.search(r"\?[)\s]*$", she.strip()))


def norms(ctx, items: list[dict] | None = None) -> dict:
    """Нормы персоны из реплик: сколько сообщений обычно (медиана, p75) и как часто вопрос в конце. Нет реплик — {}."""
    items = items if items is not None else load(ctx)
    ns = sorted(_n(i["she"]) for i in items)
    if len(ns) < 10:
        return {}
    return {"med": ns[len(ns) // 2], "p75": ns[min(len(ns) - 1, int(0.75 * len(ns)))],
            "q": sum(_q(i["she"]) for i in items) / len(items)}


@hook("notes", order=39, guest=True)
def real_lines(ctx, topic):
    """Образцы настоящей манеры персоны (не копировать дословно — так она пишет)."""
    if not ctx.batch:
        return None
    k = int(ctx.cfg.get("persona.replicas", 10) or 0)
    got = pick(ctx, ctx.text, k) if k else []
    if not got:
        return None
    lines = [("them: " + i["his"] + " → " if i["his"] else "(you first) ") + "you: " + i["she"] for i in got]
    nm = norms(ctx)
    size = qs = ""
    if nm:
        near = sorted(_n(i["she"]) for i in got[:max(1, len(got) // 2)])
        want = near[len(near) // 2] if near else nm["med"]
        size = (f"\nLength — like yours: to this you usually answer with {want} message{'' if want == 1 else 's'} "
                f"(almost never more than {max(want, nm['p75'])}); ")
        qs = (f"you end about {round(nm['q'] * 100)}% of replies with "
              "a question — when you really want to ask, not out of habit and not to dodge.")
    head = "[How you really write — your real replies (manner, length, words; do not repeat verbatim):\n" + "\n".join(lines)
    if ctx.report.get("v2") and size:        # v2: the length is the thought's; the thought itself still sees the full note
        ctx.report.setdefault("think_notes", {})["real_lines"] = head + size + qs + "]"
        return head + "\n" + qs[0].upper() + qs[1:] + "]"
    return head + size + qs + "]"


@hook("outgoing", order=62)
def question_habit(ctx, text: str) -> str:
    """Вопрос в конце — не чаще нормы персоны из реплик: закончила вопросом, а за последние ходы уже заметно чаще,
    чем на самом деле, — последний пузырь-вопрос убираем (если есть что оставить)."""
    if ctx.is_group or not text.strip():
        return text
    nm = norms(ctx)
    if not nm:
        return text
    bubbles = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    ends = _q(bubbles[-1]) if bubbles else False
    hist = (ctx.db.get(f"qhabit:{ctx.chat_id}") or [])[-10:]
    if ends and len(bubbles) >= 2 and len(hist) >= 5 and sum(hist) / len(hist) > nm["q"] + 0.15:
        ctx.report["question_dropped"] = bubbles[-1][:80]
        bubbles, ends = bubbles[:-1], False
    ctx.db.set(f"qhabit:{ctx.chat_id}", hist + [int(ends)])
    return "\n\n".join(bubbles)


NGRAM = 4


def _seq(s: str) -> list[str]:
    return [w for w in re.split(r"[^а-яёa-z0-9]+", (s or "").lower().replace("ё", "е")) if w]


def _grams(words: list[str]) -> set[tuple]:
    return {tuple(words[i:i + NGRAM]) for i in range(len(words) - NGRAM + 1)}


def corpus(ctx) -> set[tuple]:
    """Все 4-словные куски реплик персоны (по пузырям — через границу пузыря не склеиваем)."""
    out: set[tuple] = set()
    for i in load(ctx):
        for b in i["she"].split(" / "):
            out |= _grams(_seq(b))
    return out


def copied(line: str, grams: set[tuple]) -> bool:
    return bool(_grams(_seq(line)) & grams)


REWRITE = ("Rewrite your message in other words — the same thought, the same tone and length, the same manner (case, "
           "punctuation), but not with these phrases. Same language. Only the message text, lines are separate bubbles.")


@hook("outgoing", order=57)
async def no_copy(ctx, text: str) -> str:
    if not ctx.batch or not text:
        return text
    grams = corpus(ctx)
    if not grams:
        return text
    lines = text.split("\n")
    bad = [x for x in lines if x.strip() and not x.lstrip().startswith("[") and copied(x, grams)]
    if not bad:
        return text
    keep = [x for x in lines if x not in bad]
    ctx.db.event("suppressed", what="replica_copy", lines=bad)
    if any(x.strip() and not x.lstrip().startswith("[") for x in keep):
        return re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()
    from app.llm.base import ChatRequest, LLMError
    try:
        r = await ctx.engine.llm.chat(ChatRequest(system=REWRITE, messages=[{"role": "user", "content": text}],
                                                  max_tokens=300, reasoning="none"), role="service")
        new = (r.text or "").strip()
    except LLMError:
        new = ""
    return new if new and not copied(new, grams) else text


@hook("outgoing", order=9)
def slash_bubbles(ctx, text: str) -> str:
    """Формат реплик « / » просочился в ответ: «да / тут я» — это два пузыря, висящая « /» в конце — мусор."""
    if not text or "/" not in text or "```" in text:
        return text
    out = []
    for line in text.split("\n"):
        if "http" not in line:
            line = re.sub(r"\s+/\s*$", "", line)
            line = re.sub(r"(?<=\S) / (?=\S)", "\n", line)
        out.append(line)
    return "\n".join(out)
