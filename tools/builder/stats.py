"""Статистика письма человека по экспорту — то, что раньше считалось руками. Без модели, бесплатно.

Выход — dict (для отчёта, конфига и сравнения с ботом).
"""
from __future__ import annotations

import re
import statistics as st
from collections import Counter

from tools.builder.parse import Msg

BURST_GAP = 180          # сообщения одного человека с паузой ≤ 3 мин — одна «пачка»
NEW_TALK_GAP = 3 * 3600  # разговор «начался заново» после 3 ч тишины
MAT = re.compile(r"\b(бля\w*|блят\w*|сук[аи]\w*|пизд\w*|хуй\w*|хуе\w*|хуё\w*|хуя\w*|еба\w*|ёба\w*|ебу\w*|ебл\w*|"
                 r"заеб\w*|наху\w*|похуй\w*|охуе\w*|нихуя|ахуе\w*|пидор\w*|долбо\w*|мудак\w*|шлюх\w*)", re.I)
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⭐❤]")
LAUGH = re.compile(r"\b(а?х[ах]{3,}\w*|х[аы]х[аы]\w*|ха+х+а*|пх+|хд+|xd+|лол|ору|ржу|ахах\w*|ПХ\w*)\b|😭|😂|🤣|\){2,}", re.I)
WORD = re.compile(r"[а-яёa-z]+(?:-[а-яё]+)?", re.I)
STOP = set("и в не на я что ты а с это ну да так то он как мне но у же по меня за все бы из ещё еще к о вот там его тебе"
           " было было уже был она мы от тебя нет если до или когда только ли вы их ну без".split())


def pct(a: int, b: int) -> float:
    return round(100 * a / b, 1) if b else 0.0


def _bursts(msgs: list[Msg], who: str) -> list[list[Msg]]:
    out, cur = [], []
    for m in msgs:
        if m.sender == who and cur and m.ts - cur[-1].ts <= BURST_GAP:
            cur.append(m)
        else:
            if cur:
                out.append(cur)
            cur = [m] if m.sender == who else []
    if cur:
        out.append(cur)
    return out


def _distinct(mine: Counter, other: Counter, n: int = 30) -> list[str]:
    """Словечки, которые человек говорит заметно чаще собеседников."""
    tm, to = sum(mine.values()) or 1, sum(other.values()) or 1
    sc = []
    for w, c in mine.items():
        if c < 4 or w in STOP or len(w) < 3:
            continue
        sc.append(((c / tm) / ((other.get(w, 0) + 1) / to), w, c))
    return [f"{w} ({c})" for _, w, c in sorted(sc, reverse=True)[:n]]


