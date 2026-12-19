"""Текст ответа → пузыри (отдельные сообщения) + теги ответа-цитаты."""
from __future__ import annotations

import re
from dataclasses import dataclass

SILENT = re.compile(r"^\s*(NO_REPLY|NOREPLY|\[?молчу\]?)\s*$", re.I)
NO_REPLY_LINE = re.compile(r"^\s*NO_REPLY\s*$", re.I | re.M)
# [[reply_to:123]], [[reply_to_current]] и частые кривые варианты: <reply_to:123>, [reply_to:123]
REPLY_TAG = re.compile(r"[\[<]{1,2}\s*reply_to(?::\s*(\d+)|_current)\s*[\]>]{1,2}", re.I)
OTHER_TAG = re.compile(r"\[\[[^\]]{1,60}\]\]")
WORD_REPLY = re.compile(r"^\(?\s*(?:в ответ на|ответ на|reply(?:ing)? to|reply_to)\s*(?:сообщение\s*)?[#№:]?\s*(\d{2,})\s*\)?$", re.I)
BROKEN_TAG = re.compile(r"[\[<]{1,2}\s*reply_to[^\s\]>]*[\]>]{0,2}", re.I)   # оборванная метка: «[[reply_to», «[[reply_to:]]»


def strip_tags(s: str) -> str:
    """Служебные метки ([[reply_to:N]] и прочие [[…]]) — не для собеседника: подпись к фото и т.п."""
    return BROKEN_TAG.sub("", OTHER_TAG.sub("", REPLY_TAG.sub("", s or ""))).strip()


@dataclass
class Bubble:
    text: str
    reply_to: int | None = None   # id сообщения, на которое отвечаем; -1 = на текущее входящее


def is_silent(text: str) -> bool:
    return not text.strip() or bool(SILENT.match(text))


def split_bubbles(text: str, max_parts: int = 10, max_line: int = 120) -> list[Bubble]:
    text = NO_REPLY_LINE.sub("", text).strip()
    if not text:
        return []
    if "```" in text:   # код не режем
        return [_bubble(text)]
    chunks: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        lines = [l for l in para.split("\n") if l.strip()]
        listy = any(re.match(r"^\s*([-*•]|\d+[.)])\s", l) for l in lines)
        if len(lines) > 1 and not listy and all(len(l) <= max_line for l in lines):
            chunks.extend(lines)          # короткие строки подряд — это отдельные сообщения
        else:
            chunks.append(para)
    out: list[str] = []
    for c in chunks:
        out.extend(p for p in re.split(r"\s+/\s+", c) if p.strip())   # «а / б» — тоже пачка
    bubbles = [_bubble(c) for c in _close_actions(out)]
    for i, b in enumerate(bubbles):    # «в ответ на 20799» отдельной строкой — это метка словами, не текст
        m = WORD_REPLY.match(b.text)
        if m:
            b.text = ""
            if i + 1 < len(bubbles) and bubbles[i + 1].reply_to is None:
                bubbles[i + 1].reply_to = int(m.group(1))
    bubbles = [b for b in bubbles if b.text]
    if len(bubbles) > max_parts:      # слишком много — склеиваем хвост
        tail = "\n".join(b.text for b in bubbles[max_parts - 1:])
        bubbles = bubbles[:max_parts - 1] + [Bubble(tail)]
    return bubbles


STAR = re.compile(r"(?<!\*)\*(?!\*)")


def _close_actions(parts: list[str]) -> list[str]:
    """Действие в звёздочках, разрезанное на пузыри («*сползаю ниже» / «тяну футболку*»), — каждый кусок в своих
    звёздочках, иначе в чате одно сообщение без закрывающей, другое без открывающей."""
    out, open_ = [], False
    for p in parts:
        if open_ and not p.lstrip().startswith("*"):
            p = "*" + p.lstrip()
        stars = [m.start() for m in STAR.finditer(p)]
        k = stars[-1] if stars else 0          # открывает: в начале или после пробела, а слово — сразу за ней («5*3» — нет)
        open_ = (len(stars) % 2 == 1 and (k == 0 or p[k - 1].isspace()) and k + 1 < len(p)
                 and not p[k + 1].isspace())
        out.append(p.rstrip() + "*" if open_ else p)
    return out


def _bubble(s: str) -> Bubble:
    reply = None
    m = REPLY_TAG.search(s)
    if m:
        reply = int(m.group(1)) if m.group(1) else -1
    s = strip_tags(s)
    # пузырь целиком в кавычках — снять
    if len(s) > 2 and s[0] in "\"«" and s[-1] in "\"»" and s.count('"') <= 2:
        s = s[1:-1].strip()
    return Bubble(s, reply)


def typing_seconds(text: str, cps: float, cap: float = 90.0) -> float:
    """Сколько человек печатает это с телефона: символы / скорость (симв/с), не меньше 1 с и не больше cap."""
    return max(1.0, min(cap, len(text.strip()) / max(cps, 0.5)))