def analyze(msgs: list[Msg], who: str) -> dict:
    mine = [m for m in msgs if m.sender == who and not m.forwarded]
    texts = [m.text for m in mine if m.kind == "text" and m.text]
    words = [len(WORD.findall(t)) for t in texts]
    letters = [t for t in texts if len(re.sub(r"[^а-яёa-z]", "", t, flags=re.I)) >= 3]
    bursts = _bursts([m for m in msgs if not m.forwarded], who)
    kinds = Counter(m.kind for m in mine)
    # ответы: время ответа человека на чужое сообщение (если ответил в пределах 6 ч)
    resp, last_other = [], None
    for m in msgs:
        if m.sender != who:
            last_other = last_other or m.ts
        elif last_other:
            if m.ts - last_other < 6 * 3600:
                resp.append(m.ts - last_other)
            last_other = None
    # начала разговоров словами человека
    openers, prev = Counter(), None
    for m in msgs:
        if m.sender == who and m.text and (prev is None or m.ts - prev >= NEW_TALK_GAP):
            openers[" ".join(m.text.lower().split()[:3])[:40]] += 1
        prev = m.ts
    # последнее сообщение человека перед долгой тишиной вечером/ночью — прощания
    closers = Counter()
    for a, b in zip(msgs, msgs[1:] + [None]):
        if a.sender == who and a.text and (b is None or b.ts - a.ts >= 5 * 3600):
            closers[" ".join(a.text.lower().split()[:4])[:40]] += 1
    wc_mine = Counter(w.lower() for t in texts for w in WORD.findall(t))
    wc_other = Counter(w.lower() for m in msgs if m.sender != who and m.text for w in WORD.findall(m.text))
    laughs = Counter(x.group(0).lower()[:8] for t in texts for x in LAUGH.finditer(t))
    emo = Counter(e for t in texts for e in EMOJI.findall(t))
    caps = [t for t in letters if t == t.upper()]
    return {
        "who": who,
        "messages": len(mine),
        "share_of_chat_%": pct(len(mine), len(msgs)),
        "span_days": round((msgs[-1].ts - msgs[0].ts) / 86400, 1) if msgs else 0,
        "text": {
            "words_median": st.median(words) if words else 0,
            "words_p90": sorted(words)[int(len(words) * .9)] if words else 0,
            "one_word_%": pct(sum(w <= 1 for w in words), len(words)),
            "over_15_words_%": pct(sum(w > 15 for w in words), len(words)),
            "msgs_per_burst_avg": round(st.mean(len(b) for b in bursts), 2) if bursts else 0,
            "bursts_3plus_%": pct(sum(len(b) >= 3 for b in bursts), len(bursts)),
            "with_comma_%": pct(sum("," in t for t in texts), len(texts)),
            "end_dot_%": pct(sum(bool(re.search(r"[^.]\.$", t)) for t in texts), len(texts)),
            "ellipsis_%": pct(sum("..." in t or "…" in t for t in texts), len(texts)),
            "question_%": pct(sum("?" in t for t in texts), len(texts)),
            "exclaim_%": pct(sum("!" in t for t in texts), len(texts)),
            "starts_lowercase_%": pct(sum(t[:1].islower() for t in letters), len(letters)),
            "all_caps_%": pct(len(caps), len(letters)),
            "mat_%": pct(sum(bool(MAT.search(t)) for t in texts), len(texts)),
            "emoji_%": pct(sum(bool(EMOJI.search(t)) for t in texts), len(texts)),
            "laugh_%": pct(sum(bool(LAUGH.search(t)) for t in texts), len(texts)),
            "reply_quote_%": pct(sum(m.reply_to is not None for m in mine), len(mine)),
        },
        "media_%": {k: pct(v, len(mine)) for k, v in kinds.most_common() if k != "text"},
        "forwarded": sum(1 for m in msgs if m.sender == who and m.forwarded),
        "response_sec_median": round(st.median(resp)) if resp else None,
        "laughs": [f"{k} ({v})" for k, v in laughs.most_common(8)],
        "emoji_top": [f"{k} ({v})" for k, v in emo.most_common(10)],
        "words_distinct": _distinct(wc_mine, wc_other),
        "openers": [f"{k} ({v})" for k, v in openers.most_common(12)],
        "closers": [f"{k} ({v})" for k, v in closers.most_common(12)],
        "caps_examples": caps[:12],
    }


def config_hints(s: dict) -> dict:
    """Что из статистики можно сразу положить в persona.json (черновик)."""
    t = s["text"]
    media = s["media_%"]
    return {
        "style.chat.splitWords": max(5, min(20, int(t["words_p90"]) or 9)),
        "style.chat.dropCommas": round(max(0.0, 1 - t["with_comma_%"] / 100 * 2.5), 2),
        "style.chat.dropEndDot": t["end_dot_%"] < 15,
        "style.chat.capsChance": round(min(0.6, t["all_caps_%"] / 100 * 8), 2),
        "style.chat.lowerStart": round(t["starts_lowercase_%"] / 100, 2),
        "style.chat.emojiKeep": round(min(1.0, t["emoji_%"] / 100 * 8), 2),
        "behavior.voice.tinyReply": round(min(0.4, t["one_word_%"] / 100), 2),
        "behavior.voice.mat": round(min(0.4, t["mat_%"] / 100 * 2), 2),
        "behavior.stickerShare_%": media.get("sticker", 0),
        "behavior.photoShare_%": media.get("photo", 0),
        "behavior.gifShare_%": media.get("gif", 0),
        "behavior.voiceShare_%": media.get("voice", 0) + media.get("round", 0),
    }
